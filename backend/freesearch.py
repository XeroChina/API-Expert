# -*- coding: utf-8 -*-
"""免费资源在线检索：手动触发抓取源页面，解析服务条目，去重比对供预览导入。

支持两类源：
1. HTML 页面（内置解析器适配 aihot.news/free-tokens 的卡片结构）
2. JSON 目录（返回 {"services": [...]} 或直接数组，字段与目录条目一致）
"""
import json
import re

import httpx

DEFAULT_SOURCES = ["https://aihot.news/free-tokens", "https://jidan.si/deals/free-api"]

_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ZhuanJia/1.1"}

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


def parse_ld_json(html: str) -> list[dict]:
    """从内嵌 JSON-LD（CollectionPage/ItemList/Offer）抽取免费额度条目（aihot.news 改版后走此路径）。"""
    items = []
    for raw in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S):
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(data, dict):
            continue
        me = data.get("mainEntity")
        lst = me.get("itemListElement") if isinstance(me, dict) else data.get("itemListElement")
        if not isinstance(lst, list) or not lst:
            continue
        for it in lst:
            if not isinstance(it, dict):
                continue
            off = it.get("item")
            if not isinstance(off, dict) or off.get("@type") != "Offer":
                continue
            raw_name = str(off.get("name") or "").strip()
            if not raw_name:
                continue
            clean = re.sub(r"[（(][^）)]*[）)]\s*$", "", raw_name).strip()
            name = clean.split(" · ", 1)[0].strip() if " · " in clean else (clean or raw_name)
            seller = ""
            sl = off.get("seller")
            if isinstance(sl, dict):
                seller = str(sl.get("name") or "").strip()
            items.append({
                "name": name or seller or raw_name,
                "kind": _classify(raw_name),
                "base_url": "",
                "models": [],
                "needs_key": True,
                "quota": raw_name,
                "notes": seller,
                "signup": str(off.get("url") or "").strip(),
                "checked": "",
            })
        if items:
            break  # 只取第一个含 ItemList 的 JSON-LD 块
    return items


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


# ---------- 抓取 ----------

async def fetch_source(client: httpx.AsyncClient, url: str) -> dict:
    """抓取并解析一个源。返回 {ok, kind, items, error}。"""
    try:
        resp = await client.get(url, headers=_UA, timeout=httpx.Timeout(connect=12, read=30, write=12, pool=12))
        resp.raise_for_status()
    except Exception as e:
        return {"ok": False, "kind": "-", "items": [], "error": f"{type(e).__name__}: {e}"[:200]}
    text = resp.text.lstrip()
    # 1. 纯 JSON 目录
    if text[:1] in "{[":
        try:
            items = parse_catalog_json(json.loads(text))
            return {"ok": True, "kind": "json", "items": items, "error": ""}
        except json.JSONDecodeError as e:
            return {"ok": False, "kind": "json", "items": [], "error": f"JSON 解析失败: {e}"[:200]}
    # 2. 内嵌 JSON-LD（aihot.news 改版后走此路径）
    items = parse_ld_json(resp.text)
    if items:
        return {"ok": True, "kind": "jsonld", "items": items, "error": ""}
    # 3. jidan.si 表格（含 base_url）
    items = parse_jidan_html(resp.text)
    if items:
        return {"ok": True, "kind": "html", "items": items, "error": ""}
    # 4. aihot 旧卡片结构（兜底，站点再改版时可能失效）
    items = parse_aihot_html(resp.text)
    if items:
        return {"ok": True, "kind": "html", "items": items, "error": ""}
    # 5. 通用兜底：提取页内 https 外链
    items = parse_html_generic(resp.text)
    if items:
        return {"ok": True, "kind": "html", "items": items, "error": ""}
    return {"ok": False, "kind": "html", "items": [], "error": "页面结构未能解析出条目（网站可能改版）"}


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
    """给 items 打 existing 标记：与目录现有条目疑似重复时记录其名字。
    匹配策略：现有条目的品牌词作为子串出现在检索标题中即判疑似重复。"""
    ex_tokens = []
    for e in existing:
        toks = _name_tokens(e.get("name", ""))
        if toks:
            ex_tokens.append((e["name"], toks))
    for it in items:
        it["existing"] = ""
        title = (it.get("name") or "").lower()
        if not title:
            continue
        for ename, etoks in ex_tokens:
            if any(tok in title for tok in etoks):
                it["existing"] = ename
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
