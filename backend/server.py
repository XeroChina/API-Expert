# -*- coding: utf-8 -*-
"""FastAPI 服务：/v1/* 聚合代理 + /admin/api/* 管理接口 + 本地面板。"""
import asyncio
import hashlib
import json
import os
import secrets
import sys
import threading
import time
import urllib.parse
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import APP_NAME, __version__
from . import keys as keys_mod
from . import store as store_mod
from . import upstream
from . import freecatalog
from . import freesearch
from . import balance as balance_mod
from . import quota as quota_mod
from .presets import PRESETS
from .router_engine import UpstreamError, breaker, candidates_for, candidates_for_detail, candidates_overview, latency

app = FastAPI(title=APP_NAME, version=__version__, docs_url=None, redoc_url=None)

# CORS（F2 收窄）：面板与网关同源部署（dashboard 由本服务直接提供），跨域只放行本机回环来源，
# 避免任意外部网页在用户浏览器里直接调用本地管理接口。非浏览器客户端（SDK/curl）不受 CORS 影响。
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$",
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Route-Channel", "X-Route-Latency"],
)

# ------------------------------------------------------- 管理端鉴权

_admin_token: str | None = None
_admin_token_issued: float = 0.0
_ADMIN_TOKEN_TTL = 12 * 3600  # 管理令牌 12 小时过期
_LOGIN_MAX_FAILS = 5          # 连续失败次数上限
_LOGIN_LOCK_SECONDS = 60      # 锁定时长
_login_fails: dict[str, list] = {}  # ip -> [连续失败次数, 锁定截止时间]
_runtime_port: int | None = None  # 实际监听端口（可被 --port 覆盖）


def set_runtime_port(port: int):
    global _runtime_port
    _runtime_port = port


def _issue_admin_token() -> str:
    global _admin_token, _admin_token_issued
    st = store_mod.get_store()
    pwd = st.settings.get("admin_password") or ""
    _admin_token = hashlib.sha256(f"{pwd}:{secrets.token_hex(8)}".encode()).hexdigest()
    _admin_token_issued = time.time()
    return _admin_token


def admin_token() -> str:
    global _admin_token, _admin_token_issued
    if _admin_token is None or time.time() - _admin_token_issued > _ADMIN_TOKEN_TTL:
        _issue_admin_token()
    return _admin_token


def _check_admin(request: Request) -> bool:
    st = store_mod.get_store()
    if not st.settings.get("admin_password"):
        return True  # 未设置密码时面板开放（默认仅监听 127.0.0.1）
    supplied = request.headers.get("X-Admin-Token") or ""
    if time.time() - _admin_token_issued > _ADMIN_TOKEN_TTL:
        return False
    return hmac.compare_digest(supplied, admin_token())


def _admin_guard(request: Request):
    if not _check_admin(request):
        return JSONResponse({"detail": "管理口令无效"}, status_code=401)
    return None


@app.on_event("startup")
async def _startup():
    store_mod.get_store()
    admin_token()


@app.on_event("shutdown")
async def _shutdown():
    await upstream.close_client()


# ------------------------------------------------------- /v1 聚合端点


def _err_response(message: str, status: int = 502):
    return JSONResponse({"error": {"message": message, "type": "gateway_error", "code": status}}, status_code=status)


def _channel_header(channel_name: str) -> str:
    """HTTP 头仅允许 latin-1，中文渠道名需 URL 编码。"""
    return urllib.parse.quote(str(channel_name))


async def _verify_client_key(request: Request):
    if not keys_mod.check_api_key(request.headers.get("authorization"), request.headers.get("x-api-key")):
        return _err_response("API Key 无效或缺失。可在管理面板「API Keys」中生成。", 401)
    return None


@app.get("/health")
async def health():
    st = store_mod.get_store()
    return {"status": "ok", "app": APP_NAME, "version": __version__,
            "port": _runtime_port or st.settings["port"]}


@app.get("/v1/models")
async def list_models(request: Request):
    deny = await _verify_client_key(request)
    if deny:
        return deny
    st = store_mod.get_store()
    seen, out = set(), []
    for ch in st.config["channels"]:
        if not ch.get("enabled", True):
            continue
        for m in ch.get("models", []):
            if m not in seen:
                seen.add(m)
                out.append({"id": m, "object": "model", "owned_by": ch.get("name", "channel")})
    for a in st.config["aliases"]:
        if a.get("enabled", True) and a.get("alias") and a["alias"] not in seen:
            seen.add(a["alias"])
            out.append({"id": a["alias"], "object": "model", "owned_by": "smartroute-alias"})
    out.append({"id": "auto", "object": "model", "owned_by": "smartroute"})
    return {"object": "list", "data": out}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    deny = await _verify_client_key(request)
    if deny:
        return deny
    st = store_mod.get_store()
    try:
        payload = await request.json()
    except Exception:
        return _err_response("请求体不是合法 JSON", 400)
    model = payload.get("model") or ""
    if not model:
        return _err_response("缺少 model 字段", 400)
    if model == "auto" and not candidates_for("auto"):
        return _err_response("没有可用的启用渠道，请先在管理面板添加渠道", 400)
    stream = bool(payload.get("stream"))
    client_ip = request.client.host if request.client else ""
    t0 = time.time()

    if stream:
        return await _chat_stream(request, payload, model, client_ip, t0)
    return await _chat_once(payload, model, client_ip, t0)


async def _pick_candidate_payload(payload: dict, channel, target_model) -> dict:
    body = dict(payload)
    body["model"] = target_model
    return body


def _extract_usage(data: dict) -> dict:
    u = data.get("usage") or {}
    return {
        "prompt_tokens": u.get("prompt_tokens", 0) or 0,
        "completion_tokens": u.get("completion_tokens", 0) or 0,
        "total_tokens": u.get("total_tokens", 0) or (u.get("prompt_tokens", 0) or 0) + (u.get("completion_tokens", 0) or 0),
    }


def _summarize_request(payload: dict) -> str:
    """日志详情用：消息数 + 最后一条用户消息摘要（截断）。"""
    msgs = payload.get("messages") or []
    last_user = ""
    for m in reversed(msgs):
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content") or ""
            if isinstance(c, list):  # 多模态内容数组
                c = " ".join(str(p.get("text", "")) for p in c if isinstance(p, dict))
            last_user = str(c)
            break
    return f"{len(msgs)} 条消息 · 最后: {last_user[:150]}"


def _emb_summary(payload: dict) -> str:
    """embeddings 日志详情用：输入条数摘要。"""
    inp = payload.get("input")
    n = len(inp) if isinstance(inp, list) else 1
    return f"embeddings 输入 {n} 条"


# ---- Key 池轮换 ----
_key_cursor: dict[str, int] = {}  # channel_id -> 上次成功 Key 的下标
_key_cursor_lock = threading.Lock()  # F3：并发下保护游标读改


def _channel_key_sequence(st, channel: dict) -> list[str]:
    """该渠道本轮尝试的 Key 序列（从上次成功处轮换起）。"""
    keys = st.channel_keys(channel)
    if len(keys) <= 1:
        return keys
    with _key_cursor_lock:
        i = _key_cursor.get(channel["id"], 0) % len(keys)
    return keys[i:] + keys[:i]


def _mark_key_success(st, channel: dict, key: str):
    keys = st.channel_keys(channel)
    if key in keys:
        with _key_cursor_lock:
            _key_cursor[channel["id"]] = keys.index(key)


def _with_key(channel: dict, key: str | None) -> dict:
    ch = dict(channel)
    if key:
        ch["api_key"] = key
    return ch


def _quota_settle(st, channel: dict, headers: dict | None, usage: dict | None):
    """响应后结算额度账本（D2a）：优先采用响应头给出的 post-request 余额（L1），
    没有可用响应头余额时再按 usage 实扣（L0）。有变更才落盘；账本异常绝不影响主请求。"""
    try:
        upd = quota_mod.apply_headers(channel, headers) if headers else None
        changed = upd is not None
        if not (upd and upd.get("remaining") is not None):
            total = int((usage or {}).get("total_tokens") or 0)
            changed = quota_mod.record_usage(channel, total_tokens=total) or changed
        if changed:
            st.save()
    except Exception as e:  # 账本只是辅助，失败不阻断请求
        print(f"[quota] 结算失败: {type(e).__name__}: {e}", file=sys.stderr)


def _quota_mark_exhausted(st, channel: dict):
    """免费类渠道额度用尽（D2b）：标记 free_exhausted 并落盘，后续路由直接跳过该渠道。"""
    quota_mod.mark_exhausted(channel)
    try:
        st.save()
    except Exception as e:
        print(f"[quota] 保存耗尽标记失败: {type(e).__name__}: {e}", file=sys.stderr)


def _exhausted_error_message(model: str, skipped: list[dict]) -> str:
    """全部候选都因免费额度耗尽被跳过时的明确报错（绝不静默改用付费）。"""
    detail = "；".join(f"{s['channel']}：{s['reason']}" for s in skipped)
    return f"模型「{model}」的免费渠道额度均已用尽，已停止路由（不会自动改用付费）：{detail}"


