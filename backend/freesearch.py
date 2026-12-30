# -*- coding: utf-8 -*-
"""免费资源在线检索：抓取源页面/订阅清单，解析服务条目，去重比对供预览导入。

支持两类源：
1. web   ：网页（aihot/jidan 适配 + JSON-LD / __NEXT_DATA__ / 通用兜底）或 JSON 目录接口
2. github：raw Markdown 清单（awesome-freellm-apis 的 Provider 表格 / FREE-LLM-API-Provider 的分段说明）
"""
import datetime
import hashlib
import html as html_mod
import json
import re
import time
from urllib.parse import urlparse

import httpx

_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ZhuanJia/1.2"}

MAX_FREE_SOURCES = 20

# ---------- 默认检索源（C0 实测 2026-12-30：4 源全部直连可用，实测结果定稿） ----------

DEFAULT_SOURCES_V2 = [
    {
        "id": "web_aihot",
        "type": "web",
        "name": "AIHOT 免费 Token 聚合",
        "url": "https://aihot.news/free-tokens",
        "enabled": True,
    },
    {
        "id": "web_jidan",
        "type": "web",
        "name": "赛博鸡蛋 免费 API 表格",
        "url": "https://jidan.si/deals/free-api",
        "enabled": True,
    },
    {
        "id": "gh_awesome_freellm",
        "type": "github",
        "name": "awesome-freellm-apis 中文清单（每日同步）",
        "url": "https://raw.githubusercontent.com/open-free-llm-api/awesome-freellm-apis/main/README.zh-CN.md",
        "enabled": True,
    },
    {
        "id": "gh_cybird_free_llm",
        "type": "github",
        "name": "FREE-LLM-API-Provider 清单（带接口地址）",
        "url": "https://raw.githubusercontent.com/CYBIRD-D/FREE-LLM-API-Provider/main/README.zh-CN.md",
        "enabled": True,
    },
]

# 旧版接口兼容：默认源的 URL 列表
DEFAULT_SOURCES = [s["url"] for s in DEFAULT_SOURCES_V2 if s["enabled"]]


def default_sources_v2() -> list[dict]:
    return [dict(s) for s in DEFAULT_SOURCES_V2]


# ---------- 检索源模型辅助（纯函数） ----------

def _hash_id(prefix: str, url: str) -> str:
    return f"{prefix}_{hashlib.sha1(url.encode('utf-8')).hexdigest()[:8]}"


def guess_source_type(url: str) -> str:
    """按域名/后缀猜源类型：GitHub 仓库、raw、jsDelivr gh 与 .md 归 github，其余归 web。"""
    low = (url or "").lower()
    host = urlparse(low).netloc
    if host == "github.com" or host.endswith(".github.com") or host == "githubusercontent.com" or host.endswith(".githubusercontent.com"):
        return "github"
    if "cdn.jsdelivr.net" in host and "/gh/" in low:
        return "github"
    if "cdn.statically.io/gh/" in low:
        return "github"
    if low.split("?")[0].split("#")[0].endswith((".md", ".markdown")):
        return "github"
    return "web"


def parse_github_url(url: str) -> dict | None:
    """解析 GitHub 相关地址，返回 {owner, repo, branch, path, raw, mirror}；非 GitHub 返回 None。

    支持：
    - https://raw.githubusercontent.com/<o>/<r>/<branch>/<path>
    - https://github.com/<o>/<r>/blob/<branch>/<path>（自动转 raw）
    - https://github.com/<o>/<r>[/tree/<branch>]（默认 README.md）
    - https://cdn.jsdelivr.net/gh/<o>/<r>@<branch>/<path>
    """
    try:
        p = urlparse((url or "").strip())
    except Exception:
        return None
    host = (p.netloc or "").lower()
    segs = [s for s in (p.path or "").split("/") if s]
    if host == "raw.githubusercontent.com" and len(segs) >= 4:
        owner, repo, branch, rest = segs[0], segs[1], segs[2], "/".join(segs[3:])
        return {
            "owner": owner, "repo": repo, "branch": branch, "path": rest,
            "raw": f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{rest}",
            "mirror": f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{branch}/{rest}",
        }
    if host in ("github.com", "www.github.com") and len(segs) >= 2:
        owner, repo = segs[0], segs[1]
        if len(segs) >= 5 and segs[2] == "blob":
            branch, rest = segs[3], "/".join(segs[4:])
            return {
                "owner": owner, "repo": repo, "branch": branch, "path": rest,
                "raw": f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{rest}",
                "mirror": f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{branch}/{rest}",
            }
        branch, rest = "HEAD", "README.md"
        if len(segs) >= 4 and segs[2] in ("tree", "blob") and segs[3]:
            branch = segs[3]
        mirror_branch = "main" if branch == "HEAD" else branch
        return {
            "owner": owner, "repo": repo, "branch": branch, "path": rest,
            "raw": f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{rest}",
            "mirror": f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{mirror_branch}/{rest}",
        }
    if host == "cdn.jsdelivr.net" and len(segs) >= 3 and segs[0] == "gh":
        owner, repo_at = segs[1], segs[2]
        repo, _, branch = repo_at.partition("@")
        if not repo:
            return None
        branch = branch or "main"
        rest = "/".join(segs[3:]) or "README.md"
        return {
            "owner": owner, "repo": repo, "branch": branch, "path": rest,
            "raw": f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{rest}",
            "mirror": f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{branch}/{rest}",
        }
    return None


