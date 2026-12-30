# -*- coding: utf-8 -*-
"""智能路由引擎：候选选择（priority / round_robin / weighted / quota_aware / latency）+ 失败降级 + 渠道熔断冷却。"""
import random
import threading
import time

from . import quota as quota_mod
from . import store as store_mod

# 全局路由策略白名单（settings.default_strategy）
STRATEGIES = ("priority", "round_robin", "weighted", "quota_aware", "latency", "race")
_RR_LOCK = threading.Lock()  # 轮询计数器的并发保护


class UpstreamError(Exception):
    """上游调用失败（超时/连接失败/5xx 等），触发降级到下一候选。"""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class CircuitBreaker:
    """按渠道维度的简易熔断：连续失败 N 次 → 冷却 M 秒。"""

    def __init__(self):
        self._state: dict[str, dict] = {}
        self._lock = threading.RLock()  # RLock：record_failure 持锁期间会再调 _get

    def _get(self, channel_id):
        with self._lock:
            return self._state.setdefault(
                channel_id, {"failures": 0, "open_until": 0.0, "last_error": ""}
            )

    def is_open(self, channel_id) -> bool:
        st = store_mod.get_store().settings
        s = self._get(channel_id)
        return time.time() < s["open_until"]

    def remaining(self, channel_id) -> float:
        s = self._get(channel_id)
        return max(0.0, s["open_until"] - time.time())

    def record_success(self, channel_id):
        with self._lock:
            self._state[channel_id] = {"failures": 0, "open_until": 0.0, "last_error": ""}

    def record_failure(self, channel_id, error: str):
        st = store_mod.get_store().settings
        with self._lock:
            s = self._get(channel_id)
            s["failures"] += 1
            s["last_error"] = (error or "")[:500]
            if s["failures"] >= int(st.get("cooldown_failures", 3)):
                s["open_until"] = time.time() + float(st.get("cooldown_seconds", 60))
                s["failures"] = 0  # 进入冷却期，重新计数

    def snapshot(self):
        with self._lock:
            return {cid: dict(s) for cid, s in self._state.items()}


breaker = CircuitBreaker()

DEFAULT_LATENCY_MS = 1500.0  # 未测过延迟的渠道按此「中性先验」参与 latency 排序


class LatencyTracker:
    """渠道最近响应延迟的 EMA（指数加权移动平均，α=0.3）。仅内存，重启后按中性先验处理。"""

    def __init__(self, alpha: float = 0.3):
        self.alpha = alpha
        self._data: dict[str, float] = {}
        self._lock = threading.Lock()

    def record(self, channel_id: str, ms):
        try:
            v = float(ms)
        except (TypeError, ValueError):
            return
        if v <= 0:
            return
        with self._lock:
            old = self._data.get(channel_id)
            self._data[channel_id] = v if old is None else old * (1 - self.alpha) + v * self.alpha

    def get(self, channel_id: str, default=None):
        with self._lock:
            return self._data.get(channel_id, default)

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._data)

    def reset(self):
        with self._lock:
            self._data.clear()


latency = LatencyTracker()


def _enabled_channels() -> list[dict]:
    st = store_mod.get_store()
    return [c for c in st.config["channels"] if c.get("enabled", True)]