async def _chat_once(payload, model, client_ip, t0):
    errors = []
    candidates, skipped = candidates_for_detail(model)
    if not candidates:
        if skipped:
            return _err_response(_exhausted_error_message(model, skipped), 429)
        return _err_response(f"模型「{model}」没有可路由的渠道，请在面板添加渠道或配置路由规则", 404)
    route_steps = [f"跳过 {s['channel']}：{s['reason']}" for s in skipped]
    st = store_mod.get_store()
    if st.settings.get("default_strategy") == "race":
        return await _race_chat_once(st, payload, model, client_ip, t0, candidates, skipped)
    for idx, (channel, target_model) in enumerate(candidates, 1):
        body = await _pick_candidate_payload(payload, channel, target_model)
        key_seq = _channel_key_sequence(st, channel)
        data = None
        latency_ms = 0
        used_key = None
        resp_headers = {}
        for k_i, key in enumerate(key_seq or [None]):
            try:
                data, latency_ms, resp_headers = await upstream.chat_once(_with_key(channel, key), body)
                used_key = key
                break
            except UpstreamError as e:
                # 认证/限流类错误且还有下一把 Key → 同渠道换 Key 重试（多 Key 可叠加免费额度）
                if e.status_code in (401, 403, 429) and k_i < len(key_seq) - 1:
                    route_steps.append(f"候选{idx} {channel['name']} Key#{k_i + 1} 失败({e.status_code})，换下一把")
                    continue
                # 免费类渠道额度用尽（D2b）→ 标记耗尽并降级到下一免费候选，绝不改用付费
                if quota_mod.is_free(quota_mod.read(channel)) and quota_mod.detect_exhausted_error(e.status_code, str(e)):
                    _quota_mark_exhausted(st, channel)
                    errors.append(str(e))
                    route_steps.append(f"候选{idx} {channel['name']} 免费额度用尽，已标记并跳过")
                    data = None
                    break
                breaker.record_failure(channel["id"], str(e))
                errors.append(str(e))
                route_steps.append(f"候选{idx} {channel['name']} 失败({e.status_code or '异常'})")
                data = None
                break
        if data is None:
            continue
        breaker.record_success(channel["id"])
        latency.record(channel["id"], latency_ms)
        _mark_key_success(st, channel, used_key or "")
        route_steps.append(f"候选{idx} {channel['name']} 成功")
        usage = _extract_usage(data)
        _quota_settle(st, channel, resp_headers, usage)
        st.log_request(
            channel_id=channel["id"], channel_name=channel["name"], model=model,
            alias=model, status="success", status_code=200, latency_ms=latency_ms,
            client_ip=client_ip, req_summary=_summarize_request(payload),
            route_note="；".join(route_steps) + ("" if idx == 1 else "（降级）"),
            **usage,
        )
        headers = {"X-Route-Channel": _channel_header(channel["name"]), "X-Route-Latency": str(latency_ms)}
        return JSONResponse(data, headers=headers)
    latency_ms = int((time.time() - t0) * 1000)
    st.log_request(channel_id=None, channel_name="(全部候选失败)", model=model, status="error",
                   latency_ms=latency_ms, error="; ".join(errors)[:1000], client_ip=client_ip,
                   req_summary=_summarize_request(payload),
                   route_note="；".join(route_steps) or "无候选")
    return _err_response("所有候选渠道均失败：" + ("; ".join(errors) or "未知错误"))


RACE_MAX = 3  # 竞速时同时发起的候选数（取排序后的前 N 个）


class _RaceUnavailable(Exception):
    """竞速任务内部标记：该候选已失败（原因已写入 errors/route_steps）。"""


async def _race_chat_once(st, payload, model, client_ip, t0, candidates, skipped):
    """D3 并发竞速（非流式）：前 N 个候选同时发出，最先成功返回者胜出，其余取消。
    落败但已成功返回的候选，上游实际已消耗额度 → 补记额度账本。"""
    route_steps = [f"跳过 {s['channel']}：{s['reason']}" for s in skipped]
    errors = []

    async def attempt(idx, channel, target_model):
        body = await _pick_candidate_payload(payload, channel, target_model)
        key_seq = _channel_key_sequence(st, channel)
        last = None
        for k_i, key in enumerate(key_seq or [None]):
            try:
                data, latency_ms, resp_headers = await upstream.chat_once(_with_key(channel, key), body)
                return {"idx": idx, "channel": channel, "data": data, "latency_ms": latency_ms,
                        "headers": resp_headers, "key": key}
            except UpstreamError as e:
                last = e
                if e.status_code in (401, 403, 429) and k_i < len(key_seq) - 1:
                    continue
                if quota_mod.is_free(quota_mod.read(channel)) and quota_mod.detect_exhausted_error(e.status_code, str(e)):
                    _quota_mark_exhausted(st, channel)
                    errors.append(str(e))
                    route_steps.append(f"候选{idx} {channel['name']} 免费额度用尽，已标记并跳过")
                    raise _RaceUnavailable() from e
                breaker.record_failure(channel["id"], str(e))
                errors.append(str(e))
                route_steps.append(f"候选{idx} {channel['name']} 失败({e.status_code or '异常'})")
                raise _RaceUnavailable() from e
        breaker.record_failure(channel["id"], str(last or "未知错误"))
        errors.append(str(last or "未知错误"))
        route_steps.append(f"候选{idx} {channel['name']} 失败")
        raise _RaceUnavailable()

    tasks, meta = [], {}
    for i, (c, m) in enumerate(candidates[:RACE_MAX], 1):
        t = asyncio.create_task(attempt(i, c, m))
        tasks.append(t)
        meta[t] = (i, c)
    winner = None
    pending = set(tasks)
    try:
        while pending and winner is None:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                idx, ch = meta[t]
                try:
                    winner = t.result()
                except _RaceUnavailable:
                    continue
                except Exception as e:  # 兜底：未预期异常也视为该候选失败
                    errors.append(str(e))
                    breaker.record_failure(ch["id"], str(e))
                    route_steps.append(f"候选{idx} {ch['name']} 失败({type(e).__name__})")
                    continue
                route_steps.append(f"候选{idx} {ch['name']} 竞速胜出")
                break
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for r in results:
            if isinstance(r, dict) and r is not winner:
                try:  # 落败但已成功的候选：消耗的额度照实记账
                    _quota_settle(st, r["channel"], r.get("headers"), _extract_usage(r["data"]))
                except Exception:
                    pass
    if winner is None:
        latency_ms = int((time.time() - t0) * 1000)
        st.log_request(channel_id=None, channel_name="(全部候选失败)", model=model, status="error",
                       latency_ms=latency_ms, error="; ".join(errors)[:1000], client_ip=client_ip,
                       req_summary=_summarize_request(payload),
                       route_note="；".join(route_steps) or "无候选")
        return _err_response("所有候选渠道均失败：" + ("; ".join(errors) or "未知错误"))

    channel, data, latency_ms = winner["channel"], winner["data"], winner["latency_ms"]
    breaker.record_success(channel["id"])
    latency.record(channel["id"], latency_ms)
    _mark_key_success(st, channel, winner["key"] or "")
    usage = _extract_usage(data)
    _quota_settle(st, channel, winner.get("headers"), usage)
    st.log_request(channel_id=channel["id"], channel_name=channel["name"], model=model,
                   alias=model, status="success", status_code=200, latency_ms=latency_ms,
                   client_ip=client_ip, req_summary=_summarize_request(payload),
                   route_note="；".join(route_steps),
                   **usage)
    headers = {"X-Route-Channel": _channel_header(channel["name"]), "X-Route-Latency": str(latency_ms)}
    return JSONResponse(data, headers=headers)


async def _open_stream_candidate(st, idx, channel, target_model, payload, t0, route_steps, errors):
    """打开某个候选的上游流（含同渠道 Key 轮换 / 免费耗尽判定）。
    成功返回 {"resp","key","headers"}；失败返回 None（原因写入 route_steps/errors）。"""
    body = await _pick_candidate_payload(payload, channel, target_model)
    key_seq = _channel_key_sequence(st, channel)
    for k_i, key in enumerate(key_seq or [None]):
        try:
            resp = await upstream.chat_stream(_with_key(channel, key), body)
            latency.record(channel["id"], int((time.time() - t0) * 1000))
            return {"resp": resp, "key": key, "headers": dict(resp.headers)}
        except UpstreamError as e:
            if e.status_code in (401, 403, 429) and k_i < len(key_seq) - 1:
                route_steps.append(f"候选{idx} {channel['name']} Key#{k_i + 1} 失败({e.status_code})，换下一把")
                continue
            # 免费类渠道额度用尽 → 标记耗尽并降级到下一免费候选，绝不改用付费
            if quota_mod.is_free(quota_mod.read(channel)) and quota_mod.detect_exhausted_error(e.status_code, str(e)):
                _quota_mark_exhausted(st, channel)
                errors.append(str(e))
                route_steps.append(f"候选{idx} {channel['name']} 免费额度用尽，已标记并跳过")
                return None
            breaker.record_failure(channel["id"], str(e))
            errors.append(str(e))
            route_steps.append(f"候选{idx} {channel['name']} 失败({e.status_code or '异常'})")
            return None
    return None