def to_raw_url(url: str) -> str:
    """把 GitHub 页面地址转成可直接抓取的 raw 地址；非 GitHub 原样返回。"""
    info = parse_github_url(url)
    return info["raw"] if info else (url or "").strip()


def mirror_url(url: str) -> str:
    """返回 jsDelivr 镜像地址；非 GitHub 返回空字符串。"""
    info = parse_github_url(url)
    return info["mirror"] if info else ""


def name_from_url(url: str) -> str:
    info = parse_github_url(url)
    if info:
        fname = info["path"].split("/")[-1] if info.get("path") else "README.md"
        return f"{info['owner']}/{info['repo']} · {fname}"[:60]
    host = urlparse(url).netloc or url
    return host[:60]


def normalize_sources(raw) -> tuple[list[dict], list[str]]:
    """把检索源列表（字符串或 v2 字典）规范化成 v2 结构，返回 (sources, warns)。
    非法地址/重复项丢弃并告警；名称截断 60 字；未知 type 归 web；最多 20 个源。"""
    if not isinstance(raw, list):
        return [], ["检索源需为列表"]
    out: list[dict] = []
    warns: list[str] = []
    seen_urls: set[str] = set()
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw):
        if isinstance(item, str):
            url = item.strip()
            stype, name, enabled, sid = "", "", True, ""
        elif isinstance(item, dict):
            url = str(item.get("url") or "").strip()
            raw_type = str(item.get("type") or "").strip().lower()
            stype = raw_type
            name = str(item.get("name") or "").strip()
            enabled = item.get("enabled", True)
            sid = str(item.get("id") or "").strip()
        else:
            warns.append(f"第 {idx + 1} 个检索源格式非法，已忽略")
            continue
        p = urlparse(url)
        if not url or p.scheme not in ("http", "https") or not p.netloc:
            warns.append(f"第 {idx + 1} 个检索源地址非法（需 http/https）：{url[:80]!r}，已忽略")
            continue
        if url in seen_urls:
            warns.append(f"重复的检索源已忽略：{url[:80]}")
            continue
        if len(out) >= MAX_FREE_SOURCES:
            warns.append(f"检索源超过上限 {MAX_FREE_SOURCES} 个，其余已忽略")
            break
        if stype not in ("web", "github"):
            if stype:
                warns.append(f"第 {idx + 1} 个检索源类型 {stype!r} 未知，已按网页类处理")
                stype = "web"
            else:
                stype = guess_source_type(url)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", sid or "") or sid in seen_ids:
            base_sid = _hash_id("gh" if stype == "github" else "web", url)
            sid, n = base_sid, 1
            while sid in seen_ids:
                sid = f"{base_sid}{n}"
                n += 1
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() not in ("0", "false", "no", "off", "")
        else:
            enabled = bool(enabled)
        seen_urls.add(url)
        seen_ids.add(sid)
        out.append({
            "id": sid,
            "type": stype,
            "name": (name or name_from_url(url))[:60],
            "url": url,
            "enabled": enabled,
        })
    return out, warns


def legacy_to_v2(urls) -> list[dict]:
    if not isinstance(urls, list):
        return default_sources_v2()
    norm, _ = normalize_sources([u for u in urls if isinstance(u, str)])
    return norm if norm else default_sources_v2()


def v2_to_legacy(sources) -> list[str]:
    """v2 → 旧版 free_sources（仅启用源的 URL 列表），供旧版本降级兼容读取。"""
    return [s["url"] for s in (sources or []) if isinstance(s, dict) and s.get("enabled", True) and s.get("url")]


# ---------- 日期提取 ----------

_ISO_DATE = r"(20\d\d)-(\d{1,2})-(\d{1,2})"
_CN_DATE = r"(20\d\d)\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"


def _norm_date(y, m, d) -> str:
    try:
        return datetime.date(int(y), int(m), int(d)).isoformat()
    except (TypeError, ValueError):
        return ""


def _yearless_date(month: int, day: int, today: datetime.date) -> str:
    """无年份的「M月D日」：按当前年推断，若晚于今天（+1 天容差）则视为去年（跨年场景）。"""
    try:
        d = datetime.date(today.year, month, day)
    except ValueError:
        return ""
    if d > today:
        try:
            d = datetime.date(today.year - 1, month, day)
        except ValueError:
            return ""
    return d.isoformat()