def _order_by_strategy(candidates: list[tuple[dict, str]], model: str):
    """candidates: [(channel, target_model)] → 按全局策略排序后的新列表"""
    strategy = store_mod.get_store().settings.get("default_strategy", "priority")
    if strategy == "round_robin":
        # 轮询：按候选数取模旋转（F3：计数器加锁，避免并发请求读到同一序号）
        n = len(candidates)
        if n > 1:
            with _RR_LOCK:
                idx = getattr(_order_by_strategy, "_rr", 0)
                _order_by_strategy._rr = idx + 1
            return candidates[idx % n :] + candidates[: idx % n]
        return candidates
    if strategy == "weighted":
        # 加权随机（无放回）
        pool = list(candidates)
        out = []
        while pool:
            weights = [max(1, int(c[0].get("weight", 1))) for c in pool]
            i = random.choices(range(len(pool)), weights=weights, k=1)[0]
            out.append(pool.pop(i))
        return out
    if strategy == "quota_aware":
        # 免费额度优先：剩余额度已知的按「越多越靠前」；未知/过期/付费渠道排中间，
        # 组内保持原优先级顺序（stale 取保守中位 = 不优先也不误杀）。
        def _qkey(item):
            q = quota_mod.effective(item[1][0])
            if not quota_mod.is_free(q) or q["remaining"] is None or quota_mod.is_stale(q):
                return (1, 0.0)
            return (0, -float(q["remaining"]))
        indexed = list(enumerate(candidates))
        indexed.sort(key=lambda it: (_qkey(it), it[0]))
        return [c for _, c in indexed]
    if strategy == "latency":
        # 延迟优先：最近响应越快越靠前；未测过的按中性先验 DEFAULT_LATENCY_MS，再按优先级兜底
        return sorted(candidates, key=lambda cm: (
            latency.get(cm[0]["id"], DEFAULT_LATENCY_MS),
            int(cm[0].get("priority", 100)),
            cm[0]["id"],
        ))
    # priority：小数字优先，同优先级按 id 稳定排序
    return sorted(candidates, key=lambda cm: (int(cm[0].get("priority", 100)), cm[0]["id"]))


def candidates_for_detail(model: str):
    """解析有序候选并剔除熔断/免费额度已耗尽的渠道。

    返回 (可用候选 [(渠道, 上游模型名)], 被跳过的免费耗尽候选 [{"channel","channel_id","reason"}])。
    熔断：全部冷却时保留原序兜底；免费额度耗尽：一律跳过（即使全部耗尽也不改用付费）。"""
    st = store_mod.get_store()
    alias_cfg = None
    for a in st.config["aliases"]:
        if a.get("enabled", True) and a.get("alias") == model:
            alias_cfg = a
            break

    candidates: list[tuple[dict, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(ch, m):
        if not ch or not m:
            return
        pair = (ch["id"], m)
        if pair in seen:
            return
        seen.add(pair)
        candidates.append((ch, m))

    if alias_cfg:
        chs = {c["id"]: c for c in _enabled_channels()}
        for t in alias_cfg.get("targets", []):
            add(chs.get(t.get("channel_id")), t.get("model"))
    else:
        lm = model.lower()
        for ch in _enabled_channels():
            for m in ch.get("models", []):
                if m == model:
                    add(ch, m)
            if not any(c[0]["id"] == ch["id"] for c in candidates):
                # 精确匹配失败时尝试大小写不敏感匹配
                for m in ch.get("models", []):
                    if m.lower() == lm:
                        add(ch, m)
                        break

    if not candidates and model == "auto":
        # auto：所有启用渠道按其声明的模型依次作为候选
        for ch in _enabled_channels():
            for m in ch.get("models", [])[:3]:
                add(ch, m)

    # 别名链按用户定义顺序；仅直接命中时应用全局策略
    ordered = candidates if alias_cfg else _order_by_strategy(candidates, model)
    # 熔断过滤：全部冷却时保留原序兜底（避免彻底不可用）
    open_ok = [c for c in ordered if not breaker.is_open(c[0]["id"])]
    surviving = open_ok or ordered
    # 免费额度耗尽过滤：不参与降级，绝不静默转付费
    usable, skipped = [], []
    for ch, m in surviving:
        skip, reason = quota_mod.should_skip(ch)
        if skip:
            skipped.append({"channel": ch.get("name", ch["id"]), "channel_id": ch["id"], "reason": reason})
            continue
        usable.append((ch, m))
    return usable, skipped


def candidates_for(model: str) -> list[tuple[dict, str]]:
    """解析出有序候选 [(渠道, 上游模型名)]，已按策略排序并剔除熔断/免费额度耗尽渠道。
    别名链保持用户定义的顺序（链本身即降级顺序，不被全局策略重排）。"""
    return candidates_for_detail(model)[0]


def candidates_overview(model: str):
    """供调试展示：返回候选与熔断/额度状态。"""
    usable, _ = candidates_for_detail(model)
    return [
        {
            "channel": ch["name"],
            "model": m,
            "priority": ch.get("priority", 100),
            "breaker_open": breaker.is_open(ch["id"]),
            "quota": quota_mod.state(ch)["text"],
        }
        for ch, m in usable
    ]
