# -*- coding: utf-8 -*-
"""免费资源在线检索：手动触发抓取源页面，解析服务条目，去重比对供预览导入。

支持两类源：
1. HTML 页面（内置解析器适配 aihot.news/free-tokens 的卡片结构）
2. JSON 目录（返回 {"services": [...]} 或直接数组，字段与目录条目一致）
"""
import json
import re

import httpx

DEFAULT_SOURCES = ["https://aihot.news/free-tokens"]

_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ZhuanJia/1.1"}

# ---------- aihot.news 卡片结构解析 ----------

_TITLE_RE = re.compile(r'class="text-ui-body font-semibold text-ink">\s*([^<]+?)\s*<')
_DESC_RE = re.compile(r'title="([^"]{15,})"[^>]*class="block truncate')
_AMOUNT_RE = re.compile(r'class="mono[^"]*text-accent">\s*([^<]+?)\s*<')
_TAG_RE = re.compile(r'class="whitespace-nowrap[^"]*">\s*([^<]+?)\s*<')
_LINK_RE = re.compile(r'<a href="(https?://[^"]+)"[^>]*>\s*去领|查看')
_ANYLINK_RE = re.compile(r'<a href="(https?://[^"]+)"')
_DATE_RE = re.compile(r'(\d{1,2}月\d{1,2}日)核实')

_POINTS_HINTS = ("积分", "签到", "Credits", "登录领", "试用", "体验版", "免费版每日")


def _classify(title: str) -> str:
    t = title or ""
    if any(k in t for k in ("限免", "限时免费", "免费密钥", "免费调用", "免费转写")):
        return "limited"
    if any(k in t for k in _POINTS_HINTS):
        return "points"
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
    if text[:1] in "{[":
        try:
            items = parse_catalog_json(json.loads(text))
            return {"ok": True, "kind": "json", "items": items, "error": ""}
        except json.JSONDecodeError as e:
            return {"ok": False, "kind": "json", "items": [], "error": f"JSON 解析失败: {e}"[:200]}
    items = parse_aihot_html(resp.text)
    if not items:
        return {"ok": False, "kind": "html", "items": [], "error": "页面结构未能解析出条目（网站可能改版）"}
    return {"ok": True, "kind": "html", "items": items, "error": ""}


# ---------- 去重比对 ----------

def _name_tokens(name: str) -> list[str]:
    """从条目名提取品牌词：ASCII 词（≥3字母，小写）+ 首个中文连串（品牌前缀，2-8字）。"""
    tokens = set()
    for tok in re.findall(r"[A-Za-z]{3,}", name):
        tokens.add(tok.lower())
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
