# -*- coding: utf-8 -*-
"""模拟 OpenAI 兼容上游服务器，用于冒烟测试。

用法: python mock_upstream.py --port 9101 --model mock-a --mode ok|fail500|timeout [--delay 100]
"""
import argparse
import asyncio
import json
import time

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse


def make_app(model: str, mode: str, delay_ms: int) -> FastAPI:
    app = FastAPI()

    @app.get("/v1/models")
    async def models():
        return {"object": "list", "data": [{"id": model, "object": "model"}]}

    # 余额查询端点（DeepSeek / 硅基流动 风格），供余额解析测试
    @app.get("/user/balance")
    @app.get("/v1/user/balance")
    async def ds_balance():
        return {"is_available": True, "balance_infos": [
            {"currency": "CNY", "total_balance": "28.66"}]}

    @app.get("/v1/user/info")
    async def sf_info():
        return {"code": 200, "data": {"balance": "8.88", "totalBalance": "108.88"}}

    @app.post("/v1/chat/completions")
    async def chat(body: dict):
        if body.get("model") != model:  # 模拟上游对不存在模型的 404
            return JSONResponse({"error": {"message": f"model not found: {body.get('model')}",
                                           "type": "invalid_request_error"}}, status_code=404)
        stream = bool(body.get("stream"))
        if mode == "fail500":
            return JSONResponse({"error": {"message": "mock 内部错误(500)", "type": "server_error"}}, status_code=500)
        if mode == "timeout":
            await asyncio.sleep(60)
        if delay_ms:
            await asyncio.sleep(delay_ms / 1000)
        now = int(time.time())
        if not stream:
            return {
                "id": "chatcmpl-mock", "object": "chat.completion", "created": now, "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": f"你好，我是 {model}（非流式）"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
            }

        async def gen():
            pieces = ["你好", "，", "我是 ", model, "（流式）"]
            for i, piece in enumerate(pieces):
                chunk = {
                    "id": "chatcmpl-mock", "object": "chat.completion.chunk", "created": now, "model": model,
                    "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
                }
                if i == len(pieces) - 1:
                    chunk["usage"] = {"prompt_tokens": 10, "completion_tokens": 12, "total_tokens": 22}
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                await asyncio.sleep(0.03)
            yield "data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    return app


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--model", default="mock-a")
    p.add_argument("--mode", default="ok", choices=["ok", "fail500", "timeout"])
    p.add_argument("--delay", type=int, default=0, help="首字节延迟 ms")
    args = p.parse_args()
    uvicorn.run(make_app(args.model, args.mode, args.delay), host="127.0.0.1",
                port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