async def _relay_stream(st, model, client_ip, t0, req_summary, route_steps, idx,
                        channel, target_model, resp, used_key, stream_headers, state):
    """把胜出渠道的 SSE 流转发给客户端。
    state={"started": False, "pre_error": ""}：
    - 正常结束：记成功日志 + 结算额度；
    - 首个 chunk 前异常：写入 state["pre_error"] 后返回，由调用方降级下一候选；
    - 已开始传输后异常：记错误日志并给客户端错误收尾。"""
    tee = upstream.StreamTee(resp)
    try:
        # SSE 注释行携带实际渠道名，客户端解析器会忽略，便于核对路由
        yield f": channel={channel['name']} model={target_model}\n\n".encode("utf-8")
        async for chunk in tee.iter_sse():
            state["started"] = True
            yield chunk
    except Exception as e:  # 流中断
        err_txt = f"[{channel['name']}] 流中断: {type(e).__name__}"
        if state["started"]:
            _quota_settle(st, channel, stream_headers, tee.usage or tee._estimated_usage())
            st.log_request(channel_id=channel["id"], channel_name=channel["name"], model=model,
                           status="error", latency_ms=int((time.time() - t0) * 1000),
                           stream=True, error=err_txt, client_ip=client_ip,
                           req_summary=req_summary, route_note="；".join(route_steps))
            yield b'data: {"error": {"message": "\u4e0a\u6e38\u6d41\u5f0f\u54cd\u5e94\u4e2d\u65ad"}}\n\n'
            yield b"data: [DONE]\n\n"
        else:
            state["pre_error"] = err_txt
        return
    usage = tee.usage or tee._estimated_usage()
    pt = usage.get("prompt_tokens", 0) or 0
    ct = usage.get("completion_tokens", 0) or 0
    _mark_key_success(st, channel, used_key or "")
    _quota_settle(st, channel, stream_headers, {**usage, "total_tokens": usage.get("total_tokens", pt + ct)})
    st.log_request(channel_id=channel["id"], channel_name=channel["name"], model=model,
                   status="success", status_code=200, latency_ms=int((time.time() - t0) * 1000),
                   stream=True, prompt_tokens=pt, completion_tokens=ct,
                   total_tokens=usage.get("total_tokens", pt + ct), client_ip=client_ip,
                   req_summary=req_summary,
                   route_note="；".join(route_steps) + ("" if idx == 1 else "（降级）"))


async def _race_open_stream(st, candidates, payload, t0, route_steps, errors):
    """D3 并发竞速（流式）：前 N 个候选同时建立上游流，最先建立成功的胜出；
    其余取消，已拿到响应的一并关闭。全败返回 None。"""
    async def attempt(idx, channel, target_model):
        res = await _open_stream_candidate(st, idx, channel, target_model, payload, t0, route_steps, errors)
        if res is None:
            raise _RaceUnavailable()
        return {**res, "idx": idx, "channel": channel, "target_model": target_model}

    tasks, meta = [], {}
    for i, (c, m) in enumerate(candidates[:RACE_MAX], 1):
        t = asyncio.create_task(attempt(i, c, m))
        tasks.append(t)
        meta[t] = (i, c)
    winner = None
    pending = set(tasks)
    try:
        while pending and winner is None:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                idx, ch = meta[t]
                try:
                    winner = t.result()
                except _RaceUnavailable:
                    continue
                except Exception as e:
                    errors.append(str(e))
                    breaker.record_failure(ch["id"], str(e))
                    route_steps.append(f"候选{idx} {ch['name']} 失败({type(e).__name__})")
                    continue
                route_steps.append(f"候选{idx} {ch['name']} 竞速胜出")
                break
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for r in results:
            if isinstance(r, dict) and r is not winner:
                resp = r.get("resp")
                if resp is not None:
                    try:
                        await resp.aclose()
                    except Exception:
                        pass
    return winner


async def _chat_stream(request: Request, payload, model, client_ip, t0):
    cands, skipped = candidates_for_detail(model)
    if not cands:
        if skipped:
            return _err_response(_exhausted_error_message(model, skipped), 429)
        return _err_response(f"模型「{model}」没有可路由的渠道", 404)
    candidates = cands
    use_race = store_mod.get_store().settings.get("default_strategy") == "race"

    async def gen():
        errors = []
        route_steps = [f"跳过 {s['channel']}：{s['reason']}" for s in skipped]
        req_summary = _summarize_request(payload)
        st = store_mod.get_store()
        if use_race:
            # 并发竞速：先拿到胜出流，再转发
            w = await _race_open_stream(st, candidates, payload, t0, route_steps, errors)
            if w is not None:
                channel, target_model = w["channel"], w["target_model"]
                breaker.record_success(channel["id"])
                route_steps.append(f"候选{w['idx']} {channel['name']} 成功")
                state = {"started": False, "pre_error": ""}
                async for out in _relay_stream(st, model, client_ip, t0, req_summary, route_steps, w["idx"],
                                               channel, target_model, w["resp"], w["key"], w["headers"], state):
                    yield out
                return
        else:
            for idx, (channel, target_model) in enumerate(candidates, 1):
                res = await _open_stream_candidate(st, idx, channel, target_model, payload, t0, route_steps, errors)
                if res is None:
                    continue
                breaker.record_success(channel["id"])
                route_steps.append(f"候选{idx} {channel['name']} 成功")
                state = {"started": False, "pre_error": ""}
                async for out in _relay_stream(st, model, client_ip, t0, req_summary, route_steps, idx,
                                               channel, target_model, res["resp"], res["key"], res["headers"], state):
                    yield out
                if state["pre_error"]:
                    # 首个 chunk 前就断了 → 记失败并降级下一候选
                    breaker.record_failure(channel["id"], state["pre_error"])
                    errors.append(state["pre_error"])
                    route_steps.append(f"候选{idx} {channel['name']} 流未开始即中断")
                    continue
                return
        # 全部候选失败
        st.log_request(channel_name="(全部候选失败)", model=model, status="error",
                       latency_ms=int((time.time() - t0) * 1000), stream=True,
                       error="; ".join(errors)[:1000], client_ip=client_ip,
                       req_summary=req_summary, route_note="；".join(route_steps) or "无候选")
        msg = "所有候选渠道均失败：" + ("; ".join(errors) or "未知错误")
        yield ('data: {"error": {"message": ' + json.dumps(msg, ensure_ascii=False) + '}}\n\n').encode("utf-8")
        yield b"data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/v1/embeddings")
async def embeddings(request: Request):
    deny = await _verify_client_key(request)
    if deny:
        return deny
    try:
        payload = await request.json()
    except Exception:
        return _err_response("请求体不是合法 JSON", 400)
    model = payload.get("model") or ""
    candidates, skipped = candidates_for_detail(model)
    if not candidates:
        if skipped:
            return _err_response(_exhausted_error_message(model, skipped), 429)
        return _err_response(f"模型「{model}」没有可路由的渠道", 404)
    t0 = time.time()
    errors = []
    for channel, target_model in candidates:
        body = dict(payload)
        body["model"] = target_model
        try:
            data, resp_headers = await upstream.embeddings_once(channel, body)
        except UpstreamError as e:
            if quota_mod.is_free(quota_mod.read(channel)) and quota_mod.detect_exhausted_error(e.status_code, str(e)):
                _quota_mark_exhausted(store_mod.get_store(), channel)
                errors.append(str(e))
                continue
            breaker.record_failure(channel["id"], str(e))
            errors.append(str(e))
            continue
        breaker.record_success(channel["id"])
        latency_ms = int((time.time() - t0) * 1000)
        latency.record(channel["id"], latency_ms)
        usage = _extract_usage(data)
        _quota_settle(store_mod.get_store(), channel, resp_headers, usage)
        store_mod.get_store().log_request(channel_id=channel["id"], channel_name=channel["name"],
                                          model=model, status="success", status_code=200,
                                          latency_ms=latency_ms, client_ip=request.client.host if request.client else "",
                                          req_summary=_emb_summary(payload), **usage)
        return JSONResponse(data, headers={"X-Route-Channel": _channel_header(channel["name"]),
                                           "X-Route-Latency": str(latency_ms)})
    store_mod.get_store().log_request(channel_id=None, channel_name="(全部候选失败)", model=model, status="error",
                                      latency_ms=int((time.time() - t0) * 1000), error="; ".join(errors)[:1000],
                                      client_ip=request.client.host if request.client else "")
    return _err_response("所有候选渠道均失败：" + "; ".join(errors))


# ------------------------------------------------------- /admin 管理接口