def extract_latest_checked(text: str, today: datetime.date | None = None) -> str:
    """提取页面/清单自带的最新核实或更新日期，返回 ISO 字符串（YYYY-MM-DD），没有则空串。"""
    if not text:
        return ""
    today = today or datetime.date.today()
    dates: list[str] = []

    def add(v):
        if v:
            dates.append(v)

    # 页面级强标注：目录数据更新 / 资料最后整理 / Last reviewed / Last updated / last sync
    for pat in (
        r"目录数据更新\s*[:：]?\s*" + _ISO_DATE,
        r"资料最后整理\s*[:：]?\s*" + _CN_DATE,
        r"(?i)Last\s+(?:reviewed|updated)\s*[:：]?\s*\**\s*" + _ISO_DATE,
        r"(?i)last\s+sync\s*[:：]?\s*" + _ISO_DATE,
    ):
        for m in re.finditer(pat, text):
            g = m.groups()
            add(_norm_date(*g) if len(g) == 3 else "")
    # 条目级：最近核查 / Last checked（ISO 或 中文年月日）
    for m in re.finditer(
        r"(?:最近核查|Last\s+checked)\s*[:：]?\s*\**\s*(?:(20\d\d-\d{1,2}-\d{1,2})|(20\d\d)\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日)",
        text, re.I,
    ):
        if m.group(1):
            y, mo, d = re.match(_ISO_DATE, m.group(1)).groups()
            add(_norm_date(y, mo, d))
        else:
            add(_norm_date(m.group(2), m.group(3), m.group(4)))
    # aihot 风格：「12月30日核实」
    for m in re.finditer(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*核实", text):
        add(_yearless_date(int(m.group(1)), int(m.group(2)), today))
    return max(dates) if dates else ""


# ---------- aihot.news 卡片结构解析 ----------

_TITLE_RE = re.compile(r'class="text-ui-body font-semibold text-ink">\s*([^<]+?)\s*<')
_DESC_RE = re.compile(r'title="([^"]{15,})"[^>]*class="block truncate')
_AMOUNT_RE = re.compile(r'class="mono[^"]*text-accent">\s*([^<]+?)\s*<')
_TAG_RE = re.compile(r'class="whitespace-nowrap[^"]*">\s*([^<]+?)\s*<')
_LINK_RE = re.compile(r'<a href="(https?://[^"]+)"[^>]*>\s*去领|查看')
_ANYLINK_RE = re.compile(r'<a href="(https?://[^"]+)"')
_DATE_RE = re.compile(r'(\d{1,2}月\d{1,2}日)核实')

# 产品内额度（不可当通用 API 渠道接入）：积分/签到/登录领/生成歌曲等
_PRODUCT_ONLY_HINTS = ("积分", "Credits", "首歌", "签到", "登录领")


def _classify(title: str) -> str:
    t = title or ""
    if any(k in t for k in _PRODUCT_ONLY_HINTS):
        return "points"
    if any(k in t for k in ("限免", "限时免费", "免费密钥", "免费调用", "免费转写")):
        return "limited"
    return "tier"


def parse_aihot_html(html: str) -> list[dict]:
    """按标题锚点切块，逐块提取 标题/描述/条件/额度/入口。"""
    marks = [m.start() for m in _TITLE_RE.finditer(html)]
    items = []
    for i, start in enumerate(marks):
        end = marks[i + 1] if i + 1 < len(marks) else min(len(html), start + 6000)
        block = html[start:end]
        tm = _TITLE_RE.search(block)
        if not tm:
            continue
        title = tm.group(1).strip()
        if not title or len(title) < 4:
            continue
        desc = ""
        dm = _DESC_RE.search(block)
        if dm:
            desc = dm.group(1).strip()
        amount = ""
        am = _AMOUNT_RE.search(block)
        if am:
            amount = am.group(1).strip()
        tags = _TAG_RE.findall(block)
        checked = ""
        for t in tags:
            if "核实" in t:
                checked = t.strip()
                break
        # 入口链接：优先"去领/查看"按钮，其次块内任意外链
        signup = ""
        lm = _LINK_RE.search(block)
        if lm:
            signup = lm.group(1)
        else:
            am2 = _ANYLINK_RE.search(block)
            if am2:
                signup = am2.group(1)
        quota_parts = [p for p in (amount, desc) if p]
        quota = "；".join(quota_parts) if quota_parts else "以官网说明为准"
        notes = " · ".join(tags[:5]) if tags else ""
        items.append({
            "name": title,
            "kind": _classify(title),
            "base_url": "",
            "models": [],
            "needs_key": True,
            "quota": quota,
            "notes": notes,
            "signup": signup,
            "checked": checked,
        })
    return items


def _strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s or "").strip()


def _iter_ld_json(html: str):
    """遍历页面中所有可解析的 JSON-LD 块。"""
    for raw in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            data = json.loads(raw.strip())
        except (json.JSONDecodeError, TypeError):
            continue
        yield data


def _walk_offers(node, out: list) -> None:
    """在任意 JSON 结构中递归收集 Offer（兼容 mainEntity / ItemList 嵌套位置变化）。"""
    if isinstance(node, list):
        for x in node:
            _walk_offers(x, out)
        return
    if not isinstance(node, dict):
        return
    if node.get("@type") == "Offer" and str(node.get("name") or "").strip():
        out.append(node)
        return
    for key in ("mainEntity", "itemListElement", "itemList", "hasOfferCatalog", "offers", "item", "children"):
        val = node.get(key)
        if isinstance(val, (dict, list)):
            _walk_offers(val, out)


def parse_ld_json(html: str) -> list[dict]:
    """从内嵌 JSON-LD（CollectionPage/ItemList/Offer）抽取免费额度条目。
    C2：合并页面中**所有**含 Offer 的 JSON-LD 块（不再遇到第一个块就停）。"""
    seen = set()
    items = []
    for data in _iter_ld_json(html):
        offers: list = []
        _walk_offers(data, offers)
        for off in offers:
            raw_name = str(off.get("name") or "").strip()
            if not raw_name:
                continue
            clean = re.sub(r"[（(][^）)]*[）)]\s*$", "", raw_name).strip()
            name = clean.split(" · ", 1)[0].strip() if " · " in clean else (clean or raw_name)
            seller = ""
            sl = off.get("seller")
            if isinstance(sl, dict):
                seller = str(sl.get("name") or "").strip()
            final_name = name or seller or raw_name
            key = (final_name, raw_name)
            if key in seen:
                continue
            seen.add(key)
            items.append({
                "name": final_name,
                "kind": _classify(raw_name),
                "base_url": "",
                "models": [],
                "needs_key": True,
                "quota": raw_name,
                "notes": seller,
                "signup": str(off.get("url") or "").strip(),
                "checked": "",
            })
    return items


