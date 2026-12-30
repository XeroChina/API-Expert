# -*- coding: utf-8 -*-
"""上游调用：httpx 异步客户端，Chat 流式/非流式、embeddings、模型列表探测。"""
import json
import time

import httpx

from .router_engine import UpstreamError
from . import store as store_mod

_client: httpx.AsyncClient | None = None


async def get_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(limits=httpx.Limits(max_connections=64, max_keepalive_connections=16))
    return _client


async def close_client():
    global _client
    if _client and not _client.is_closed:
        await _client.aclose()
    _client = None


def _base_url(channel: dict) -> str:
    url = (channel.get("base_url") or "").rstrip().rstrip("/")
    if not url:
        raise UpstreamError(f"渠道「{channel.get('name')}」未配置 base_url")
    return url


def _headers(channel: dict) -> dict:
    h = {"Content-Type": "application/json"}
    # 兼容探测用临时渠道（明文）与已加密的持久渠道
    key = channel.get("api_key") or ""
    if key.startswith("dpapi:"):
        from . import crypto
        key = crypto.unprotect(key)
    if key:
        h["Authorization"] = f"Bearer {key}"
    return h


def _timeout(channel: dict) -> httpx.Timeout:
    st = store_mod.get_store().settings
    read = float(channel.get("timeout") or st.get("timeout_seconds", 120))
    return httpx.Timeout(connect=float(st.get("connect_timeout", 10)), read=read, write=60, pool=read)


def make_test_channel(base_url: str, models: list, api_key: str = "", name: str = "(免费测试)") -> dict:
    """构造一个用于测试的临时渠道字典（不写入配置，30 秒读超时）。"""
    return {
        "id": "probe", "name": name, "base_url": base_url,
        "api_key": api_key, "models": models, "timeout": 30,
    }


def _error_from_response(status: int, body: bytes, channel_name: str) -> UpstreamError:
    text = body[:800].decode("utf-8", "replace")
    msg = text
    try:
        data = json.loads(text)
        if isinstance(data, dict) and data.get("error"):
            err = data["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
    except Exception:
        pass
    hint = ""
    if status in (401, 403):
        hint = "（提示：API Key 无效或未授权 —— 请检查该渠道填写的 Key 是否复制完整、是否属于这家服务商、是否已过期或欠费）"
    elif status == 404:
        hint = "（提示：路径不存在 —— 通常是 base_url 少写或多写了 /v1，或模型名不存在）"
    elif status == 429:
        hint = "（提示：触发限流/额度用尽，稍后重试或检查免费额度余量）"
    return UpstreamError(f"[{channel_name}] HTTP {status}: {msg}{hint}", status_code=status)


# ---------------------------------------------------------------- chat


async def chat_once(channel: dict, payload: dict):
    """非流式请求。成功返回 (响应dict, 耗时ms, 响应头dict)；失败抛 UpstreamError。"""
    client = await get_client()
    url = _base_url(channel) + "/chat/completions"
    t0 = time.time()
    try:
        resp = await client.post(url, json=payload, headers=_headers(channel), timeout=_timeout(channel))
    except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError) as e:
        raise UpstreamError(f"[{channel['name']}] 连接失败: {type(e).__name__}") from e
    if resp.status_code >= 400:
        raise _error_from_response(resp.status_code, resp.content, channel["name"])
    try:
        data = resp.json()
    except Exception as e:
        raise UpstreamError(f"[{channel['name']}] 响应不是合法 JSON") from e
    return data, int((time.time() - t0) * 1000), dict(resp.headers)


async def chat_stream(channel: dict, payload: dict):
    """流式请求。返回 (chunk异步迭代器, 原始响应)。
    仅在成功建立响应后返回；建立失败抛 UpstreamError 以便降级下一候选。"""
    client = await get_client()
    url = _base_url(channel) + "/chat/completions"
    req = client.build_request("POST", url, json=payload, headers=_headers(channel), timeout=_timeout(channel))
    try:
        resp = await client.send(req, stream=True)
    except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError) as e:
        raise UpstreamError(f"[{channel['name']}] 连接失败: {type(e).__name__}") from e
    if resp.status_code >= 400:
        body = await resp.aread()
        await resp.aclose()
        raise _error_from_response(resp.status_code, body, channel["name"])
    return resp