@app.post("/admin/api/auth")
async def admin_login(request: Request):
    """面板登录：连续失败 5 次锁定 60 秒（按来源 IP）。"""
    ip = request.client.host if request.client else "unknown"
    rec = _login_fails.get(ip, [0, 0.0])
    now = time.time()
    if rec[1] > now:
        return JSONResponse({"detail": f"尝试过多，已锁定 {int(rec[1] - now) + 1} 秒"}, status_code=429)
    body = await request.json()
    st = store_mod.get_store()
    pwd = st.settings.get("admin_password") or ""
    if not pwd:
        rec[0] = 0
        return {"token": admin_token(), "required": False}
    supplied = str(body.get("password") or "")
    if supplied and hmac.compare_digest(supplied, pwd):
        rec[0] = 0
        _login_fails[ip] = rec
        return {"token": admin_token(), "required": True}
    rec[0] += 1
    if rec[0] >= _LOGIN_MAX_FAILS:
        rec[0] = 0
        rec[1] = now + _LOGIN_LOCK_SECONDS
    _login_fails[ip] = rec
    return JSONResponse({"detail": "密码错误"}, status_code=401)


@app.get("/admin/api/overview")
async def overview(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    s = st.stats_summary(24)
    s["port"] = st.settings["port"]
    s["timeseries"] = st.timeseries(24)
    chans = st.config["channels"]
    s["channel_count"] = len(chans)
    s["enabled_count"] = sum(1 for c in chans if c.get("enabled", True))
    s["alias_count"] = len(st.config["aliases"])
    s["breaker"] = {cid: {"open_until": v["open_until"], "last_error": v["last_error"]}
                    for cid, v in breaker.snapshot().items() if v["open_until"] > time.time()}
    s["name_by_channel"] = {c["id"]: c["name"] for c in chans}
    return s


@app.get("/admin/api/presets")
async def presets(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    return PRESETS


@app.get("/admin/api/channels")
async def channels_list(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    snap = breaker.snapshot()
    out = []
    for c in st.config["channels"]:
        item = {**c, "breaker": snap.get(c["id"], {}), "quota_state": quota_mod.state(c)}
        # 不向面板回传加密 Key 内容，只告知 Key 数量
        keys = st.channel_keys(c)
        item["api_key"] = ""
        item["api_keys"] = []
        item["key_count"] = len(keys)
        out.append(item)
    return out


def _safe_int(v, default: int) -> int:
    """F1：宽松整数转换（非法/布尔 → default），避免面板传脏值导致 500。"""
    try:
        if isinstance(v, bool):
            return default
        return int(float(v))
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_timeout(v):
    """渠道超时（秒）：空/非法/非正数 → None（用全局超时）；上限 3600。"""
    if v in (None, ""):
        return None
    try:
        if isinstance(v, bool):
            return None
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f <= 0:
        return None
    return min(f, 3600.0)


def _channel_sanitize(body: dict) -> dict:
    """归一化渠道数据。Key 池：api_keys 列表（明文入参，DPAPI 加密落盘）。"""
    from . import crypto
    raw_keys = [k.strip() for k in (body.get("api_keys") or []) if k and k.strip()]
    legacy = (body.get("api_key") or "").strip()
    if legacy and not crypto.is_encrypted(legacy):
        raw_keys = [legacy] + raw_keys
    seen, enc = set(), []
    for k in raw_keys:
        ek = crypto.protect(k)
        if ek not in seen:
            seen.add(ek)
            enc.append(ek)
    first = enc[0] if enc else (legacy if crypto.is_encrypted(legacy) else legacy)
    return {
        "id": body.get("id") or ("ch_" + secrets.token_hex(4)),
        "name": (body.get("name") or "").strip() or "未命名渠道",
        "preset": body.get("preset") or "custom",
        "base_url": (body.get("base_url") or "").strip(),
        "api_key": first,
        "api_keys": enc if enc else None,
        "models": [m.strip() for m in (body.get("models") or []) if m and m.strip()],
        "priority": _safe_int(body.get("priority", 100), 100),
        "weight": max(1, _safe_int(body.get("weight", 1), 1)),
        "enabled": bool(body.get("enabled", True)),
        "timeout": _safe_timeout(body.get("timeout")),
        "note": body.get("note") or "",
        "quota": quota_mod.normalize(body.get("quota")),
        "created_at": body.get("created_at") or int(time.time()),
    }


@app.post("/admin/api/channels")
async def channels_create(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    body = await request.json()
    ch = _channel_sanitize(body)
    if not ch["base_url"]:
        return JSONResponse({"detail": "base_url 不能为空"}, status_code=400)
    if not ch["models"]:
        return JSONResponse({"detail": "至少填写一个模型"}, status_code=400)
    st = store_mod.get_store()
    st.config["channels"].append(ch)
    st.save()
    return ch


@app.put("/admin/api/channels/{cid}")
async def channels_update(cid: str, request: Request):
    g = _admin_guard(request)
    if g:
        return g
    body = await request.json()
    st = store_mod.get_store()
    for i, c in enumerate(st.config["channels"]):
        if c["id"] == cid:
            body["id"] = cid
            merged = {**c, **body}
            # 额度账本：面板提交的 quota 只覆盖表单字段，账本自动维护的字段（last_updated/free_exhausted 等）
            # 保留原值；若用户手填了新的剩余额度（>0），解除「已耗尽」标记并按新数据重新计。
            if isinstance(body.get("quota"), dict):
                prev = c.get("quota") if isinstance(c.get("quota"), dict) else {}
                q = {**prev, **body["quota"]}
                rem = body["quota"].get("remaining")
                try:
                    rem_val = None if rem in (None, "") else float(rem)
                except (TypeError, ValueError):
                    rem_val = None
                if rem_val is not None and rem_val > 0:
                    q["free_exhausted"] = False
                    q["last_updated"] = time.time()
                    q["reset_at"] = 0
                merged["quota"] = q
            # 编辑时 Key 留空 = 保持原 Key（面板不回显加密 Key）
            if not (body.get("api_key") or "").strip() and not (body.get("api_keys") or []):
                merged["api_keys"] = c.get("api_keys") or ([c["api_key"]] if c.get("api_key") else [])
                merged["api_key"] = c.get("api_key") or ""
            st.config["channels"][i] = _channel_sanitize(merged)
            st.save()
            return st.config["channels"][i]
    return JSONResponse({"detail": "渠道不存在"}, status_code=404)


@app.delete("/admin/api/channels/{cid}")
async def channels_delete(cid: str, request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    before = len(st.config["channels"])
    st.config["channels"] = [c for c in st.config["channels"] if c["id"] != cid]
    st.config["aliases"] = [
        a for a in st.config["aliases"]
        if all(t.get("channel_id") != cid for t in a.get("targets", []))
    ]
    if len(st.config["channels"]) < before:
        st.save()
        return {"ok": True}
    return JSONResponse({"detail": "渠道不存在"}, status_code=404)


@app.post("/admin/api/channels/reorder")
async def channels_reorder(request: Request):
    """按给定顺序重写 priority（1..n 单调递增）。以 ordered_ids 作为乐观锁：
    与当前渠道集合不一致（期间有增删）则回 409，让前端刷新后重试。"""
    g = _admin_guard(request)
    if g:
        return g
    body = await request.json()
    ordered = [str(x) for x in (body.get("ordered_ids") or [])]
    st = store_mod.get_store()
    cur_ids = [c["id"] for c in st.config["channels"]]
    if not ordered or set(ordered) != set(cur_ids) or len(ordered) != len(cur_ids):
        return JSONResponse({"detail": "渠道列表已变更，请刷新后重试"}, status_code=409)
    for i, cid in enumerate(ordered):
        for c in st.config["channels"]:
            if c["id"] == cid:
                c["priority"] = i + 1
                break
    st.save()
    return {"ok": True, "count": len(ordered)}


@app.post("/admin/api/channels/{cid}/toggle")
async def channels_toggle(cid: str, request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    for c in st.config["channels"]:
        if c["id"] == cid:
            c["enabled"] = not c.get("enabled", True)
            st.save()
            return c
    return JSONResponse({"detail": "渠道不存在"}, status_code=404)


@app.post("/admin/api/channels/{cid}/test")
async def channels_test(cid: str, request: Request):
    """连通性测试：GET /models + 最小对话请求（max_tokens=1）。
    cid=__probe__ 时用请求体里的临时渠道配置测试（保存前探测）。"""
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    if cid == "__probe__":
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"detail": "请求体不是合法 JSON"}, status_code=400)
        ch = _channel_sanitize(body)
        ch["id"] = "probe"
    else:
        ch = next((c for c in st.config["channels"] if c["id"] == cid), None)
        if not ch:
            return JSONResponse({"detail": "渠道不存在"}, status_code=404)
    t0 = time.time()
    result = {"ok": False, "latency_ms": 0, "detail": ""}
    try:
        models = await upstream.fetch_models(ch)
        result["models_seen"] = len(models or [])
        ok_models = [m for m in ch.get("models", []) if m in (models or [])]
        result["declared_models_online"] = ok_models
    except UpstreamError as e:
        # /models 可能不被某些中转支持，不视为失败，继续用对话探测
        result["models_note"] = str(e)
    try:
        if ch.get("models"):
            data, lat, _ = await upstream.chat_once(ch, {
                "model": ch["models"][0],
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 1,
                "stream": False,
            })
            result["ok"] = True
            result["latency_ms"] = int((time.time() - t0) * 1000)
            result["reply_model"] = data.get("model")
        else:
            result["ok"] = bool(result.get("models_seen"))
            result["latency_ms"] = int((time.time() - t0) * 1000)
        result["detail"] = "连通成功" if result["ok"] else "无法完成对话请求"
    except UpstreamError as e:
        result["detail"] = str(e)
        if cid != "__probe__":
            breaker.record_failure(cid, str(e))
    if result["ok"] and cid != "__probe__":
        breaker.record_success(cid)
    return result


@app.post("/admin/api/channels/{cid}/fetch_models")
async def channels_fetch_models(cid: str, request: Request):
    """获取上游真实模型列表（含免费标记）。cid=__probe__ 时用请求体里的临时配置（保存前获取）。"""
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    if cid == "__probe__":
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"detail": "请求体不是合法 JSON"}, status_code=400)
        ch = _channel_sanitize(body)
        ch["id"] = "probe"
    else:
        ch = next((c for c in st.config["channels"] if c["id"] == cid), None)
        if not ch:
            return JSONResponse({"detail": "渠道不存在"}, status_code=404)
    try:
        entries = await upstream.fetch_models_raw(ch)
        free_cnt = sum(1 for e in entries if e["free"] is True)
        return {"models": [{"id": e["id"], "free": e["free"]} for e in entries],
                "total": len(entries), "free_count": free_cnt,
                "free_known": any(e["free"] is not None for e in entries)}
    except UpstreamError as e:
        return JSONResponse({"detail": str(e)}, status_code=502)


@app.post("/admin/api/channels/{cid}/balance")
async def channels_balance(cid: str, request: Request):
    """查询上游余额/额度（已适配 OpenRouter / DeepSeek / 硅基流动）。"""
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    ch = next((c for c in st.config["channels"] if c["id"] == cid), None)
    if not ch:
        return JSONResponse({"detail": "渠道不存在"}, status_code=404)
    keys = st.channel_keys(ch)
    result = await balance_mod.query_balance(ch.get("base_url", ""), ch.get("preset", ""), keys[0] if keys else "")
    # L2：余额查询成功且渠道额度单位是同一货币（usd/cny）→ 回写账本 remaining
    if result.get("ok") and result.get("remaining") is not None:
        q = quota_mod.normalize(ch.get("quota"))
        if q["quota_unit"] in ("usd", "cny") and result.get("unit") == q["quota_unit"]:
            q["remaining"] = max(0.0, float(result["remaining"]))
            q["last_updated"] = time.time()
            if quota_mod.is_free(q) and q["remaining"] <= 0:
                q["free_exhausted"] = True
            ch["quota"] = q
            st.save()
    return {"id": cid, "name": ch["name"], **result, "quota_state": quota_mod.state(ch)}


@app.post("/admin/api/channels/{cid}/verify_models")
async def channels_verify_models(cid: str, request: Request):
    """批量 1-token 实测模型是否真实可用。cid=__probe__ 时用请求体临时配置；
    否则用已保存渠道 + 请求体里指定的模型列表（上限 30 个）。"""
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"detail": "请求体不是合法 JSON"}, status_code=400)
    models = [str(m).strip() for m in (body.get("models") or []) if str(m).strip()][:30]
    if not models:
        return JSONResponse({"detail": "没有要验证的模型"}, status_code=400)
    if cid == "__probe__":
        ch = _channel_sanitize(body)
        ch["id"] = "probe"
        ch["timeout"] = 30
    else:
        ch = next((c for c in st.config["channels"] if c["id"] == cid), None)
        if not ch:
            return JSONResponse({"detail": "渠道不存在"}, status_code=404)
    results = await upstream.verify_models(ch, models)
    return {"results": results, "ok_count": sum(1 for r in results if r["ok"])}