def parse_next_data(html: str) -> list[dict]:
    """兜底：解析 <script id="__NEXT_DATA__"> 内嵌 JSON，递归寻找 services 列表或 Offer。"""
    m = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S | re.I)
    if not m:
        return []
    try:
        data = json.loads(m.group(1).strip())
    except (json.JSONDecodeError, TypeError):
        return []
    found: list[dict] = []

    def walk(node, depth=0):
        if depth > 12 or len(found) > 120:
            return
        if isinstance(node, list):
            for x in node:
                walk(x, depth + 1)
            return
        if not isinstance(node, dict):
            return
        if node.get("@type") == "Offer" and str(node.get("name") or "").strip():
            found.append(node)
            return
        for key in ("services", "items", "data", "deals", "list"):
            val = node.get(key)
            if isinstance(val, list) and val and all(isinstance(x, dict) and (x.get("name") or x.get("title")) for x in val):
                try:
                    parsed = parse_catalog_json(val)
                except Exception:
                    parsed = []
                if parsed:
                    found.extend(parsed)  # type: ignore[arg-type]
                    return
        for v in node.values():
            if isinstance(v, (dict, list)):
                walk(v, depth + 1)

    walk(data)
    out = []
    for f in found:
        if "name" in f and "@type" not in f:
            out.append(f)  # 已是目录条目结构
            continue
        raw_name = str(f.get("name") or "").strip()
        if not raw_name:
            continue
        out.append({
            "name": raw_name.split(" · ", 1)[0].strip() if " · " in raw_name else raw_name,
            "kind": _classify(raw_name),
            "base_url": "",
            "models": [],
            "needs_key": True,
            "quota": raw_name,
            "notes": "",
            "signup": str(f.get("url") or "").strip(),
            "checked": "",
        })
    # 去重
    seen, uniq = set(), []
    for it in out:
        if it["name"] in seen:
            continue
        seen.add(it["name"])
        uniq.append(it)
    return uniq


def parse_jidan_html(html: str) -> list[dict]:
    """解析赛博鸡蛋 jidan.si/deals/free-api 表格（平台 | 额度与条件 | 申请与接入，含 base_url）。"""
    items = []
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.S):
        if "topic-directory-name" not in row:
            continue
        nm = re.search(r'topic-directory-name[^>]*>\s*([^<]+?)\s*<', row)
        if not nm:
            continue
        name = nm.group(1).strip()
        if not name:
            continue
        base_url = ""
        bm = re.search(r'data-copy-baseurl="([^"]+)"', row)
        if bm:
            base_url = bm.group(1).strip().rstrip("/")
        quota = ""
        qm = re.search(r'<p(?![^>]*entry-note)[^>]*>\s*(.*?)\s*</p>', row, re.S)
        if qm:
            quota = _strip_tags(qm.group(1))
        note = ""
        em = re.search(r'<p[^>]*entry-note[^>]*>\s*(.*?)\s*</p>', row, re.S)
        if em:
            note = _strip_tags(em.group(1))
        signup = ""
        sm = re.search(r'<a[^>]*topic-directory-button[^>]*href="([^"]+)"', row)
        if sm:
            signup = sm.group(1).strip()
        items.append({
            "name": name,
            "kind": "tier",
            "base_url": base_url,
            "models": [],
            "needs_key": True,
            "quota": quota or "以官网说明为准",
            "notes": note,
            "signup": signup,
            "checked": "",
        })
    return items


def parse_html_generic(html: str) -> list[dict]:
    """通用兜底：提取页内带文字的 https 外链作为候选，避免站点改版时一无所获。"""
    items = []
    seen = set()
    for m in re.finditer(r'<a\b[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>', html, re.S):
        url, inner = m.group(1), _strip_tags(m.group(2))
        if not inner or len(inner) < 4:
            continue
        if any(k in inner for k in ("跳转", "详情", "查看", "更多", "首页", "登录")):
            continue
        if url in seen:
            continue
        seen.add(url)
        items.append({
            "name": inner[:40],
            "kind": _classify(inner),
            "base_url": "",
            "models": [],
            "needs_key": True,
            "quota": "页面未提供额度，见官网",
            "notes": "",
            "signup": url,
            "checked": "",
        })
        if len(items) >= 30:
            break
    return items


# ---------- JSON 目录格式解析 ----------

def parse_catalog_json(obj) -> list[dict]:
    """支持 {"services":[...]} 或直接数组；字段宽松映射。"""
    services = []
    if isinstance(obj, dict):
        services = obj.get("services") or obj.get("items") or obj.get("data") or []
    elif isinstance(obj, list):
        services = obj
    out = []
    for s in services:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or s.get("title") or "").strip()
        if not name:
            continue
        out.append({
            "name": name,
            "kind": s.get("kind") or _classify(name),
            "base_url": str(s.get("base_url") or "").strip(),
            "models": [str(m) for m in (s.get("models") or []) if m],
            "needs_key": bool(s.get("needs_key", True)),
            "quota": str(s.get("quota") or s.get("description") or "以服务商说明为准"),
            "notes": str(s.get("notes") or ""),
            "signup": str(s.get("signup") or s.get("url") or ""),
            "checked": str(s.get("checked") or ""),
        })
    return out


