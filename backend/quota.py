# -*- coding: utf-8 -*-
"""渠道额度/配额模型（阶段 5：D1/D2 的公共底座）。

设计口径（计划 0.6 节）：
- L0 手动静态配额：渠道配置里的 quota 字段（用户手填）——唯一对所有渠道可靠的口径；
- L1 响应头：解析上游 x-ratelimit-* / X-RateLimit-*（大小写不敏感，匹配到才更新，匹配不到忽略）；
- L2 余额查询：复用 balance.py 查询结果（货币单位）回写 remaining；
- 扣减时机：响应后按 usage 实扣；并发安全：模块级 threading.RLock 保护读-改-写
  （本机单进程同步临界区，事件循环里不会穿插 await，等价于 asyncio.Lock 且便于同步测试）。

quota 字段（全部可选，缺省值见 DEFAULT_QUOTA）：
  quota_type     paid | free_tier | keyless | limited | points
  remaining      None=未知；数字=剩余量（单位见 quota_unit）
  quota_unit     tokens | requests | usd | cny
  reset_cycle    none | daily | monthly（按本机本地时区每天/每月 1 日零点重置）
  last_updated   最近一次账本更新的 epoch 秒（0=从未更新）
  rpm_limit / tpm_limit  手动填写的上限（0=未填，仅展示用）
  free_exhausted 免费额度已耗尽（防静默转付费的关键闸门）
  reset_at       下一次重置的 epoch 秒（0=按 reset_cycle 自动推算）
"""
import re
import threading
import time

QUOTA_TYPES = ("paid", "free_tier", "keyless", "limited", "points")
# 免费类：额度用尽必须跳过，绝不把同渠道当付费继续扣
FREE_QUOTA_TYPES = ("free_tier", "keyless", "limited", "points")
QUOTA_UNITS = ("tokens", "requests", "usd", "cny")
RESET_CYCLES = ("none", "daily", "monthly")

TYPE_LABELS = {
    "paid": "付费/不限额",
    "free_tier": "免费层",
    "keyless": "免Key",
    "limited": "限时免费",
    "points": "平台积分",
}
UNIT_LABELS = {"tokens": "tokens", "requests": "次请求", "usd": "USD", "cny": "元"}

DEFAULT_QUOTA = {
    "quota_type": "paid",
    "remaining": None,
    "quota_unit": "tokens",
    "reset_cycle": "none",
    "last_updated": 0,
    "rpm_limit": 0,
    "tpm_limit": 0,
    "free_exhausted": False,
    "reset_at": 0,
}

_LOCK = threading.RLock()
STALE_SECONDS = 24 * 3600  # 超过 24 小时未更新视为过期（打分时取保守中位 = 未知）

# 免费额度耗尽语义关键词（用于 429/402/403 的报错识别）
_EXHAUST_HINTS = (
    "insufficient_quota", "insufficient balance", "insufficient_balance",
    "quota", "exhaust", "credit", "balance", "billing", "payment required",
    "额度", "余额", "用尽", "用完", "耗尽", "充值", "欠费", "配额", "超出限制",
)


def _to_float(v, default=None):
    if v in (None, ""):
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")):  # NaN / inf
        return default
    return f


def _as_number(f):
    """整数就返回 int，否则 float（便于 JSON 展示干净）。"""
    if f is None:
        return None
    return int(f) if float(f).is_integer() else round(float(f), 6)


def normalize(raw) -> dict:
    """把任意输入归一到完整的 quota 字典（非法值回落默认）。"""
    src = raw if isinstance(raw, dict) else {}
    q = dict(DEFAULT_QUOTA)
    qt = str(src.get("quota_type") or "paid")
    q["quota_type"] = qt if qt in QUOTA_TYPES else "paid"
    rem = _to_float(src.get("remaining"))
    q["remaining"] = max(0.0, rem) if rem is not None else None
    unit = str(src.get("quota_unit") or "tokens")
    q["quota_unit"] = unit if unit in QUOTA_UNITS else "tokens"
    cyc = str(src.get("reset_cycle") or "none")
    q["reset_cycle"] = cyc if cyc in RESET_CYCLES else "none"
    q["last_updated"] = max(0.0, _to_float(src.get("last_updated"), 0.0) or 0.0)
    q["rpm_limit"] = max(0, int(_to_float(src.get("rpm_limit"), 0) or 0))
    q["tpm_limit"] = max(0, int(_to_float(src.get("tpm_limit"), 0) or 0))
    q["free_exhausted"] = bool(src.get("free_exhausted"))
    q["reset_at"] = max(0.0, _to_float(src.get("reset_at"), 0.0) or 0.0)
    return q


def read(channel: dict) -> dict:
    """读取渠道的 quota（缺失字段补默认，不修改原对象）。"""
    return normalize((channel or {}).get("quota"))


