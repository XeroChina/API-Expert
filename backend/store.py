# -*- coding: utf-8 -*-
"""配置持久化(JSON) + 请求日志/统计(SQLite)。"""
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time

from . import freesearch as _fs

LOCK = threading.RLock()

# ---------------------------------------------------------------- 数据目录


def app_dir() -> str:
    """打包后取 exe 所在目录，开发态取 backend/.."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _find_portable_root() -> str | None:
    """向上查找 portable 标志文件，找到后返回其所在目录作为便携根目录。

    查找顺序：exe 所在目录 → 上一级（支持 Program/ 子目录布局）。
    """
    if not getattr(sys, "frozen", False):
        return None
    here = os.path.dirname(sys.executable)
    for candidate in (here, os.path.dirname(here)):
        flag = os.path.join(candidate, "portable")
        if os.path.isfile(flag) or os.path.isdir(flag):
            return candidate
    return None


def data_dir() -> str:
    """数据目录优先级：
    1. ZHUANJIA_DATA_DIR 环境变量
    2. portable 标志激活的便携模式 → {portable_root}/Data/
    3. 旧版兼容：exe 旁 data/ 目录存在
    4. 最后回退到 %APPDATA%/ZhuanJia
    """
    env = os.environ.get("ZHUANJIA_DATA_DIR") or os.environ.get("SMARTROUTE_DATA_DIR")
    if env:
        os.makedirs(env, exist_ok=True)
        return env

    # portable 文件标志检测（新便携模式）
    portable_root = _find_portable_root()
    if portable_root:
        path = os.path.join(portable_root, "Data")
        os.makedirs(path, exist_ok=True)
        return path

    if getattr(sys, "frozen", False):
        # 旧版兼容：exe 名含 portable 或 exe 旁有 data/ 目录
        portable = os.path.join(app_dir(), "data")
        exe_name = os.path.basename(sys.executable).lower()
        if "portable" in exe_name:
            os.makedirs(portable, exist_ok=True)
            return portable
        if os.path.isdir(portable):
            return portable

    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "ZhuanJia")
    os.makedirs(path, exist_ok=True)
    _migrate_legacy(base, path)
    return path


def _migrate_legacy(base: str, new_path: str) -> None:
    """旧版（SmartRoute）配置迁移到 ZhuanJia：仅首次，且新目录为空时执行。"""
    old_path = os.path.join(base, "SmartRoute")
    old_cfg = os.path.join(old_path, "config.json")
    new_cfg = os.path.join(new_path, "config.json")
    if os.path.isfile(old_cfg) and not os.path.isfile(new_cfg):
        try:
            import shutil
            for fn in ("config.json", "logs.db"):
                src = os.path.join(old_path, fn)
                if os.path.isfile(src):
                    shutil.copy2(src, os.path.join(new_path, fn))
        except OSError:
            pass  # 迁移失败不影响启动


def resource_dir() -> str:
    """静态资源（dashboard）目录：兼容 PyInstaller onefile/onedir 与源码运行。"""
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", None) or os.path.dirname(sys.executable)
        cand = os.path.join(base, "dashboard")
        if os.path.isdir(cand):
            return cand
        return os.path.join(app_dir(), "dashboard")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dashboard")


def logs_dir() -> str:
    path = os.path.join(data_dir(), "logs")
    os.makedirs(path, exist_ok=True)
    return path


def config_path() -> str:
    return os.path.join(data_dir(), "config.json")


# ---------------------------------------------------------------- 默认配置

DEFAULT_SETTINGS = {
    "port": 20128,
    "host": "127.0.0.1",
    "auth_required": True,
    "admin_password": "",
    "default_strategy": "priority",  # priority | round_robin | weighted
    "timeout_seconds": 120,
    "connect_timeout": 10,
    "cooldown_failures": 3,
    "cooldown_seconds": 60,
    "autostart": False,
    "tray_on_close": False,  # 关闭主窗口时驻留托盘（默认直接退出）
    "start_minimized": False,  # 启动时不显示主窗口，只显示托盘图标（服务照常启动）
    "free_sources": ["https://aihot.news/free-tokens", "https://jidan.si/deals/free-api"],  # 旧版检索源（v2 启用源的同步副本，供降级兼容）
    "free_sources_v2": [dict(s) for s in _fs.DEFAULT_SOURCES_V2],  # 免费资源检索源（v2：{id,type,name,url,enabled}，两类）
    "free_auto_check": True,  # 打开免费资源页时，距上次检索 >24h 自动静默检查一次（只更新缓存）
    "window_geometry": "",  # 主窗口几何 "WxH+X+Y"（空=首次居中）
    "onboarded": False,  # 是否已完成首次引导向导
}


def _default_config() -> dict:
    from . import keys as keys_mod
    settings = dict(DEFAULT_SETTINGS)
    settings["free_sources_v2"] = [dict(s) for s in DEFAULT_SETTINGS["free_sources_v2"]]
    settings["free_sources"] = list(DEFAULT_SETTINGS["free_sources"])
    return {
        "settings": settings,
        "channels": [],
        "aliases": [],
        "api_keys": [
            {
                "id": "k_" + secrets.token_hex(4),
                "name": "默认密钥",
                "key": keys_mod.generate_key(),
                "enabled": True,
                "created_at": int(time.time()),
            }
        ],
    }


# settings 合法策略白名单（与 router_engine.STRATEGIES 保持一致；此处不 import 避免循环依赖）
_SETTING_STRATEGIES = ("priority", "round_robin", "weighted", "quota_aware", "latency", "race")


def sanitize_settings(settings: dict) -> list[str]:
    """F1：就地校验收到的 settings 类型/范围，非法值回落默认并返回告警列表。
    用于配置加载（手改 config.json 写错也不会崩溃）与管理端保存。"""
    warns = []

    def revert(key, why=""):
        cur = settings.get(key)
        settings[key] = DEFAULT_SETTINGS[key]
        warns.append(f"设置项 {key}={cur!r} 非法{('（' + why + '）') if why else ''}，已回落默认值 {DEFAULT_SETTINGS[key]!r}")

    # port：1-65535 的整数（允许数字字符串，自动转 int）
    p = settings.get("port")
    try:
        if isinstance(p, bool):
            raise ValueError
        pi = int(p)
        if not (1 <= pi <= 65535):
            raise ValueError
        settings["port"] = pi
    except (TypeError, ValueError):
        revert("port", "需为 1-65535 的整数")

    # host：非空字符串
    h = settings.get("host")
    if not isinstance(h, str) or not h.strip():
        revert("host", "需为非空字符串")
    else:
        settings["host"] = h.strip()

    # 路由策略白名单
    if settings.get("default_strategy") not in _SETTING_STRATEGIES:
        revert("default_strategy", "不支持的策略名")

    # 数值区间
    def num(key, lo, hi, cast=float):
        v = settings.get(key)
        try:
            if isinstance(v, bool):
                raise ValueError
            n = cast(v)
            if n != n or not (lo <= n <= hi):
                raise ValueError
            settings[key] = n
        except (TypeError, ValueError):
            revert(key, f"需在 {lo}-{hi} 之间")

    num("timeout_seconds", 5, 3600)
    num("connect_timeout", 1, 120)
    num("cooldown_failures", 1, 100, int)
    num("cooldown_seconds", 1, 3600)

    # 布尔项
    for key in ("auth_required", "autostart", "tray_on_close", "onboarded"):
        if not isinstance(settings.get(key), bool):
            revert(key, "需为 true/false")
    # free_auto_check：缺失/None 静默默认 True（兼容旧配置与部分字典）；类型错误才告警回落
    if settings.get("free_auto_check") is None:
        settings["free_auto_check"] = True
    elif not isinstance(settings.get("free_auto_check"), bool):
        revert("free_auto_check", "需为 true/false")
    # start_minimized：缺失/None 静默默认 False（兼容旧配置与部分字典）；类型错误才告警回落
    if settings.get("start_minimized") is None:
        settings["start_minimized"] = False
    elif not isinstance(settings.get("start_minimized"), bool):
        revert("start_minimized", "需为 true/false")

    # 管理员口令必须为字符串
    if not isinstance(settings.get("admin_password"), str):
        revert("admin_password", "需为字符串")

    # free_sources 必须为字符串列表（旧字段，v2 的同步副本，下方会用 v2 覆盖）
    legacy = settings.get("free_sources")
    if not isinstance(legacy, list) or not all(isinstance(x, str) for x in legacy):
        revert("free_sources", "需为网址列表")
        legacy = settings.get("free_sources")

    # free_sources_v2：检索源 v2 列表；缺失/None 静默补默认（兼容旧配置与部分字典）
    v2 = settings.get("free_sources_v2")
    if v2 is None:
        if isinstance(legacy, list) and legacy:
            v2, _w = _fs.normalize_sources(legacy)
            settings["free_sources_v2"] = v2 if v2 else _fs.default_sources_v2()
        else:
            settings["free_sources_v2"] = _fs.default_sources_v2()
    elif not isinstance(v2, list):
        revert("free_sources_v2", "需为检索源列表")
        settings["free_sources_v2"] = _fs.default_sources_v2()
    else:
        norm, swarns = _fs.normalize_sources(v2)
        for w in swarns:
            warns.append(f"设置项 free_sources_v2：{w}")
        settings["free_sources_v2"] = norm
    # 同步副本：旧版 free_sources = v2 中启用源的 URL 列表（降级到 1.1.x 同口径可读）
    try:
        settings["free_sources"] = _fs.v2_to_legacy(settings["free_sources_v2"])
    except Exception:
        pass

    # window_geometry：空字符串或 "WxH+X+Y" 形式；缺失/None 静默补空（兼容旧配置与部分字典）
    wg = settings.get("window_geometry")
    if wg is None:
        settings["window_geometry"] = ""
    elif not isinstance(wg, str) or (wg.strip() and not re.match(r"^\d{3,5}x\d{3,5}[+-]\d{1,5}[+-]\d{1,5}$", wg.strip())):
        revert("window_geometry", "需为 WxH+X+Y 格式")
    return warns


def _local_offset_sec() -> int:
    """本地时区相对 UTC 的偏移秒数（东为正，含夏令时）。北京=+28800。"""
    lt = time.localtime()
    return -(time.altzone if lt.tm_isdst else time.timezone)


def _local_midnight_epoch() -> float:
    """今日本地零点对应的 epoch 秒（用于「今日」统计，避免按 UTC 零点在 08:00 跳变）。"""
    now = time.time()  # 单次取值，避免两次 time.time() 带来的亚秒误差越过零点
    return now - ((now + _local_offset_sec()) % 86400)


class Store:
    def __init__(self):
        self.config_path = config_path()
        self.config = self._load()
        self._init_db()

    # ---- 渠道密钥（DPAPI 加密存储） ----
    @staticmethod
    def channel_keys(channel: dict) -> list[str]:
        """渠道的全部解密 Key（按轮换顺序）。兼容旧单 Key 字段。"""
        from . import crypto
        raw = channel.get("api_keys")
        if not raw:
            raw = [channel["api_key"]] if channel.get("api_key") else []
        return [crypto.unprotect(v) for v in raw if v]

    # ---- 配置 ----
    def _load(self) -> dict:
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            cfg = _default_config()
        # 合并缺失的默认设置
        cfg.setdefault("settings", {})
        # 旧配置迁移：v2 缺失时按旧 free_sources 生成 v2（幂等；旧字段随后由 sanitize 同步覆盖）
        if "free_sources_v2" not in cfg["settings"]:
            legacy = cfg["settings"].get("free_sources")
            if isinstance(legacy, list) and all(isinstance(x, str) for x in legacy):
                cfg["settings"]["free_sources_v2"] = _fs.legacy_to_v2(legacy)
        for k, v in DEFAULT_SETTINGS.items():
            if k == "free_sources_v2" and k not in cfg["settings"]:
                cfg["settings"][k] = [dict(s) for s in v]
            else:
                cfg["settings"].setdefault(k, v)
        # F1：类型/范围校验（手改 config.json 写错也不会崩溃，自动回落默认并告警）
        for w in sanitize_settings(cfg["settings"]):
            print(f"[config] {w}", file=sys.stderr)
        for section in ("channels", "aliases", "api_keys"):
            cfg.setdefault(section, [])
        if not cfg["api_keys"]:
            cfg["api_keys"] = _default_config()["api_keys"]
        self._migrate_keys(cfg)
        self._save(cfg)
        return cfg

    @staticmethod
    def _migrate_keys(cfg: dict) -> None:
        """一次性迁移：明文渠道 Key → DPAPI 加密；单 Key 字段 → api_keys 列表（Key 池）。"""
        from . import crypto
        changed = False
        for ch in cfg.get("channels", []):
            keys = [k for k in ([ch.get("api_key")] if ch.get("api_key") else [])
                    + [k for k in (ch.get("api_keys") or []) if k] if k]
            seen = set()
            enc = []
            for k in keys:
                ek = crypto.protect(k)
                if ek not in seen:
                    seen.add(ek)
                    enc.append(ek)
            if not enc:
                continue
            if ch.get("api_keys") != enc:
                ch["api_keys"] = enc
                ch["api_key"] = enc[0]
                changed = True

    def _save(self, cfg=None):
        cfg = cfg or self.config
        tmp = self.config_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.config_path)

    def save(self):
        with LOCK:
            self._save()

    @property
    def settings(self) -> dict:
        return self.config["settings"]

    def update_settings(self, patch: dict) -> list[str]:
        with LOCK:
            for k in DEFAULT_SETTINGS:
                if k in patch:
                    self.settings[k] = patch[k]
            warns = sanitize_settings(self.settings)
            self._save()
            return warns

    # ---- SQLite 日志 ----
    def _init_db(self):
        self.db_path = os.path.join(data_dir(), "logs.db")
        con = sqlite3.connect(self.db_path, timeout=5)
        con.execute("PRAGMA journal_mode=WAL")  # 写不阻塞读，抗并发
        con.execute("PRAGMA busy_timeout=5000")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute(
            """CREATE TABLE IF NOT EXISTS requests(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                channel_id TEXT, channel_name TEXT,
                model TEXT, alias TEXT,
                status TEXT, status_code INTEGER,
                latency_ms INTEGER, stream INTEGER DEFAULT 0,
                prompt_tokens INTEGER DEFAULT 0,
                completion_tokens INTEGER DEFAULT 0,
                total_tokens INTEGER DEFAULT 0,
                error TEXT, client_ip TEXT
            )"""
        )
        # 旧库迁移：补加详情列（已存在则忽略）
        for col, ddl in (("req_summary", "TEXT"), ("route_note", "TEXT")):
            try:
                con.execute(f"ALTER TABLE requests ADD COLUMN {col} {ddl}")
            except sqlite3.OperationalError:
                pass
        con.execute("CREATE INDEX IF NOT EXISTS idx_req_ts ON requests(ts)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_req_channel ON requests(channel_id)")
        con.commit()
        con.close()

    def log_request(self, **kw):
        try:
            with LOCK:  # 串行化写，避免并发 "database is locked" 导致丢日志
                con = sqlite3.connect(self.db_path, timeout=5)
                try:
                    con.execute(
                        """INSERT INTO requests(ts, channel_id, channel_name, model, alias, status,
                           status_code, latency_ms, stream, prompt_tokens, completion_tokens,
                           total_tokens, error, client_ip, req_summary, route_note)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            time.time(),
                            kw.get("channel_id"),
                            kw.get("channel_name"),
                            kw.get("model"),
                            kw.get("alias"),
                            kw.get("status", "success"),
                            kw.get("status_code"),
                            kw.get("latency_ms", 0),
                            1 if kw.get("stream") else 0,
                            kw.get("prompt_tokens", 0),
                            kw.get("completion_tokens", 0),
                            kw.get("total_tokens", 0),
                            kw.get("error"),
                            kw.get("client_ip"),
                            kw.get("req_summary"),
                            kw.get("route_note"),
                        ),
                    )
                    con.commit()
                finally:
                    con.close()
        except sqlite3.Error as e:
            # 日志失败不阻断主流程，但落到 stderr 便于排查（不再静默吞）
            print(f"[ZhuanJia] 请求日志写库失败: {e}", file=sys.stderr)

    def today_stats(self):
        """主窗口微缩仪表用：今日请求数/成功率/启用渠道数/熔断数由调用方补充。"""
        con = sqlite3.connect(self.db_path, timeout=5)
        start = _local_midnight_epoch()  # 本地当日零点，避免按 UTC 在 08:00 跳变
        cur = con.execute(
            """SELECT COUNT(*), COALESCE(SUM(CASE WHEN status='success' THEN 1 ELSE 0 END),0)
               FROM requests WHERE ts >= ?""",
            (start,),
        )
        total, ok = cur.fetchone()
        con.close()
        return {"total": total or 0, "success": ok or 0}

    def query_logs(self, limit=50, offset=0, status=None, channel_id=None, model=None, q=None):
        where, args = ["1=1"], []
        if status in ("success", "error"):
            where.append("status=?")
            args.append(status)
        if channel_id:
            where.append("channel_id=?")
            args.append(channel_id)
        if model:
            where.append("(model LIKE ? OR alias LIKE ?)")
            args += [f"%{model}%", f"%{model}%"]
        if q:
            where.append("(error LIKE ? OR model LIKE ? OR channel_name LIKE ?)")
            args += [f"%{q}%"] * 3
        sql = "SELECT * FROM requests WHERE " + " AND ".join(where)
        con = sqlite3.connect(self.db_path, timeout=5)
        con.row_factory = sqlite3.Row
        total = con.execute(f"SELECT COUNT(*) FROM ({sql})", args).fetchone()[0]
        rows = con.execute(sql + " ORDER BY id DESC LIMIT ? OFFSET ?", args + [limit, offset]).fetchall()
        con.close()
        return total, [dict(r) for r in rows]

    def clear_logs(self):
        con = sqlite3.connect(self.db_path, timeout=5)
        con.execute("DELETE FROM requests")
        con.commit()
        con.close()

    def stats_summary(self, hours=24):
        since = time.time() - hours * 3600
        con = sqlite3.connect(self.db_path, timeout=5)
        cur = con.execute(
            """SELECT COUNT(*),
                      SUM(CASE WHEN status='success' THEN 1 ELSE 0 END),
                      COALESCE(SUM(total_tokens),0),
                      COALESCE(AVG(CASE WHEN status='success' THEN latency_ms END),0)
               FROM requests WHERE ts >= ?""",
            (since,),
        )
        total, ok, tokens, avg_lat = cur.fetchone()
        chans = con.execute(
            """SELECT channel_name, COUNT(*) c,
                      SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) ok,
                      COALESCE(SUM(total_tokens),0) tokens,
                      COALESCE(AVG(CASE WHEN status='success' THEN latency_ms END),0) lat
               FROM requests WHERE ts >= ? GROUP BY channel_name ORDER BY c DESC LIMIT 12""",
            (since,),
        ).fetchall()
        con.close()
        return {
            "total": total or 0,
            "success": ok or 0,
            "error": (total or 0) - (ok or 0),
            "tokens": tokens or 0,
            "avg_latency_ms": round(avg_lat or 0),
            "channels": [
                {
                    "name": r[0] or "(未知)",
                    "total": r[1],
                    "success": r[2],
                    "tokens": r[3],
                    "avg_latency_ms": round(r[4] or 0),
                }
                for r in chans
            ],
        }

    def timeseries(self, hours=24):
        """按小时聚合请求数，返回最近 hours 个点。"""
        since = time.time() - hours * 3600
        con = sqlite3.connect(self.db_path, timeout=5)
        rows = con.execute(
            """SELECT (CAST(ts/3600 AS INTEGER)*3600) h,
                      SUM(CASE WHEN status='success' THEN 1 ELSE 0 END),
                      SUM(CASE WHEN status!='success' THEN 1 ELSE 0 END)
               FROM requests WHERE ts >= ? GROUP BY h ORDER BY h""",
            (since,),
        ).fetchall()
        con.close()
        offset = _local_offset_sec()  # 小时桶对齐本地时区，横轴不再有 8h 偏移
        buckets = {r[0] + offset: (r[1] or 0, r[2] or 0) for r in rows}
        out = []
        now_h = int((time.time() + offset) // 3600) * 3600 - offset
        for i in range(hours - 1, -1, -1):
            h = now_h - i * 3600
            ok, err = buckets.get(h, (0, 0))
            out.append({"ts": h, "success": ok, "error": err})
        return out


# 全局单例（server 启动时赋值）
store: Store | None = None


def get_store() -> Store:
    global store
    if store is None:
        store = Store()
    return store