# ---------- Markdown 清单解析（GitHub 订阅类） ----------

def _strip_md(s: str) -> str:
    s = s or ""
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = s.replace("~~", "").replace("**", "").replace("__", "")
    s = s.replace("`", "")
    return html_mod.unescape(s).strip()


def _md_cells(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", s)]


def _is_sep_row(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", (c or "").replace(" ", "")) for c in cells)


def _cell_href(cell: str) -> str:
    m = re.search(r'href="(https?://[^"]+)"', cell or "")
    if m:
        return m.group(1).strip()
    m = re.search(r"\]\((https?://[^)]+)\)", cell or "")
    return m.group(1).strip() if m else ""


def _col_idx(header_lower: list[str], keys: tuple[str, ...]) -> int:
    for k in keys:
        for i, h in enumerate(header_lower):
            if k in h:
                return i
    return -1


def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (s or "").lower())


def _awesome_detail_map(text: str) -> dict:
    """从 awesome 清单的「提供商详情」段落抽取 base_url 与示例模型 ID（按规范化名称索引）。"""
    details: dict[str, dict] = {}
    # 只取「## 提供商详情」之后的内容（没有该标题则全文扫描 ### 段落）
    pos = text.find("## 提供商详情")
    body = text[pos:] if pos >= 0 else text
    marks = list(re.finditer(r"(?m)^###\s+(.+?)\s*$", body))
    for i, m in enumerate(marks):
        heading = m.group(1)
        name = _strip_md(heading).strip()
        name = re.sub(r"^[\W_★⭐\s]+", "", name).strip()
        if not name or len(name) > 60:
            continue
        end = marks[i + 1].start() if i + 1 < len(marks) else len(body)
        sec = body[m.end():end]
        # 下一个 ## 大标题截断
        sec = re.split(r"(?m)^##\s+", sec, 1)[0]
        base = ""
        bm = re.search(r"(?i)Base\s*URL\s*[:：]\s*`?(https?://[^\s`·<)\]]+)", sec)
        if bm:
            base = bm.group(1).strip().rstrip("/")
        models = []
        for cm in re.finditer(r"<code>([^<]{1,80})</code>", sec):
            mid = html_mod.unescape(cm.group(1)).strip()
            if mid and mid not in models:
                models.append(mid)
            if len(models) >= 20:
                break
        details[_norm_name(name)] = {"base_url": base, "models": models, "name": name}
    return details


def _lookup_detail(details: dict, name: str) -> dict:
    key = _norm_name(name)
    if key in details:
        return details[key]
    for k, v in details.items():
        if k and key and (k.startswith(key) or key.startswith(k)) and min(len(k), len(key)) >= 4:
            return v
    return {}


def _parse_awesome_table(text: str, page_checked: str) -> tuple[list[dict], str]:
    """解析 awesome-freellm-apis 的 Provider 表格；返回 (items, parser_tag)。"""
    lines = text.splitlines()
    header_i = -1
    header: list[str] = []
    for i, line in enumerate(lines):
        if "|" not in line:
            continue
        cells = _md_cells(line)
        low = [c.strip().lower() for c in cells]
        has_provider = any(c == "provider" or "提供商" in c for c in low)
        has_models = any(c in ("models", "模型数", "模型数量") for c in low)
        if has_provider and has_models:
            header_i, header = i, cells
            break
    if header_i < 0:
        return [], ""
    low = [c.lower() for c in header]
    name_i = _col_idx(low, ("provider", "提供商"))
    models_i = _col_idx(low, ("models", "模型数", "模型数量"))
    access_i = _col_idx(low, ("access", "门槛", "访问", "条件"))
    ctx_i = _col_idx(low, ("max ctx", "ctx", "context", "上下文"))
    mod_i = _col_idx(low, ("modalit", "模态"))
    key_i = _col_idx(low, ("api key", "key", "获取", "申请"))
    guide_i = _col_idx(low, ("guide", "详情", "指南"))
    details = _awesome_detail_map(text)
    items: list[dict] = []
    j = header_i + 1
    # 跳过表头分隔行
    while j < len(lines) and lines[j].strip().startswith("|"):
        cells = _md_cells(lines[j])
        j += 1
        if _is_sep_row(cells):
            continue
        if name_i >= len(cells):
            continue
        name = _strip_md(cells[name_i])
        name = re.sub(r"[†‡*]+$", "", name).strip()
        if not name or name in ("Total", "总计") or not _norm_name(name):
            continue
        def cell(idx):
            return cells[idx] if 0 <= idx < len(cells) else ""
        access = _strip_md(cell(access_i))
        if re.search(r"no\s+public\s+api|不含公开", access, re.I):
            continue
        mcount = _strip_md(cell(models_i))
        ctx = _strip_md(cell(ctx_i))
        mod = _strip_md(cell(mod_i))
        parts = []
        if access:
            parts.append(f"门槛: {access}")
        if ctx:
            parts.append(f"上下文: {ctx}")
        if mod:
            parts.append(f"模态: {mod}")
        if mcount and mcount not in ("-", "—"):
            parts.append(f"约 {mcount} 个模型")
        quota = " · ".join(parts) if parts else "以服务商说明为准"
        signup = _cell_href(cell(key_i)) or _cell_href(cell(guide_i))
        det = _lookup_detail(details, name)
        kind = "limited" if re.search(r"credit", access, re.I) else "tier"
        notes = "来源: GitHub 订阅清单（awesome-freellm-apis）"
        if mcount and mcount not in ("-", "—"):
            notes += f" · 收录 {mcount} 个免费模型"
        items.append({
            "name": name,
            "kind": kind,
            "base_url": (det.get("base_url") or "").strip(),
            "models": list(det.get("models") or []),
            "needs_key": True,
            "quota": quota,
            "notes": notes,
            "signup": signup,
            "checked": page_checked,
        })
    return items, "md-awesome"


_MODEL_TOKEN_STOP = {
    "model", "models", "id", "key", "api", "base_url", "baseurl", "url", "http", "https",
    "openai", "anthropic", "completions", "responses", "v1", "v1beta", "rpm", "rpd", "tpm",
    "free", "tier", "yes", "no", "true", "false", "null", "none", "json", "markdown",
}


def _extract_backtick_models(body: str) -> list[str]:
    out: list[str] = []
    for m in re.finditer(r"`([^`\n]{1,80})`", body):
        tok = html_mod.unescape(m.group(1)).strip()
        if not tok or "://" in tok or " " in tok or "/" in tok and tok.startswith("/"):
            continue
        if tok.lower() in _MODEL_TOKEN_STOP or tok.isdigit():
            continue
        if not re.fullmatch(r"[A-Za-z0-9@][A-Za-z0-9_.:/\-]{1,60}", tok):
            continue
        # 排除路径/端点样式（如 /v1/chat/completions）与纯大写缩写
        if tok.count("/") >= 3 or tok.startswith("v1/"):
            continue
        if tok not in out:
            out.append(tok)
        if len(out) >= 12:
            break
    return out


def _parse_markdown_sections(text: str, page_checked: str) -> tuple[list[dict], str]:
    """解析 CYBIRD-D/FREE-LLM-API-Provider 风格的分段说明（### 提供商 + 最近核查/接口地址/官方资料）。"""
    marks = list(re.finditer(r"(?m)^###\s+(.+?)\s*$", text))
    if not marks:
        return [], ""
    items: list[dict] = []
    for i, m in enumerate(marks):
        heading_raw = m.group(1).strip()
        if "~~" in heading_raw:
            continue  # 划线段落 = 已停止/不可用
        if re.search(r"已停止服务|已下线|停止运营|discontinued", heading_raw, re.I):
            continue
        name = _strip_md(heading_raw)
        name = re.sub(r"^[\W_★⭐\s]+", "", name).strip()
        if not name or len(name) > 80 or name in ("Contents", "目录", "Table of Contents"):
            continue
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[m.end():end]
        body = re.split(r"(?m)^##\s+", body, 1)[0]
        first_lines = "\n".join(body.strip().splitlines()[:4])
        if re.search(r"已停止服务|已下线|停止运营|discontinued", first_lines, re.I):
            continue
        sec_checked = extract_latest_checked(body) or page_checked
        base_url = ""
        # 优先找带关键词的行（接口地址 / API 地址 / Base URL / endpoint）
        for line in body.splitlines():
            if not re.search(r"(?i)接口地址|API\s*地址|base\s*url|endpoint|调用地址|请求地址", line):
                continue
            um = re.search(r"`(https?://[^\s`]+)`", line) or re.search(r"(https?://[^\s`<>()（）]+)", line)
            if um:
                base_url = um.group(1).strip().rstrip("/.,;，；。")
                if "停止" in line:
                    base_url = ""
                    continue
                break
        if not base_url:
            # 兜底：行内反引号 URL 且疑似 API 域名
            for line in body.splitlines():
                for um in re.finditer(r"`(https?://[^\s`]+)`", line):
                    u = um.group(1).strip().rstrip("/.,;，；。")
                    host = urlparse(u).netloc.lower()
                    if host.startswith("api.") or host.startswith("api-") or "/v1" in u or "api" in host.split(".")[0]:
                        base_url = u
                        break
                if base_url:
                    break
        # 注册/官方入口：优先官方资料行内的链接，其次正文第一个外链
        signup = ""
        for line in body.splitlines():
            if re.search(r"官方资料|官方网站|官网|控制台|申请|注册|文档", line):
                lm = re.search(r"\]\((https?://[^)]+)\)", line)
                if lm:
                    signup = lm.group(1).strip()
                    break
        if not signup:
            lm = re.search(r"\]\((https?://[^)]+)\)", body)
            if lm:
                signup = lm.group(1).strip()
        # 额度摘要：blockquote 首段（去掉核查日期）+ 首条要点
        quota_parts = []
        for line in body.splitlines():
            s = line.strip()
            if s.startswith(">"):
                q = s.lstrip(">").strip()
                q = re.sub(r"最近核查\s*[:：].*$", "", q).strip(" 。.;；")
                q = re.sub(r"Last\s+checked\s*[:：].*$", "", q, flags=re.I).strip(" 。.;；")
                if q and len(q) >= 4 and not quota_parts:
                    quota_parts.append(_strip_md(q))
            elif re.match(r"^[-*]\s+", s) and len(quota_parts) < 2 and "最近核查" not in s:
                q = _strip_md(re.sub(r"^[-*]\s+", "", s))
                if q and len(q) >= 6:
                    quota_parts.append(q)
            if len(quota_parts) >= 2:
                break
        quota = "；".join(quota_parts)[:220] if quota_parts else "以服务商说明为准"
        if base_url and base_url.lower() in ("https://", "http://"):
            base_url = ""
        if not base_url and (not quota_parts or re.search(r"(?i)pricing|价格追踪|数据日期|pricing tracker", name)):
            continue
        notes = "来源: GitHub 订阅清单（FREE-LLM-API-Provider）"
        models = _extract_backtick_models(body)
        kind = "tier"
        head_text = body[:500]
        if re.search(r"一次性|体验金|限时|限免|即将|即将结束", head_text):
            kind = "limited"
        elif "免 Key" in head_text or "无需 Key" in head_text or "无需注册" in head_text:
            kind = "keyless"
        items.append({
            "name": name,
            "kind": kind,
            "base_url": base_url,
            "models": models,
            "needs_key": kind != "keyless",
            "quota": quota,
            "notes": notes,
            "signup": signup,
            "checked": sec_checked,
        })
    return items, "md-provider"


def parse_markdown_catalog(text: str, today: datetime.date | None = None) -> list[dict]:
    """统一入口：识别两类 GitHub 订阅清单（Provider 表格 / ### 分段说明）。"""
    if not text or not text.strip():
        return []
    page_checked = extract_latest_checked(text, today)
    items, tag = _parse_awesome_table(text, page_checked)
    if items:
        return items
    items, tag = _parse_markdown_sections(text, page_checked)
    return items


def detect_markdown_style(text: str) -> str:
    """返回 'md-awesome' / 'md-provider' / ''（便于诊断解析方式）。"""
    if not text:
        return ""
    page_checked = extract_latest_checked(text)
    items, tag = _parse_awesome_table(text, page_checked)
    if items:
        return "md-awesome"
    items, tag = _parse_markdown_sections(text, page_checked)
    if items:
        return "md-provider"
    return ""


# ---------- 抓取 ----------

def _looks_like_html(text: str) -> bool:
    head = text[:600].lower()
    return "<html" in head or "<!doctype html" in head or "</body>" in text[:5000].lower() or "<head" in head


async def _github_last_commit(client: httpx.AsyncClient, url: str) -> str:
    """尽力用 GitHub API 取该文件最近提交日期（失败不影响主流程）。"""
    info = parse_github_url(url)
    if not info:
        return ""
    api = (f"https://api.github.com/repos/{info['owner']}/{info['repo']}/commits"
           f"?path={info['path']}&sha={info['branch']}&per_page=1")
    try:
        resp = await client.get(api, headers={**_UA, "Accept": "application/vnd.github+json"},
                                timeout=httpx.Timeout(connect=4, read=6, write=4, pool=4))
        if resp.status_code != 200:
            return ""
        data = resp.json()
        if isinstance(data, list) and data:
            date = ((data[0].get("commit") or {}).get("committer") or {}).get("date") or ""
            return str(date)[:10]
    except Exception:
        return ""
    return ""


def _parse_error_reason(e: Exception) -> str:
    if isinstance(e, httpx.TimeoutException):
        return "超时"
    if isinstance(e, httpx.ConnectError):
        return "连接失败/网络不可达"
    return f"网络错误 {type(e).__name__}"


async def fetch_source(client: httpx.AsyncClient, url: str, source_type: str | None = None,
                       with_commit: bool = False) -> dict:
    """抓取并解析一个源。返回 {ok, kind, items, error, meta}。
    支持 GitHub raw 地址自动转换 + jsDelivr 镜像兜底；失败时区分 超时 / 非 200 / 结构无法识别。"""
    stype = source_type or guess_source_type(url)
    url = (url or "").strip()
    candidates: list[tuple[str, bool]] = []
    if parse_github_url(url):
        raw = to_raw_url(url)
        mir = mirror_url(url)
        candidates.append((raw, False))
        if mir and mir != raw:
            candidates.append((mir, True))
    else:
        candidates.append((url, False))

    last_err = ""
    last_status = 0
    resp = None
    final_url = candidates[0][0]
    via_mirror = False
    for cand_url, is_mirror in candidates:
        try:
            r = await client.get(cand_url, headers=_UA, timeout=httpx.Timeout(connect=12, read=30, write=12, pool=12))
        except Exception as e:
            last_err = _parse_error_reason(e) + f"（{type(e).__name__}）"
            continue
        last_status = r.status_code
        if r.status_code != 200:
            last_err = f"HTTP {r.status_code}"
            continue
        resp, final_url, via_mirror = r, cand_url, is_mirror
        break
    if resp is None:
        meta = {
            "status": last_status, "bytes": 0, "parser": "-", "item_count": 0,
            "latest_checked": "", "via_mirror": False, "fetched_at": int(time.time()),
            "final_url": final_url, "source_type": stype,
        }
        return {"ok": False, "kind": "-", "items": [], "error": (last_err or "抓取失败")[:200], "meta": meta}

    raw_bytes = len(resp.content or b"")
    raw_text = resp.text or ""
    text = raw_text.lstrip("\ufeff \t\r\n")
    meta = {
        "status": resp.status_code, "bytes": raw_bytes, "parser": "", "item_count": 0,
        "latest_checked": "", "via_mirror": via_mirror, "fetched_at": int(time.time()),
        "final_url": final_url, "source_type": stype,
    }
    items: list[dict] = []
    parser = ""
    kind = "html"
    err = ""

    if text[:1] in "{[":
        try:
            items = parse_catalog_json(json.loads(text))
            parser = "json"
            kind = "json"
        except json.JSONDecodeError as e:
            err = f"JSON 解析失败: {e}"[:200]
            parser = "json"
    elif _looks_like_html(text):
        items = parse_ld_json(text)
        if items:
            parser, kind = "jsonld", "jsonld"
        if not items:
            items = parse_next_data(text)
            if items:
                parser, kind = "nextdata", "html"
        if not items:
            items = parse_jidan_html(text)
            if items:
                parser, kind = "html", "html"
        if not items:
            items = parse_aihot_html(text)
            if items:
                parser, kind = "html", "html"
        if not items:
            items = parse_html_generic(text)
            if items:
                parser, kind = "generic", "html"
        if not items:
            err = "页面结构未能解析出条目（网站可能改版）"
            parser = "html"
    else:
        # Markdown / 纯文本清单
        style = detect_markdown_style(text)
        items = parse_markdown_catalog(text)
        if items:
            parser = style or "md"
            kind = "md"
        elif stype == "github":
            err = "Markdown 清单未识别到提供商表格或条目（仓库可能改版）"
            parser = "md"
        else:
            items = parse_html_generic(text)
            if items:
                parser, kind = "generic", "html"
            else:
                err = "返回内容不是可识别的网页或清单（可能需要镜像或地址已变更）"
                parser = "text"

    if items and not err:
        meta["parser"] = parser
        meta["item_count"] = len(items)
        meta["latest_checked"] = extract_latest_checked(raw_text)
        if with_commit and stype == "github":
            try:
                cdate = await _github_last_commit(client, url)
                if cdate:
                    meta["repo_updated"] = cdate
            except Exception:
                pass
        return {"ok": True, "kind": kind, "items": items, "error": "", "meta": meta}

    meta["parser"] = parser or "-"
    meta["item_count"] = 0
    return {"ok": False, "kind": kind, "items": [], "error": err or "解析失败", "meta": meta}


# ---------- 去重比对 ----------

# 通用英文词，非品牌标识，聚类/去重时忽略，避免 token/api/model 等通用词把无关条目并成同源
_TOKEN_STOPWORDS = {
    "token", "tokens", "api", "apis", "free", "model", "models",
    "credit", "credits", "key", "keys", "plan", "pro", "trial", "tier",
    "min", "max", "day", "days", "week", "month", "year",
    "new", "user", "users", "daily", "weekly", "monthly",
    "openai", "chat", "com", "org", "net", "v1", "v2", "v3",
}


def _name_tokens(name: str) -> set[str]:
    """从条目名提取品牌词：ASCII 词（≥3字母，小写，过滤通用停用词）+ 首个中文连串（品牌前缀，2-8字）。"""
    tokens = set()
    for tok in re.findall(r"[A-Za-z]{3,}", name):
        tok = tok.lower()
        if tok not in _TOKEN_STOPWORDS:
            tokens.add(tok)
    cjk_runs = re.findall(r"[\u4e00-\u9fff]{2,}", name)
    if cjk_runs:
        brand = cjk_runs[0][:8]
        tokens.add(brand)
        if len(brand) >= 4:
            tokens.add(brand[:2])  # 长品牌再留前两字，兼容缩写式标题
    return tokens


def annotate_duplicates(items: list[dict], existing: list[dict]) -> None:
    """给 items 打 existing 标记：与目录现有条目疑似重复时记录其名字与 id。
    匹配策略：现有条目的品牌词作为子串出现在检索标题中即判疑似重复。"""
    ex_tokens = []
    for e in existing:
        toks = _name_tokens(e.get("name", ""))
        if toks:
            ex_tokens.append((e["name"], e.get("id", ""), toks))
    for it in items:
        it["existing"] = ""
        it["existing_id"] = ""
        title = (it.get("name") or "").lower()
        if not title:
            continue
        for ename, eid, etoks in ex_tokens:
            if any(tok in title for tok in etoks):
                it["existing"] = ename
                it["existing_id"] = eid
                break


# ---------- 跨源去重合并 ----------

_KIND_RANK = {"tier": 0, "keyless": 1, "limited": 2, "points": 3}


def _merge_entries(items: list[dict]) -> list[dict]:
    """跨源去重合并：按品牌词聚类，每簇选一条优选（含 base_url+models 优先）。"""
    clusters = []
    for it in items:
        toks = _name_tokens(it.get("name", ""))
        host = None
        for cl in clusters:
            if toks & cl["tokens"]:
                host = cl
                break
        if host is None:
            host = {"tokens": set(toks), "members": []}
            clusters.append(host)
        else:
            host["tokens"] |= toks
        host["members"].append(it)

    def _score(it):
        has_bm = 1 if (it.get("base_url") and it.get("models")) else 0
        rank = _KIND_RANK.get(it.get("kind", "tier"), 3)
        fields = sum(1 for k in ("base_url", "models", "quota", "signup", "notes") if it.get(k))
        return (has_bm, -rank, fields)

    merged = []
    for cl in clusters:
        best = max(cl["members"], key=_score)
        out = dict(best)
        srcs = {m.get("_source") for m in cl["members"] if m.get("_source")}
        out["from_sources"] = len(srcs)
        alts = []
        for m in cl["members"]:
            if m is best:
                continue
            d = dict(m)
            d.pop("_source", None)
            alts.append(d)
        out["alternatives"] = alts
        out.pop("_source", None)
        merged.append(out)
    merged.sort(key=lambda m: (
        0 if (m.get("base_url") and m.get("models")) else 1,
        _KIND_RANK.get(m.get("kind", "tier"), 3),
        m.get("name", ""),
    ))
    return merged