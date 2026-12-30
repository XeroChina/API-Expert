# -*- coding: utf-8 -*-
"""渠道余额/额度查询：适配 OpenRouter、DeepSeek、硅基流动三家官方接口。

匹配不到已知服务商时返回 unsupported（前端友好降级）。
真实返回字段以官方文档为准；解析失败时输出原始摘要。
"""
import json

import httpx

_HEADERS_UA = {"User-Agent": "ZhuanJia/1.1"}


def detect_provider(base_url: str, preset: str = "") -> str | None:
    b = (base_url or "").lower()
    if "openrouter.ai" in b:
        return "openrouter"
    if "api.deepseek.com" in b or preset == "deepseek":
        return "deepseek"
    if "siliconflow" in b or preset == "siliconflow":
        return "siliconflow"
    return None


async def query_balance(base_url: str, preset: str, api_key: str, timeout: float = 20.0) -> dict:
    provider = detect_provider(base_url, preset)
    if not provider:
        return {"ok": False, "unsupported": True, "text": "该服务商暂不支持余额查询（已适配：OpenRouter / DeepSeek / 硅基流动）"}
    if not api_key:
        return {"ok": False, "text": "渠道未配置 Key，无法查询余额"}

    headers = {"Authorization": f"Bearer {api_key}", **_HEADERS_UA}
    if provider == "openrouter":
        url = "https://openrouter.ai/api/v1/key"
        parser = _parse_openrouter
    elif provider == "deepseek":
        url = base_url.rstrip("/").removesuffix("/v1") + "/user/balance"
        parser = _parse_deepseek
    else:  # siliconflow
        url = base_url.rstrip("/") + "/user/info"
        parser = _parse_siliconflow

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(url, headers=headers)
    except Exception as e:
        return {"ok": False, "text": f"查询失败: {type(e).__name__}"}
    if resp.status_code >= 400:
        return {"ok": False, "text": f"HTTP {resp.status_code}: {resp.text[:120]}"}
    try:
        return parser(resp.json())
    except Exception:
        return {"ok": True, "text": resp.text[:150]}


def _parse_openrouter(data: dict) -> dict:
    d = data.get("data") or {}
    usage = d.get("usage")
    remain = d.get("limit_remaining")
    tier = "免费层" if d.get("is_free_tier") else "付费"
    if remain is None:
        text = f"{tier} · 已用 ${usage}"
    else:
        text = f"{tier} · 已用 ${usage} · 剩余 ${remain}"
    out = {"ok": True, "text": text, "free_tier": bool(d.get("is_free_tier"))}
    if remain is not None:
        out["remaining"] = _to_float(remain)
        out["unit"] = "usd"
    return out


def _parse_deepseek(data: dict) -> dict:
    infos = data.get("balance_infos") or []
    if infos:
        b = infos[0]
        out = {"ok": True, "text": f"余额 {b.get('total_balance')} {b.get('currency', '')}".strip()}
        val = _to_float(b.get("total_balance"))
        unit = str(b.get("currency") or "").lower()
        if val is not None and unit in ("cny", "usd"):
            out["remaining"] = val
            out["unit"] = unit
        return out
    return {"ok": True, "text": json.dumps(data, ensure_ascii=False)[:150]}


def _parse_siliconflow(data: dict) -> dict:
    d = data.get("data") or {}
    parts = []
    if d.get("balance") is not None:
        parts.append(f"余额 ¥{d['balance']}")
    if d.get("totalBalance") is not None:
        parts.append(f"总额 ¥{d['totalBalance']}")
    if parts:
        out = {"ok": True, "text": " · ".join(parts)}
        val = _to_float(d.get("balance"))
        if val is not None:
            out["remaining"] = val
            out["unit"] = "cny"
        return out
    return {"ok": True, "text": json.dumps(data, ensure_ascii=False)[:150]}


def _to_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