class StreamTee:
    """包装 SSE 字节流：解析 usage 供日志统计，异常时通知调用方。
    上游未返回 usage 时按增量字符数粗略估算 token。"""

    def __init__(self, resp: httpx.Response):
        self.resp = resp
        self.usage = None
        self.bytes_sent = 0
        self._delta_chars_ascii = 0
        self._delta_chars_cjk = 0

    def _estimated_usage(self):
        # 粗略估算：CJK ≈ 1 token/字，ASCII ≈ 1 token/4 字符
        est = self._delta_chars_cjk + max(1, self._delta_chars_ascii // 4)
        return {"prompt_tokens": 0, "completion_tokens": est, "total_tokens": est}

    async def iter_sse(self):
        buf = b""
        try:
            async for chunk in self.resp.aiter_bytes():
                self.bytes_sent += len(chunk)
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    text = line.decode("utf-8", "replace").rstrip("\r")
                    if text.startswith("data:"):
                        body = text[5:].strip()
                        if body and body != "[DONE]":
                            try:
                                obj = json.loads(body)
                                if isinstance(obj, dict):
                                    if obj.get("usage"):
                                        self.usage = obj["usage"]
                                    delta = (obj.get("choices") or [{}])[0].get("delta", {})
                                    content = delta.get("content") or ""
                                    if content:
                                        for chd in content:
                                            self._delta_chars_cjk += 1 if ord(chd) > 0x2E7F else 0
                                            self._delta_chars_ascii += 0 if ord(chd) > 0x2E7F else 1
                            except Exception:
                                pass
                    yield line + b"\n"
            if buf:
                yield buf
        finally:
            await self.resp.aclose()


# ---------------------------------------------------------------- 其他


async def embeddings_once(channel: dict, payload: dict):
    """成功返回 (响应dict, 响应头dict)；失败抛 UpstreamError。"""
    client = await get_client()
    url = _base_url(channel) + "/embeddings"
    try:
        resp = await client.post(url, json=payload, headers=_headers(channel), timeout=_timeout(channel))
    except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError) as e:
        raise UpstreamError(f"[{channel['name']}] 连接失败: {type(e).__name__}") from e
    if resp.status_code >= 400:
        raise _error_from_response(resp.status_code, resp.content, channel["name"])
    return resp.json(), dict(resp.headers)


async def probe_reachable(channel: dict, timeout_seconds: float = 15.0):
    """探测上游地址可达性：收到任何 HTTP 状态码即算可达（含 401/403）。"""
    client = await get_client()
    url = _base_url(channel) + "/models"
    t0 = time.time()
    try:
        resp = await client.get(
            url, headers=_headers(channel),
            timeout=httpx.Timeout(connect=8.0, read=timeout_seconds, write=8.0, pool=8.0),
        )
        return True, int((time.time() - t0) * 1000), resp.status_code, ""
    except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError) as e:
        return False, int((time.time() - t0) * 1000), None, f"{type(e).__name__}"


async def fetch_models(channel: dict) -> list[str]:
    """探测上游 /models，返回模型 ID 列表（兼容旧调用）。"""
    return [m["id"] for m in await fetch_models_raw(channel)]


async def fetch_models_raw(channel: dict) -> list[dict]:
    """探测上游 /models，返回 [{"id", "free"(True/False/None), "raw"}]。
    free=None 表示该接口不提供价格信息，无法判断免费与否。"""
    client = await get_client()
    url = _base_url(channel) + "/models"
    try:
        resp = await client.get(url, headers=_headers(channel), timeout=_timeout(channel))
    except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError) as e:
        raise UpstreamError(f"[{channel['name']}] 连接失败: {type(e).__name__}") from e
    if resp.status_code >= 400:
        raise _error_from_response(resp.status_code, resp.content, channel["name"])
    try:
        data = resp.json()
        entries = data.get("data") if isinstance(data, dict) else data
        out = []
        for m in entries or []:
            mid = (m.get("id") or m.get("name") or "").strip() if isinstance(m, dict) else str(m)
            if not mid:
                continue
            out.append({"id": mid, "free": _is_free_entry(m), "raw": m if isinstance(m, dict) else {}})
        return out
    except UpstreamError:
        raise
    except Exception as e:
        raise UpstreamError(f"[{channel['name']}] 模型列表解析失败") from e


def _is_free_entry(m: dict) -> bool | None:
    """尽力判定单个模型是否免费；无法判断返回 None。
    兼容 OpenRouter pricing 字段、零价格字段、free 关键词等常见形态。"""
    mid = str(m.get("id") or "").lower()
    p = m.get("pricing") or m.get("price") or {}
    if isinstance(p, dict):
        keys = ("prompt", "completion", "input", "output", "request", "chat")
        vals = [float(v) for k, v in p.items() if k in keys and str(v).replace(".", "").isdigit() and str(v) != ""]
        if vals:
            return all(v == 0 for v in vals)
    if "free" in mid:
        return True
    return None


async def verify_models(channel: dict, models: list[str], concurrency: int = 5, timeout_read: float = 25.0):
    """批量 1-token 实测：逐个模型发最小对话，返回 [{"model","ok","latency_ms","error"}]。"""
    import asyncio

    client = await get_client()
    sem = asyncio.Semaphore(max(1, min(concurrency, 8)))
    results = []

    async def probe(model: str):
        body = {"model": model, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1}
        t0 = time.time()
        try:
            async with sem:
                resp = await client.post(_base_url(channel) + "/chat/completions",
                                         json=body, headers=_headers(channel),
                                         timeout=httpx.Timeout(connect=8, read=timeout_read, write=15, pool=15))
            lat = int((time.time() - t0) * 1000)
            if resp.status_code == 200:
                results.append({"model": model, "ok": True, "latency_ms": lat, "error": ""})
            else:
                err = _error_from_response(resp.status_code, resp.content, "")
                results.append({"model": model, "ok": False, "latency_ms": lat,
                                "error": f"HTTP {resp.status_code}: {str(err).split(': ', 1)[-1]}"[:160]})
        except Exception as e:
            results.append({"model": model, "ok": False,
                            "latency_ms": int((time.time() - t0) * 1000),
                            "error": f"{type(e).__name__}"[:80]})

    await asyncio.gather(*(probe(m) for m in models))
    results.sort(key=lambda r: (not r["ok"], r["latency_ms"]))
    return results