def is_free(q: dict) -> bool:
    """是否为「免费类」渠道（额度用尽必须跳过，不能静默转付费）。"""
    return q.get("quota_type") in FREE_QUOTA_TYPES


def _period_bounds(now: float, cycle: str):
    """返回（本周期起点, 下周期起点），按本机本地时区。"""
    lt = time.localtime(now)
    if cycle == "daily":
        start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        return start, start + 86400
    # monthly
    start = time.mktime((lt.tm_year, lt.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    y, m = (lt.tm_year + 1, 1) if lt.tm_mon == 12 else (lt.tm_year, lt.tm_mon + 1)
    nxt = time.mktime((y, m, 1, 0, 0, 0, 0, 0, -1))
    return start, nxt


def effective(channel: dict, now: float | None = None) -> dict:
    """返回考虑「已到重置周期」后的有效 quota（不改原对象）。

    daily/monthly 且（reset_at 已到 或 上次更新早于本周期起点）→ 视为已重置：
    remaining 回到未知(None)、free_exhausted 清零（上游送的新额度额度未知，按未知处理）。
    """
    q = read(channel)
    now = time.time() if now is None else now
    if q["reset_cycle"] in ("daily", "monthly"):
        start, nxt = _period_bounds(now, q["reset_cycle"])
        if (q["reset_at"] and now >= q["reset_at"]) or (q["last_updated"] and q["last_updated"] < start):
            q["remaining"] = None
            q["free_exhausted"] = False
            q["last_updated"] = 0
        q["reset_at"] = nxt
    return q


def is_stale(q: dict, now: float | None = None) -> bool:
    """剩余量数据是否过期（从未更新或超过 STALE_SECONDS）。"""
    now = time.time() if now is None else now
    lu = q.get("last_updated") or 0
    return lu <= 0 or (now - lu) > STALE_SECONDS


def should_skip(channel: dict, now: float | None = None):
    """免费渠道额度是否已耗尽 → (bool, 原因)。非免费类永不为 True。"""
    q = effective(channel, now)
    if not is_free(q):
        return False, ""
    if q["free_exhausted"]:
        return True, "免费额度已耗尽（已跳过，不会自动改用付费）"
    if q["remaining"] is not None and q["remaining"] <= 0:
        return True, "免费额度已用完（已跳过，不会自动改用付费）"
    return False, ""


def record_usage(channel: dict, total_tokens: int = 0, requests: int = 1, now: float | None = None) -> bool:
    """响应后实扣：按渠道配置的 quota_unit 扣减 remaining。返回是否发生变更。"""
    with _LOCK:
        now = time.time() if now is None else now
        q = effective(channel, now)
        changed = False
        if q["remaining"] is not None:
            unit = q["quota_unit"]
            if unit == "tokens" and total_tokens and total_tokens > 0:
                q["remaining"] = max(0.0, float(q["remaining"]) - float(total_tokens))
                q["last_updated"] = now
                changed = True
            elif unit == "requests" and requests and requests > 0:
                q["remaining"] = max(0.0, float(q["remaining"]) - float(requests))
                q["last_updated"] = now
                changed = True
        if is_free(q) and q["remaining"] is not None and q["remaining"] <= 0:
            if not q["free_exhausted"]:
                changed = True
            q["free_exhausted"] = True
        if changed:
            channel["quota"] = q
        return changed


def mark_exhausted(channel: dict, now: float | None = None) -> None:
    """标记免费额度已耗尽（来自 402/429/403 的额度语义或响应头 remaining=0）。"""
    with _LOCK:
        now = time.time() if now is None else now
        q = effective(channel, now)
        if is_free(q):
            q["remaining"] = 0
            q["free_exhausted"] = True
            q["last_updated"] = now
            channel["quota"] = q


# ---------------------------------------------------------------- L1 响应头解析

_DUR_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)")


def parse_reset(value, now: float | None = None) -> float | None:
    """解析 reset 值 → epoch 秒。兼容：相对时长（58s / 1m30s / 500ms）、epoch 秒、epoch 毫秒、纯数字秒。"""
    if value in (None, ""):
        return None
    s = str(value).strip().lower()
    now = time.time() if now is None else now
    try:
        num = float(s)
    except ValueError:
        num = None
    if num is not None:
        if num > 1e12:  # epoch 毫秒
            return num / 1000.0
        if num > 1e9:  # epoch 秒
            return num
        return now + num  # 相对秒数
    if _DUR_RE.search(s):
        total = 0.0
        for n, unit in _DUR_RE.findall(s):
            total += float(n) * {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}[unit]
        return now + total
    return None


def _int_header(v):
    if v in (None, ""):
        return None
    try:
        return max(0, int(float(str(v).strip())))
    except (TypeError, ValueError):
        return None


def parse_rate_headers(headers, now: float | None = None) -> dict:
    """从上游响应头提取限流信息（大小写不敏感）。匹配不到返回 {}。"""
    if not headers:
        return {}
    low = {str(k).lower(): v for k, v in dict(headers).items()}

    def _g(*names):
        for n in names:
            if n in low and low[n] not in (None, ""):
                return low[n]
        return None

    out = {}
    r_req = _int_header(_g("x-ratelimit-remaining-requests", "x-ratelimit-remaining", "x-rate-limit-remaining"))
    r_tok = _int_header(_g("x-ratelimit-remaining-tokens", "x-rate-limit-remaining-tokens"))
    if r_req is not None:
        out["remaining_requests"] = r_req
    if r_tok is not None:
        out["remaining_tokens"] = r_tok
    raw_reset = _g("x-ratelimit-reset-requests", "x-ratelimit-reset-tokens", "x-ratelimit-reset", "x-rate-limit-reset")
    rst = parse_reset(raw_reset, now)
    if rst:
        out["reset_at"] = rst
    return out


def apply_headers(channel: dict, headers, now: float | None = None):
    """L1：把响应头里的限流信息写回账本。无匹配返回 None。"""
    now = time.time() if now is None else now
    parsed = parse_rate_headers(headers, now)
    if not parsed:
        return None
    with _LOCK:
        q = effective(channel, now)
        unit = q["quota_unit"]
        val = None
        rem_req = parsed.get("remaining_requests")
        rem_tok = parsed.get("remaining_tokens")
        if unit == "tokens":
            if rem_tok is not None:
                val = rem_tok
            elif rem_req is not None and q["remaining"] is None:
                val = rem_req
                q["quota_unit"] = "requests"
        elif unit == "requests":
            if rem_req is not None:
                val = rem_req
            elif rem_tok is not None and q["remaining"] is None:
                val = rem_tok
                q["quota_unit"] = "tokens"
        # usd / cny 由 L2 余额查询刷新，不接收 token/请求头
        changed = False
        if val is not None:
            q["remaining"] = float(max(0, val))
            q["last_updated"] = now
            changed = True
            if is_free(q):
                q["free_exhausted"] = q["remaining"] <= 0
        if parsed.get("reset_at"):
            q["reset_at"] = parsed["reset_at"]
            changed = True
        if changed:
            channel["quota"] = q
            return {"remaining": _as_number(q["remaining"]), "quota_unit": q["quota_unit"],
                    "reset_at": q["reset_at"], "free_exhausted": q["free_exhausted"]}
    return None


# ---------------------------------------------------------------- D2b 免费转付费判定


def detect_exhausted_error(status_code: int | None, message: str = "") -> bool:
    """上游报错是否属于「额度用尽/需充值」语义（429/402/403）。

    只看上游原始报错（去掉 gateway 自己拼接的「（提示：…）」），避免把普通限流或
    Key 无效提示里的「额度用尽 / 欠费」字样误判成免费额度耗尽。"""
    if status_code == 402:
        return True
    if status_code not in (429, 403):
        return False
    m = (message or "").lower().split("（提示")[0]
    return any(h in m for h in _EXHAUST_HINTS)


# ---------------------------------------------------------------- 展示辅助


def _fmt_num(v) -> str:
    if v is None:
        return "?"
    f = float(v)
    if f.is_integer():
        return f"{int(f):,}"
    return f"{f:.2f}".rstrip("0").rstrip(".")


def state(channel: dict, now: float | None = None) -> dict:
    """给面板用的额度状态：字段 + stale + skipped + 一句人话 text。"""
    now = time.time() if now is None else now
    q = effective(channel, now)
    skip, reason = should_skip(channel, now)
    stale = (q["remaining"] is not None) and is_stale(q, now)
    label = TYPE_LABELS.get(q["quota_type"], q["quota_type"])
    if not is_free(q):
        text = label
    elif q["free_exhausted"]:
        text = f"{label} · 额度已用尽"
    elif q["remaining"] is not None:
        text = f"{label} · 剩余 {_fmt_num(q['remaining'])} {UNIT_LABELS.get(q['quota_unit'], q['quota_unit'])}"
        if stale:
            text += "（数据过期）"
    else:
        text = f"{label} · 剩余未知"
    if q["reset_cycle"] == "daily":
        text += " · 每日重置"
    elif q["reset_cycle"] == "monthly":
        text += " · 每月重置"
    return {
        "quota_type": q["quota_type"],
        "remaining": _as_number(q["remaining"]),
        "quota_unit": q["quota_unit"],
        "reset_cycle": q["reset_cycle"],
        "last_updated": q["last_updated"],
        "reset_at": q["reset_at"],
        "free_exhausted": q["free_exhausted"],
        "stale": stale,
        "skipped": skip,
        "skip_reason": reason,
        "text": text,
    }