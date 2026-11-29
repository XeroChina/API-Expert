# -*- coding: utf-8 -*-
"""给演示环境灌渠道/别名数据，并发几条测试请求。"""
import json
import os
import sys

import httpx

GW = "http://127.0.0.1:20128"

def main():
    cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".demo-data", "config.json")
    with open(cfg_path, encoding="utf-8") as f:
        key = json.load(f)["api_keys"][0]["key"]
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key}

    r = httpx.post(GW + "/admin/api/channels", headers=headers, json={
        "name": "演示渠道 A", "base_url": "http://127.0.0.1:9101/v1",
        "api_key": "mock", "models": ["mock-a-model"], "priority": 10})
    print(r.status_code, r.text[:120])
    id1 = r.json()["id"]
    r = httpx.post(GW + "/admin/api/channels", headers=headers, json={
        "name": "演示渠道 B", "base_url": "http://127.0.0.1:9102/v1",
        "api_key": "mock", "models": ["mock-b-model"], "priority": 20})
    id2 = r.json()["id"]
    print(r.status_code)

    r = httpx.post(GW + "/admin/api/aliases", headers=headers, json={
        "alias": "best-model",
        "targets": [{"channel_id": id1, "model": "mock-a-model"},
                    {"channel_id": id2, "model": "mock-b-model"}]})
    print("alias:", r.status_code)

    # 发几条请求制造日志数据（1 条非流式 + 2 条流式）
    for i, stream in enumerate([False, True, True]):
        body = {"model": "best-model", "messages": [{"role": "user", "content": f"第{i}条演示"}], "stream": stream}
        with httpx.stream("POST", GW + "/v1/chat/completions", headers=headers, json=body, timeout=30) as resp:
            content = ""
            for line in resp.iter_lines():
                if line.startswith("data:") and "[DONE]" not in line:
                    try:
                        d = json.loads(line[5:])
                        content += d.get("choices", [{}])[0].get("delta", {}).get("content", "")
                    except Exception:
                        pass
                elif not stream and line:
                    content = line
            print(f"请求{i} stream={stream}: {resp.status_code}, 内容片段: {content[:40]}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