@app.get("/admin/api/aliases")
async def aliases_list(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    return store_mod.get_store().config["aliases"]


@app.post("/admin/api/aliases")
async def aliases_create(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    body = await request.json()
    alias = (body.get("alias") or "").strip()
    targets = [t for t in body.get("targets", []) if t.get("channel_id") and t.get("model")]
    if not alias or not targets:
        return JSONResponse({"detail": "别名与至少一条路由目标必填"}, status_code=400)
    st = store_mod.get_store()
    if any(a["alias"] == alias for a in st.config["aliases"]):
        return JSONResponse({"detail": f"别名「{alias}」已存在"}, status_code=400)
    item = {"id": "al_" + secrets.token_hex(4), "alias": alias,
            "targets": targets, "enabled": bool(body.get("enabled", True)),
            "note": body.get("note") or ""}
    st.config["aliases"].append(item)
    st.save()
    return item


@app.put("/admin/api/aliases/{aid}")
async def aliases_update(aid: str, request: Request):
    g = _admin_guard(request)
    if g:
        return g
    body = await request.json()
    st = store_mod.get_store()
    for a in st.config["aliases"]:
        if a["id"] == aid:
            if body.get("alias"):
                a["alias"] = body["alias"].strip()
            if "targets" in body:
                a["targets"] = [t for t in body["targets"] if t.get("channel_id") and t.get("model")]
            if "enabled" in body:
                a["enabled"] = bool(body["enabled"])
            st.save()
            return a
    return JSONResponse({"detail": "规则不存在"}, status_code=404)


@app.delete("/admin/api/aliases/{aid}")
async def aliases_delete(aid: str, request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    st.config["aliases"] = [a for a in st.config["aliases"] if a["id"] != aid]
    st.save()
    return {"ok": True}


@app.get("/admin/api/candidates")
async def candidates_view(request: Request, model: str = ""):
    g = _admin_guard(request)
    if g:
        return g
    return {"model": model, "candidates": candidates_overview(model)}


# ---- API Keys ----
@app.get("/admin/api/keys")
async def keys_list(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    return store_mod.get_store().config["api_keys"]


@app.post("/admin/api/keys")
async def keys_create(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    body = await request.json()
    st = store_mod.get_store()
    item = {
        "id": "k_" + secrets.token_hex(4),
        "name": (body.get("name") or "").strip() or "未命名密钥",
        "key": keys_mod.generate_key(),
        "enabled": True,
        "created_at": int(time.time()),
    }
    st.config["api_keys"].append(item)
    st.save()
    return item


@app.delete("/admin/api/keys/{kid}")
async def keys_delete(kid: str, request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    if len([k for k in st.config["api_keys"] if k.get("enabled", True)]) <= 1:
        return JSONResponse({"detail": "至少保留一个启用的密钥"}, status_code=400)
    st.config["api_keys"] = [k for k in st.config["api_keys"] if k["id"] != kid]
    st.save()
    return {"ok": True}


@app.post("/admin/api/keys/{kid}/toggle")
async def keys_toggle(kid: str, request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    for k in st.config["api_keys"]:
        if k["id"] == kid:
            k["enabled"] = not k.get("enabled", True)
            st.save()
            return k
    return JSONResponse({"detail": "密钥不存在"}, status_code=404)


# ---- 免费资源目录 ----
@app.get("/admin/api/free/list")
async def free_list(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    return freecatalog.all_entries(store_mod.get_store())


async def _test_free_entry(entry: dict, api_key: str = "") -> dict:
    """测试单个免费条目：未填 Key 的大厂服务只探测可达性，其余真实对话测试。"""
    result = {"ts": time.time(), "ok": False, "mode": "chat", "latency_ms": 0, "detail": ""}
    if not (entry.get("base_url") or "").strip():
        result["mode"] = "none"
        result["detail"] = "接口地址未配置：点「编辑」补充 base_url，或从官方文档查询"
        return result
    ch = upstream.make_test_channel(entry["base_url"], entry["models"], (api_key or "").strip(), entry["name"])
    if entry.get("needs_key", True) and not (api_key or "").strip():
        result["mode"] = "probe"
        ok, lat, status, err = await upstream.probe_reachable(ch)
        result["latency_ms"] = lat
        if ok:
            result["ok"] = True
            result["detail"] = f"地址可达（HTTP {status}），注册 Key 后即可使用"
        else:
            result["detail"] = f"地址不可达（{err}）：国内网络可能需要代理"
        return result
    try:  # /models 不被支持不算失败
        await upstream.fetch_models(ch)
    except UpstreamError:
        pass
    try:
        data, lat, _ = await upstream.chat_once(ch, {
            "model": entry["models"][0],
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 1,
        })
        result["ok"] = True
        result["latency_ms"] = lat
        result["detail"] = f"对话测试成功，应答模型 {data.get('model') or entry['models'][0]}"
    except UpstreamError as e:
        result["detail"] = str(e)[:300]
    return result


@app.post("/admin/api/free/test")
async def free_test(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    body = await request.json()
    entry = freecatalog.find_entry(st, body.get("id") or "")
    if not entry:
        return JSONResponse({"detail": "条目不存在"}, status_code=404)
    result = await _test_free_entry(entry, body.get("api_key") or "")
    freecatalog.save_result(st, entry["id"], result)
    st.save()
    return {"id": entry["id"], **result}


@app.post("/admin/api/free/test_all")
async def free_test_all(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    out = []
    for entry in freecatalog.all_entries(st):
        result = await _test_free_entry(entry)
        freecatalog.save_result(st, entry["id"], result)
        out.append({"id": entry["id"], "name": entry["name"], **result})
    st.save()
    return {"results": out}


@app.post("/admin/api/free/add_channel")
async def free_add_channel(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    body = await request.json()
    entry = freecatalog.find_entry(st, body.get("id") or "")
    if not entry:
        return JSONResponse({"detail": "条目不存在"}, status_code=404)
    if not (entry.get("base_url") or "").strip():
        return JSONResponse({"detail": "该服务的网关地址需登录控制台获取，请先在官网文档查询后用自定义条目接入"}, status_code=400)
    ch = _channel_sanitize({
        "name": (body.get("channel_name") or "").strip() or entry["name"],
        "base_url": entry["base_url"],
        "api_key": (body.get("api_key") or "").strip(),
        "models": entry["models"],
        "priority": 100,
        "note": f"来自免费目录 {entry['id']}（额度以官网为准）",
    })
    st.config["channels"].append(ch)
    st.save()
    return ch


@app.post("/admin/api/free/custom")
async def free_custom_create(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    body = await request.json()
    try:
        entry = freecatalog.add_custom(st, body, strict=True)
    except ValueError as e:
        return JSONResponse({"detail": str(e)}, status_code=400)
    st.save()
    return entry


@app.put("/admin/api/free/custom/{eid}")
async def free_custom_update(eid: str, request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    body = await request.json()
    entry = freecatalog.update_custom(st, eid, body)
    if not entry:
        return JSONResponse({"detail": "条目不存在（内置条目不可编辑）"}, status_code=404)
    st.save()
    return entry


# ---- 免费资源：检索源并发控制 / 缓存 / 可更新条目 ----

_FREE_SEARCH_LOCK = asyncio.Lock()
_FREE_INFLIGHT = False           # 在途标志（事件循环内同步读写，保证同一时刻只有一个检索）
_FREE_AUTO_THROTTLE_SEC = 24 * 3600


def _effective_free_sources(st) -> list[dict]:
    """取当前生效的检索源：优先 v2 中启用的源；没有则兼容旧 free_sources；再没有用默认源。"""
    v2 = st.settings.get("free_sources_v2")
    sources = [dict(s) for s in (v2 or []) if isinstance(s, dict) and s.get("enabled", True) and s.get("url")]
    if sources:
        return sources
    legacy = [u.strip() for u in (st.settings.get("free_sources") or []) if isinstance(u, str) and u.strip()]
    if legacy:
        return [s for s in freesearch.legacy_to_v2(legacy) if s.get("enabled", True)]
    return freesearch.default_sources_v2()


def _cache_item(it: dict) -> dict:
    """缓存用精简条目（去掉内部 _source 等大字段，保留弹窗展示/导入/更新所需字段）。"""
    return {
        "name": it.get("name", ""),
        "kind": it.get("kind", "tier"),
        "base_url": it.get("base_url", ""),
        "models": list(it.get("models") or []),
        "needs_key": bool(it.get("needs_key", True)),
        "quota": it.get("quota", ""),
        "notes": it.get("notes", ""),
        "signup": it.get("signup", ""),
        "checked": it.get("checked", ""),
        "existing": it.get("existing", ""),
        "existing_id": it.get("existing_id", ""),
        "from_sources": it.get("from_sources", 0),
        "source_type": it.get("source_type", ""),
        "source_name": it.get("source_name", ""),
        "update_candidate": it.get("update_candidate") or None,
        "alternatives": [
            {"name": a.get("name", ""), "quota": a.get("quota", "")}
            for a in (it.get("alternatives") or [])[:4] if isinstance(a, dict)
        ],
    }


def _compute_update_candidates(items: list[dict], existing: list[dict]) -> None:
    """给与目录已有条目匹配、且额度/核实日期等有差异的条目挂 update_candidate（就地修改）。"""
    by_id = {e["id"]: e for e in existing}
    for it in items:
        it.pop("update_candidate", None)
        eid = it.get("existing_id") or ""
        old = by_id.get(eid)
        if not eid or not old:
            continue
        cand = {}
        for k in ("quota", "checked", "signup"):
            nv = str(it.get(k) or "").strip()
            ov = str(old.get(k) or "").strip()
            if nv and nv != ov:
                cand[k] = nv[:300]
        nk = str(it.get("kind") or "").strip()
        if nk in freecatalog.KIND_LABELS and nk != (old.get("kind") or ""):
            cand["kind"] = nk
        if cand:
            it["update_candidate"] = {
                "id": eid,
                "name": old.get("name") or it.get("name", ""),
                "old": {k: old.get(k) for k in cand},
                "new": cand,
            }


async def _execute_free_search(st, auto: bool = False) -> dict:
    """真正执行一次抓取（调用方须已持有 _FREE_SEARCH_LOCK / 置位 _FREE_INFLIGHT）。"""
    sources = _effective_free_sources(st)
    existing = freecatalog.all_entries(st)
    client = await upstream.get_client()

    async def one(src: dict):
        try:
            res = await freesearch.fetch_source(
                client, src["url"], src.get("type") or None,
                with_commit=(src.get("type") == "github"),
            )
        except Exception as e:  # 防御：单源异常不影响其它源
            res = {
                "ok": False, "kind": "-", "items": [],
                "error": f"{type(e).__name__}: {e}"[:200],
                "meta": {"status": 0, "parser": "-", "item_count": 0, "latest_checked": ""},
            }
        if res.get("ok"):
            for it in res.get("items") or []:
                it["_source"] = src["url"]
                it["source_type"] = src.get("type") or "web"
                it["source_name"] = src.get("name") or ""
            freesearch.annotate_duplicates(res.get("items") or [], existing)
            _compute_update_candidates(res.get("items") or [], existing)
        return src, res

    results = await asyncio.gather(*[one(s) for s in sources])
    out_sources, all_items = [], []
    for src, res in results:
        items = res.get("items") or []
        if res.get("ok"):
            all_items.extend(items)
        meta = res.get("meta") or {}
        out_sources.append({
            "id": src.get("id", ""), "type": src.get("type", "web"),
            "name": src.get("name") or freesearch.name_from_url(src["url"]),
            "url": src["url"],
            "ok": bool(res.get("ok")), "kind": res.get("kind", "-"),
            "error": res.get("error", ""), "items": items, "meta": meta,
        })
    merged = freesearch._merge_entries(all_items) if all_items else []
    cand_by_id = {}
    for it in all_items:
        if it.get("update_candidate"):
            cand_by_id.setdefault(it["update_candidate"]["id"], it["update_candidate"])
    for m in merged:
        m.pop("update_candidate", None)
        eid = m.get("existing_id") or ""
        if eid in cand_by_id:
            m["update_candidate"] = cand_by_id[eid]
    updatable = len(cand_by_id)

    now = int(time.time())
    cache = st.config.get("free_search_cache") or {}
    prev_attempt = int(cache.get("last_attempt_ts") or cache.get("ts") or 0)
    # 时间口径：last_attempt_ts = max(手动, 自动)（单调不回退），任何一次完成都更新（含部分/全部失败）
    last_attempt = max(now, prev_attempt)
    any_ok = any(s["ok"] for s in out_sources)
    last_success = last_attempt if any_ok else int(cache.get("last_success_ts") or 0)
    cache_sources = []
    for s in out_sources:
        meta = s.get("meta") or {}
        cache_sources.append({
            "id": s["id"], "type": s["type"], "name": s["name"], "url": s["url"],
            "ok": s["ok"], "kind": s["kind"], "error": s["error"],
            "item_count": len(s["items"]),
            "meta": {
                "status": meta.get("status", 0), "bytes": meta.get("bytes", 0),
                "parser": meta.get("parser", ""), "latest_checked": meta.get("latest_checked", ""),
                "repo_updated": meta.get("repo_updated", ""), "via_mirror": bool(meta.get("via_mirror")),
                "fetched_at": meta.get("fetched_at", now), "final_url": meta.get("final_url", s["url"]),
                "source_type": meta.get("source_type", s["type"]),
            },
            "items": [_cache_item(it) for it in s["items"]],
        })
    new_cache = {
        "ts": last_attempt,
        "last_attempt_ts": last_attempt,
        "last_success_ts": last_success,
        "auto_last_ts": now if auto else int(cache.get("auto_last_ts") or 0),
        "manual_last_ts": int(cache.get("manual_last_ts") or 0) if auto else now,
        "ok_count": sum(1 for s in out_sources if s["ok"]),
        "updatable_count": updatable,
        "sources": cache_sources,
        "merged": [_cache_item(m) for m in merged],
    }
    st.config["free_search_cache"] = new_cache
    st.save()
    return {
        "sources": out_sources, "merged": merged, "ts": last_attempt,
        "last_attempt_ts": last_attempt, "last_success_ts": last_success,
        "updatable_count": updatable, "auto": auto, "busy": False,
    }


@app.post("/admin/api/free/sources/test")
async def free_source_test(request: Request):
    """检测单个检索源：只抓这一个源并返回解析元信息，不写缓存、不改目录。"""
    g = _admin_guard(request)
    if g:
        return g
    body = await request.json()
    if not isinstance(body, dict):
        return JSONResponse({"detail": "请求格式不正确"}, status_code=400)
    src = body.get("source") if isinstance(body.get("source"), dict) else body
    url = str(src.get("url") or "").strip()
    stype = str(src.get("type") or "").strip().lower() or None
    test_url = freesearch.to_raw_url(url)
    parsed = urllib.parse.urlparse(test_url or url)
    if not url or parsed.scheme not in ("http", "https") or not parsed.netloc:
        return JSONResponse({"detail": "地址需为 http/https 开头的完整网址"}, status_code=400)
    client = await upstream.get_client()
    res = await freesearch.fetch_source(client, url, stype, with_commit=(stype == "github" or freesearch.guess_source_type(url) == "github"))
    items = res.get("items") or []
    return {
        "ok": bool(res.get("ok")), "kind": res.get("kind", "-"), "error": res.get("error", ""),
        "item_count": len(items),
        "sample": [str(it.get("name") or "") for it in items[:3]],
        "meta": res.get("meta") or {},
    }


@app.post("/admin/api/free/search")
async def free_search(request: Request):
    """手动触发的在线检索：抓取配置的源页面，解析条目并标注与现有目录的重复情况。只写缓存，不写目录。"""
    global _FREE_INFLIGHT
    g = _admin_guard(request)
    if g:
        return g
    if _FREE_INFLIGHT:
        return JSONResponse({"detail": "已有检索进行中，请稍候再试"}, status_code=409)
    _FREE_INFLIGHT = True
    st = store_mod.get_store()
    try:
        async with _FREE_SEARCH_LOCK:
            return await _execute_free_search(st, auto=False)
    except Exception as e:
        return JSONResponse({"detail": f"检索失败：{type(e).__name__}: {e}"[:240]}, status_code=500)
    finally:
        _FREE_INFLIGHT = False


@app.post("/admin/api/free/auto_check")
async def free_auto_check(request: Request):
    """自动检查（打开免费资源页时由前端触发）：受 free_auto_check 开关与 24h 节流约束，
    只更新缓存与「有 N 条可更新」角标，不自动改目录。"""
    global _FREE_INFLIGHT
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    if not st.settings.get("free_auto_check", True):
        return {"skipped": "disabled", "busy": False}
    cache = st.config.get("free_search_cache") or {}
    now = int(time.time())
    last = int(cache.get("last_attempt_ts") or cache.get("ts") or 0)
    if last and (now - last) < _FREE_AUTO_THROTTLE_SEC:
        return {"skipped": "fresh", "busy": False, "ts": last,
                "updatable_count": int(cache.get("updatable_count") or 0)}
    if _FREE_INFLIGHT:
        return {"busy": True, "skipped": "busy"}
    _FREE_INFLIGHT = True
    try:
        async with _FREE_SEARCH_LOCK:
            return await _execute_free_search(st, auto=True)
    except Exception as e:
        return JSONResponse({"detail": f"自动检查失败：{type(e).__name__}: {e}"[:240]}, status_code=500)
    finally:
        _FREE_INFLIGHT = False


@app.get("/admin/api/free/cache")
async def free_cache_get(request: Request):
    """返回最近一次检索的缓存（弹窗可先秒显，再后台刷新）。"""
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    cache = st.config.get("free_search_cache") or {}
    if not cache or not cache.get("sources"):
        return {"cached": False, "sources": [], "merged": [], "ts": 0, "updatable_count": 0}
    out = dict(cache)
    out["cached"] = True
    out.setdefault("ts", cache.get("last_attempt_ts") or 0)
    out.setdefault("last_attempt_ts", cache.get("ts") or 0)
    return out


@app.get("/admin/api/free/meta")
async def free_meta(request: Request):
    """免费资源页顶部的动态摘要：内置数/核对日期/上次检索时间/各源摘要/可更新数。"""
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    cache = st.config.get("free_search_cache") or {}
    configured = st.settings.get("free_sources_v2") or []
    cached_by_id = {s.get("id") or s.get("url"): s for s in (cache.get("sources") or [])}
    cached_by_url = {s.get("url"): s for s in (cache.get("sources") or [])}
    sources_meta = []
    latest_src_date = ""
    for s in configured:
        if not isinstance(s, dict):
            continue
        c = cached_by_id.get(s.get("id")) or cached_by_url.get(s.get("url")) or {}
        meta = c.get("meta") or {}
        src_date = meta.get("latest_checked") or meta.get("repo_updated") or ""
        if src_date and src_date > latest_src_date:
            latest_src_date = src_date
        sources_meta.append({
            "id": s.get("id", ""), "name": s.get("name", ""), "type": s.get("type", "web"),
            "url": s.get("url", ""), "enabled": bool(s.get("enabled", True)),
            "checked": bool(c), "ok": bool(c.get("ok")) if c else False,
            "item_count": int(c.get("item_count") or 0), "error": c.get("error", "") if c else "",
            "parser": meta.get("parser", ""), "latest_checked": meta.get("latest_checked", ""),
            "repo_updated": meta.get("repo_updated", ""), "via_mirror": bool(meta.get("via_mirror")),
            "fetched_at": int(meta.get("fetched_at") or 0),
        })
    last_attempt = int(cache.get("last_attempt_ts") or cache.get("ts") or 0)
    return {
        "builtin_count": len(freecatalog.BUILTIN_FREE_CATALOG),
        "builtin_checked": freecatalog.CHECKED,
        "custom_count": len(st.config.get("free_custom") or []),
        "last_attempt_ts": last_attempt,
        "last_success_ts": int(cache.get("last_success_ts") or 0),
        "updatable_count": int(cache.get("updatable_count") or 0),
        "ok_count": int(cache.get("ok_count") or 0),
        "auto_check": bool(st.settings.get("free_auto_check", True)),
        "next_auto_ts": (last_attempt + _FREE_AUTO_THROTTLE_SEC) if last_attempt else 0,
        "latest_source_date": latest_src_date,
        "has_cache": bool(cache.get("sources")),
        "sources": sources_meta,
    }


@app.post("/admin/api/free/import")
async def free_import(request: Request):
    """把预览勾选的条目导入为自定义条目；body.updates 用于更新已有内置条目（只改白名单字段）。"""
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    body = await request.json()
    items = body.get("items") or []
    updates = body.get("updates") or []
    if not isinstance(items, list):
        items = []
    if not isinstance(updates, list):
        updates = []
    if not items and not updates:
        return JSONResponse({"detail": "没有要导入或更新的条目"}, status_code=400)
    existing_names = {e["name"] for e in freecatalog.all_entries(st)}
    created, skipped = [], []
    for it in items[:80]:
        if not isinstance(it, dict):
            continue
        name = (it.get("name") or "").strip()
        if not name or name in existing_names:
            skipped.append(name or "(无名条目)")
            continue
        try:
            entry = freecatalog.add_custom(st, it, strict=False)
            existing_names.add(entry["name"])
            created.append(entry["name"])
        except ValueError as e:
            skipped.append(f"{name}: {e}")
    updated = freecatalog.apply_overrides(st, updates) if updates else []
    if updated:
        cache = st.config.get("free_search_cache")
        if isinstance(cache, dict):
            upd_ids = {u.get("id") for u in updates if isinstance(u, dict)}
            for m in cache.get("merged") or []:
                if isinstance(m, dict) and m.get("existing_id") in upd_ids:
                    m.pop("update_candidate", None)
            cache["updatable_count"] = sum(1 for m in (cache.get("merged") or []) if isinstance(m, dict) and m.get("update_candidate"))
    st.save()
    return {"created": created, "skipped": skipped, "updated": updated}


@app.delete("/admin/api/free/custom/{eid}")
async def free_custom_delete(eid: str, request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    if freecatalog.remove_custom(st, eid):
        st.save()
        return {"ok": True}
    return JSONResponse({"detail": "条目不存在"}, status_code=404)


# ---- 日志与统计 ----
@app.get("/admin/api/logs")
async def logs(request: Request, limit: int = 50, offset: int = 0, status: str = "",
               channel: str = "", model: str = "", q: str = ""):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    total, rows = st.query_logs(limit=min(limit, 200), offset=offset,
                                status=status or None, channel_id=channel or None,
                                model=model or None, q=q or None)
    return {"total": total, "rows": rows}


@app.post("/admin/api/logs/clear")
async def logs_clear(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    store_mod.get_store().clear_logs()
    return {"ok": True}


@app.get("/admin/api/stats")
async def stats(request: Request, hours: int = 24):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    hours = max(1, min(hours, 24 * 30))
    return {"summary": st.stats_summary(hours), "timeseries": st.timeseries(hours)}


# ---- 设置 ----
@app.get("/admin/api/settings")
async def settings_get(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    s = dict(st.settings)
    s["admin_password"] = bool(s["admin_password"])
    return s


@app.put("/admin/api/settings")
async def settings_put(request: Request):
    g = _admin_guard(request)
    if g:
        return g
    body = await request.json()
    st = store_mod.get_store()
    patch = {}
    if "free_sources_v2" in body:
        raw_v2 = body["free_sources_v2"]
        if not isinstance(raw_v2, list):
            return JSONResponse({"detail": "free_sources_v2 需为检索源列表"}, status_code=400)
        norm, _warns = freesearch.normalize_sources(raw_v2)
        patch["free_sources_v2"] = norm
        patch["free_sources"] = freesearch.v2_to_legacy(norm)  # 同步旧字段副本（降级兼容）
    elif "free_sources" in body:
        # 旧入口兼容：字符串列表或换行文本 → v2（上限 20，原为 10）
        srcs = body["free_sources"]
        if isinstance(srcs, str):
            srcs = srcs.replace("\r", "\n").split("\n")
        if isinstance(srcs, list):
            clean = [s.strip() for s in srcs if isinstance(s, str) and s.strip()][:20]
            norm, _warns = freesearch.normalize_sources(clean)
            patch["free_sources_v2"] = norm
            patch["free_sources"] = freesearch.v2_to_legacy(norm)
    for k in ("port", "host", "auth_required", "default_strategy", "timeout_seconds",
              "connect_timeout", "cooldown_failures", "cooldown_seconds", "autostart",
              "tray_on_close", "start_minimized", "onboarded", "free_auto_check"):
        if k in body:
            patch[k] = body[k]
    if "port" in patch:
        try:
            if isinstance(patch["port"], bool):
                raise ValueError
            p = int(patch["port"])
        except (TypeError, ValueError):
            return JSONResponse({"detail": "端口范围 1-65535"}, status_code=400)
        if not (1 <= p <= 65535):
            return JSONResponse({"detail": "端口范围 1-65535"}, status_code=400)
        patch["port"] = p
    if "host" in patch and (not isinstance(patch["host"], str) or not patch["host"].strip()):
        return JSONResponse({"detail": "监听地址不能为空"}, status_code=400)
    if "default_strategy" in patch:
        from .router_engine import STRATEGIES
        if patch["default_strategy"] not in STRATEGIES:
            return JSONResponse({"detail": "不支持的路由策略"}, status_code=400)
    # F1：数值项类型/范围校验，脏值回 400 而非 500
    for k, lo, hi, cast in (("timeout_seconds", 5, 3600, float), ("connect_timeout", 1, 120, float),
                            ("cooldown_failures", 1, 100, int), ("cooldown_seconds", 1, 3600, float)):
        if k in patch:
            try:
                if isinstance(patch[k], bool):
                    raise ValueError
                n = cast(patch[k])
                if n != n or not (lo <= n <= hi):
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                return JSONResponse({"detail": f"{k} 需为 {lo}-{hi} 之间的数字"}, status_code=400)
            patch[k] = n
    for k in ("auth_required", "autostart", "tray_on_close", "start_minimized", "onboarded", "free_auto_check"):
        if k in patch:
            patch[k] = bool(patch[k])
    if body.get("admin_password") is not None and body["admin_password"] != "":
        patch["admin_password"] = str(body["admin_password"])[:128]
    if body.get("clear_admin_password"):
        patch["admin_password"] = ""
    st.update_settings(patch)
    if "autostart" in patch:
        try:
            from .tray import set_autostart
            set_autostart(bool(patch["autostart"]))
        except Exception:
            pass
    _issue_admin_token()
    return {"ok": True, "restart_required": "port" in patch or "host" in patch}


# ---- 备份与恢复 ----
@app.get("/admin/api/backup")
async def backup_config(request: Request, sanitize: bool = True):
    """导出配置备份。sanitize=True 时渠道上游 Key 以 *** 代替（防泄露）；
    sanitize=False 时解密导出明文（本机 DPAPI 加密的 Key 导出后可在新机直接使用）。"""
    g = _admin_guard(request)
    if g:
        return g
    import copy
    st = store_mod.get_store()
    cfg = copy.deepcopy(st.config)
    for c in cfg.get("channels", []):
        if c.get("api_key") or c.get("api_keys"):
            if sanitize:
                c["api_key"] = "***"
                c["api_keys"] = ["***"] * len(c.get("api_keys") or [""])
            else:
                keys = st.channel_keys(c)
                c["api_key"] = keys[0] if keys else ""
                c["api_keys"] = keys
    return cfg


@app.post("/admin/api/restore")
async def restore_config(request: Request):
    """导入配置备份：覆盖 channels/aliases/api_keys/free_custom 与可识别的设置项。"""
    g = _admin_guard(request)
    if g:
        return g
    st = store_mod.get_store()
    body = await request.json()
    cfg = body.get("config") if isinstance(body.get("config"), dict) else body
    if not isinstance(cfg, dict):
        return JSONResponse({"detail": "备份文件格式不正确"}, status_code=400)
    import copy
    src = copy.deepcopy(cfg)
    # 防呆：脱敏备份（渠道 Key 为 ***）拦下，避免把真实 Key 覆盖成占位符
    from . import crypto
    for c in src.get("channels", []):
        if not isinstance(c, dict):
            continue
        if c.get("api_key") == "***" or "***" in (c.get("api_keys") or []):
            return JSONResponse(
                {"detail": "备份已脱敏（渠道 Key 为 ***），无法恢复密钥。请重新导出「包含密钥」的完整备份后再恢复。"},
                status_code=400)
    # 立即重加密：非脱敏备份中的明文 Key 统一走 DPAPI 加密，恢复后不留明文窗口
    if isinstance(src.get("channels"), list):
        src["channels"] = [_channel_sanitize(c) if isinstance(c, dict) else c for c in src["channels"]]
    for section in ("channels", "aliases", "api_keys", "free_custom"):
        if isinstance(src.get(section), list):
            st.config[section] = src[section]
    # C4：free_overrides 不含敏感字段（仅额度/备注/入口/核实日期/类别），脱敏备份中也原样保留并恢复
    if isinstance(src.get("free_overrides"), dict):
        clean_ov = {}
        for eid, ov in src["free_overrides"].items():
            if not isinstance(eid, str) or not isinstance(ov, dict):
                continue
            patch_ov = {}
            for k in freecatalog.OVERRIDE_FIELDS:
                if k not in ov or ov[k] in (None, ""):
                    continue
                v = str(ov[k]).strip()[:300]
                if not v or (k == "kind" and v not in freecatalog.KIND_LABELS):
                    continue
                patch_ov[k] = v
            if patch_ov:
                clean_ov[eid] = patch_ov
        st.config["free_overrides"] = clean_ov
    if isinstance(src.get("settings"), dict):
        for k in store_mod.DEFAULT_SETTINGS:
            if k in src["settings"]:
                st.config["settings"][k] = src["settings"][k]
        # 旧版备份（只有 free_sources、没有 v2）自动迁移
        if "free_sources_v2" not in src["settings"] and "free_sources" in src["settings"]:
            st.config["settings"]["free_sources_v2"] = freesearch.legacy_to_v2(src["settings"]["free_sources"])
        store_mod.sanitize_settings(st.config["settings"])  # 规范化 + 同步旧字段副本
        st.config["settings"].setdefault("onboarded", True)  # 恢复过的环境不再弹向导
    if isinstance(src.get("free_results"), dict):
        st.config["free_results"] = src["free_results"]
    # 清空检索缓存，让下次打开免费资源页时重新自动检查
    st.config["free_search_cache"] = {}
    st.save()
    return {
        "ok": True,
        "channels": len(st.config["channels"]),
        "aliases": len(st.config["aliases"]),
        "api_keys": len(st.config["api_keys"]),
        "free_custom": len(st.config["free_custom"]),
    }


# ------------------------------------------------------- 静态面板

_dashboard = Path(store_mod.resource_dir())
if (_dashboard / "index.html").exists():
    app.mount("/admin/static", StaticFiles(directory=str(_dashboard)), name="dashboard")


@app.get("/admin")
@app.get("/admin/{rest:path}")
async def admin_page(rest: str = ""):
    index = _dashboard / "index.html"
    if index.exists():
        return RedirectResponse("/admin/static/index.html", status_code=302)
    return JSONResponse({"detail": "面板资源缺失"}, status_code=404)


@app.get("/")
async def root():
    return RedirectResponse("/admin", status_code=302)
