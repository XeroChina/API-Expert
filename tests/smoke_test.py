# -*- coding: utf-8 -*-
"""端到端冒烟测试：起 mock 上游 + SmartRoute，验证转发/鉴权/流式/降级/熔断/日志统计。

运行: python tests/smoke_test.py
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error
import http.server as httpsrv
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):  # Windows 控制台默认 GBK，强制 UTF-8
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

GW = "http://127.0.0.1:20129"
MOCK_A_PORT, MOCK_B_PORT, MOCK_C_PORT = 9101, 9102, 9103

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  ({detail})" if detail and not cond else ""))


def http(method, url, body=None, headers=None, timeout=15):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def jbody(raw):
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        raise AssertionError(f"响应不是 JSON: {raw[:300]!r}")


def get_header(headers, name):
    """email.Message 转 dict 后丢失大小写不敏感特性，这里手工兼容。"""
    lname = name.lower()
    for k, v in headers.items():
        if k.lower() == lname:
            return v
    return None


def wait_health(url, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            s, _, _ = http("GET", url, timeout=3)
            if s == 200:
                return True
        except Exception:
            pass
        time.sleep(0.4)
    return False


def main():
    procs = []
    py = sys.executable
    try:
        # 1. 启动 mock 上游：A 正常 / B 正常 / C 恒定 500
        for port, model, mode in [
            (MOCK_A_PORT, "mock-a-model", "ok"),
            (MOCK_B_PORT, "mock-b-model", "ok"),
            (MOCK_C_PORT, "mock-c-model", "fail500"),
        ]:
            procs.append(subprocess.Popen(
                [py, os.path.join(ROOT, "tests", "mock_upstream.py"),
                 "--port", str(port), "--model", model, "--mode", mode],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

        # 2. 启动 SmartRoute（隔离数据目录）
        data_dir = tempfile.mkdtemp(prefix="sr_smoke_")
        env = dict(os.environ, ZHUANJIA_DATA_DIR=data_dir, PYTHONPATH=ROOT)
        procs.append(subprocess.Popen(
            [py, "-m", "backend.main", "--port", "20129", "--headless"],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT))

        print(">> 等待服务启动…")
        assert wait_health(GW + "/health"), "SmartRoute 未在 30s 内就绪"
        check("健康检查 /health", True)

        # 3. 读取网关 Key
        with open(os.path.join(data_dir, "config.json"), "r", encoding="utf-8") as f:
            cfg = json.load(f)
        gw_key = cfg["api_keys"][0]["key"]
        auth = {"Authorization": "Bearer " + gw_key}

        # 4. 配置渠道 A/B/C 与别名
        admin = {}
        def admin_api(method, path, body=None):
            s, _, raw = http(method, GW + "/admin/api" + path, body, admin)
            return s, jbody(raw) if raw else {}

        admin_api("PUT", "/settings", {"auth_required": True})
        chans = {}
        for name, port, model, prio in [
            ("渠道A", MOCK_A_PORT, "mock-a-model", 10),
            ("渠道B", MOCK_B_PORT, "mock-b-model", 20),
            ("渠道C", MOCK_C_PORT, "mock-c-model", 5),
        ]:
            s, ch = admin_api("POST", "/channels", {
                "name": name, "base_url": f"http://127.0.0.1:{port}/v1",
                "api_key": "mock-key", "models": [model], "priority": prio,
            })
            assert s == 200, f"创建渠道失败: {ch}"
            chans[name] = ch["id"]

        s, alias = admin_api("POST", "/aliases", {
            "alias": "best-model",
            "targets": [
                {"channel_id": chans["渠道A"], "model": "mock-a-model"},
                {"channel_id": chans["渠道B"], "model": "mock-b-model"},
            ],
        })
        assert s == 200, f"创建别名失败: {alias}"
        print(">> 渠道与路由规则已配置")

        # 5. 鉴权
        s, _, _ = http("POST", GW + "/v1/chat/completions",
                       {"model": "mock-a-model", "messages": [{"role": "user", "content": "hi"}]})
        check("未带 Key 请求被拒(401)", s == 401, f"got {s}")
        s, _, _ = http("POST", GW + "/v1/chat/completions",
                       {"model": "mock-a-model", "messages": [{"role": "user", "content": "hi"}]},
                       {"Authorization": "Bearer sk-sr-wrongkey"})
        check("错误 Key 请求被拒(401)", s == 401, f"got {s}")

        # 6. 非流式转发 + 渠道头
        s, hdr, raw = http("POST", GW + "/v1/chat/completions",
                           {"model": "mock-a-model", "messages": [{"role": "user", "content": "hi"}]}, auth)
        data = jbody(raw)
        check("非流式转发成功(200)", s == 200, f"got {s} {raw[:200]}")
        check("响应内容来自渠道A", "mock-a-model" in data.get("choices", [{}])[0].get("message", {}).get("content", ""))
        check("X-Route-Channel 标记渠道A", urllib.parse.unquote(get_header(hdr, "X-Route-Channel") or "") == "渠道A",
              str(get_header(hdr, "X-Route-Channel")))
        check("usage 透传(18 tokens)", data.get("usage", {}).get("total_tokens") == 18)

        # 7. 模型列表聚合
        s, _, raw = http("GET", GW + "/v1/models", None, auth)
        ids = [m["id"] for m in jbody(raw).get("data", [])]
        check("/v1/models 聚合渠道模型与别名", all(m in ids for m in ["mock-a-model", "mock-b-model", "best-model", "auto"]))

        # 8. 流式请求
        s, hdr, raw = http("POST", GW + "/v1/chat/completions",
                           {"model": "mock-a-model", "stream": True,
                            "messages": [{"role": "user", "content": "hi"}]}, auth, timeout=20)
        text = raw.decode("utf-8")
        check("流式返回 SSE(200)", s == 200 and "data:" in text)
        check("SSE 注释含渠道名", ": channel=渠道A" in text)
        check("流式含 [DONE]", "[DONE]" in text)

        # 9. 降级：C 优先级最高但恒定 500，请求 mock-c-model 只有 C 一个候选 → 失败
        s, _, raw = http("POST", GW + "/v1/chat/completions",
                         {"model": "mock-c-model", "messages": [{"role": "user", "content": "hi"}]}, auth)
        check("唯一候选失败时返回 502", s == 502, f"got {s}")

        # 10. 别名降级链：杀掉渠道A进程，best-model 应切到渠道B
        procs[0].terminate()  # 渠道A (9101)
        time.sleep(0.6)
        s, hdr, raw = http("POST", GW + "/v1/chat/completions",
                           {"model": "best-model", "messages": [{"role": "user", "content": "hi"}]}, auth, timeout=20)
        data = jbody(raw)
        check("A 宕机后降级到 B(200)", s == 200, f"got {s} {raw[:200]}")
        check("降级后 X-Route-Channel=渠道B", urllib.parse.unquote(get_header(hdr, "X-Route-Channel") or "") == "渠道B",
              str(get_header(hdr, "X-Route-Channel")))

        # 11. 熔断：连续失败达到阈值(默认3)后 candidates 标记 open
        for _ in range(3):
            http("POST", GW + "/v1/chat/completions",
                 {"model": "mock-c-model", "messages": [{"role": "user", "content": "hi"}]}, auth)
        s, _, raw = http("GET", GW + "/admin/api/candidates?model=mock-c-model", None, admin)
        cands = jbody(raw).get("candidates", [])
        check("渠道C 触发熔断标记", any(c.get("breaker_open") for c in cands), json.dumps(cands, ensure_ascii=False))

        # 12. 流式降级：mock-a 已死，直接流式请求渠道A模型 → 应有候选失败信息返回
        s, _, raw = http("POST", GW + "/v1/chat/completions",
                         {"model": "best-model", "stream": True,
                          "messages": [{"role": "user", "content": "hi"}]}, auth, timeout=20)
        text = raw.decode("utf-8")
        check("流式经降级链仍可用(B 应答)", s == 200 and "mock-b-model" in text, text[:200])

        # 13. 日志与统计
        s, _, raw = http("GET", GW + "/admin/api/logs?limit=100", None, admin)
        total, rows = jbody(raw)["total"], jbody(raw)["rows"]
        check("请求日志已记录", total >= 6, f"total={total}")
        s, _, raw = http("GET", GW + "/admin/api/stats", None, admin)
        stats = jbody(raw)
        check("统计汇总 tokens>0", stats["summary"]["tokens"] > 0)
        check("统计含渠道分布", len(stats["summary"]["channels"]) >= 2)
        check("趋势序列 24 个点", len(stats["timeseries"]) == 24)

        # 14. 面板资源
        s, _, raw = http("GET", GW + "/admin/static/index.html", None, admin)
        check("管理面板页面可访问", s == 200 and "API砖家" in raw.decode("utf-8"))
        s, _, _ = http("GET", GW + "/admin/static/chart.umd.js", None, admin)
        check("Chart.js 本地资源可访问", s == 200)

        # 14.5 模型获取与验证
        chB_id = chans["渠道B"]
        s, _, raw = http("POST", GW + f"/admin/api/channels/{chB_id}/fetch_models", None, admin)
        fm = jbody(raw)
        check("获取模型返回免费标记", s == 200 and fm.get("total") == 1 and fm["models"][0]["id"] == "mock-b-model"
              and fm["models"][0]["free"] is None, json.dumps(fm, ensure_ascii=False)[:150])
        s, _, raw = http("POST", GW + "/admin/api/channels/__probe__/fetch_models",
                         {"name": "(探测)", "base_url": f"http://127.0.0.1:{MOCK_B_PORT}/v1",
                          "api_key": "x", "models": []}, admin)
        check("保存前探测获取模型", s == 200 and jbody(raw).get("total") == 1, raw[:150])
        s, _, raw = http("POST", GW + f"/admin/api/channels/{chB_id}/verify_models",
                         {"models": ["mock-b-model", "不存在的模型"]}, admin)
        vr = jbody(raw)
        ok_map = {r["model"]: r["ok"] for r in vr.get("results", [])}
        check("批量实测标记可用/不可用", s == 200 and ok_map.get("mock-b-model") is True
              and ok_map.get("不存在的模型") is False, json.dumps(vr, ensure_ascii=False)[:200])

        # 15. 免费资源目录
        s, _, raw = http("GET", GW + "/admin/api/free/list", None, admin)
        free_entries = jbody(raw)
        check("免费目录内置条目 >= 9", s == 200 and len(free_entries) >= 9, f"got {len(free_entries)}")
        keyless = [e for e in free_entries if not e.get("needs_key")]
        check("含免 Key 公益条目", len(keyless) >= 1)

        # 自定义条目 → 指向 mock B（A 在降级测试中已被终止）
        s, custom = admin_api("POST", "/free/custom", {
            "name": "测试公益站", "base_url": f"http://127.0.0.1:{MOCK_B_PORT}/v1",
            "models": ["mock-b-model"], "needs_key": False, "quota": "无限", "signup": "",
        })
        check("新增自定义免费条目", s == 200, str(custom))
        s, tr = admin_api("POST", "/free/test", {"id": custom["id"]})
        check("免Key条目真实测试通过", s == 200 and tr.get("ok") is True, json.dumps(tr, ensure_ascii=False)[:150])
        s, ch_from_free = admin_api("POST", "/free/add_channel", {"id": custom["id"], "channel_name": "免费站渠道"})
        check("一键添加为渠道", s == 200 and ch_from_free.get("base_url") == f"http://127.0.0.1:{MOCK_B_PORT}/v1")
        s, _, raw = http("POST", GW + "/v1/chat/completions",
                         {"model": "mock-b-model", "messages": [{"role": "user", "content": "hi"}]}, auth)
        check("新添加的免费渠道可用", s == 200, f"got {s}")
        s, _ = admin_api("DELETE", f"/free/custom/{custom['id']}")
        check("删除自定义条目", s == 200)

        # needs_key 条目未填 Key 时仅探测可达性（mock A 的 /models 无需鉴权，探测可达）
        s, pr = admin_api("POST", "/free/test", {"id": "free_siliconflow"})
        check("需Key条目无Key时返回可达性探测", s == 200 and pr.get("mode") == "probe",
              json.dumps(pr, ensure_ascii=False)[:150])

        # 16. 在线检索（手动触发）：本地 JSON 目录源 → 预览 → 导入 → 去重
        catalog = {"services": [
            {"name": "JSON源测试站", "kind": "tier",
             "base_url": f"http://127.0.0.1:{MOCK_B_PORT}/v1", "models": ["mock-b-model"],
             "needs_key": False, "quota": "每日 1 亿次免费", "signup": "https://example.com"},
            {"name": "仅信息条目（无地址）", "kind": "limited",
             "quota": "限时免费待补地址", "signup": "https://example.org"},
        ]}

        class _Handler(httpsrv.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps(catalog, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        cat_srv = httpsrv.HTTPServer(("127.0.0.1", 0), _Handler)
        cat_port = cat_srv.server_address[1]
        threading.Thread(target=cat_srv.serve_forever, daemon=True).start()
        try:
            admin_api("PUT", "/settings", {"free_sources": [f"http://127.0.0.1:{cat_port}/catalog.json"]})
            s, sr = admin_api("POST", "/free/search")
            src = (sr.get("sources") or [{}])[0]
            check("在线检索解析 JSON 源成功", s == 200 and src.get("ok") and len(src.get("items", [])) >= 2,
                  json.dumps(sr, ensure_ascii=False)[:200])
            first = src["items"][0]
            check("检索条目去重标注正确", first.get("existing") == "", json.dumps(first, ensure_ascii=False)[:150])
            s, imp = admin_api("POST", "/free/import", {"items": src["items"]})
            check("导入所选条目", s == 200 and len(imp.get("created", [])) == 2, json.dumps(imp, ensure_ascii=False)[:150])
            s, lst = admin_api("GET", "/free/list")
            names = [e["name"] for e in lst]
            check("目录中出现导入条目", "JSON源测试站" in names)
            s, imp2 = admin_api("POST", "/free/import", {"items": [first]})
            check("重复导入被跳过", s == 200 and len(imp2.get("skipped", [])) >= 1, json.dumps(imp2, ensure_ascii=False)[:150])
            noaddr = [e for e in lst if e["name"] == "仅信息条目（无地址）"][0]
            s, upd = admin_api("PUT", f"/free/custom/{noaddr['id']}",
                               {"base_url": f"http://127.0.0.1:{MOCK_B_PORT}/v1", "models": ["mock-b-model"]})
            check("编辑自定义条目补地址", s == 200 and upd.get("base_url"))
            s, tr = admin_api("POST", "/free/test", {"id": noaddr["id"]})
            check("补地址后可测试通过", s == 200 and tr.get("ok") is True, json.dumps(tr, ensure_ascii=False)[:150])
            admin_api("DELETE", f"/free/custom/{noaddr['id']}")
            json_ch = [e for e in lst if e["name"] == "JSON源测试站"][0]
            admin_api("DELETE", f"/free/custom/{json_ch['id']}")
            admin_api("PUT", "/settings", {"free_sources": ["https://aihot.news/free-tokens"]})
        finally:
            cat_srv.shutdown()

        # 16.5 Key 池与余额查询
        s, ch_pool = admin_api("POST", "/channels", {
            "name": "Key池渠道", "preset": "deepseek",
            "base_url": f"http://127.0.0.1:{MOCK_B_PORT}/v1",
            "api_keys": ["sk-test-1", "sk-test-2"], "models": ["mock-b-model"],
        })
        check("多 Key 渠道创建", s == 200, str(ch_pool)[:120])
        s, _, raw = http("GET", GW + "/admin/api/channels", None, admin)
        pool_row = [c for c in jbody(raw) if c["name"] == "Key池渠道"][0]
        check("渠道返回 Key 数量且不回显明文", pool_row.get("key_count") == 2 and not pool_row.get("api_key"),
              json.dumps(pool_row, ensure_ascii=False)[:150])
        s, bal = admin_api("POST", f"/channels/{ch_pool['id']}/balance")
        check("DeepSeek 式余额解析", s == 200 and bal.get("ok") and "28.66" in bal.get("text", ""),
              json.dumps(bal, ensure_ascii=False)[:150])
        s, _, raw = http("POST", GW + "/v1/chat/completions",
                         {"model": "mock-b-model", "messages": [{"role": "user", "content": "hi"}]}, auth)
        check("Key 池渠道正常转发", s == 200, f"got {s}")

        # 17. 备份与恢复 + 日志路由详情
        s, _, raw = http("GET", GW + "/admin/api/backup?sanitize=true", None, admin)
        bak = jbody(raw)
        check("备份导出（渠道 Key 脱敏）", s == 200 and isinstance(bak.get("channels"), list)
              and all(c.get("api_key") == "***" for c in bak["channels"] if c.get("api_key")))
        s, _, raw = http("GET", GW + "/admin/api/logs?limit=3", None, admin)
        rows = jbody(raw)["rows"]
        success_rows = [r for r in rows if r["status"] == "success"]
        check("日志含路由详情(route_note)", success_rows and success_rows[0].get("route_note"),
              json.dumps(rows[0] if rows else {}, ensure_ascii=False)[:200])
        check("日志含请求摘要(req_summary)", success_rows and success_rows[0].get("req_summary"))
        s, _, raw = http("POST", GW + "/admin/api/restore", {"config": bak}, admin)
        check("脱敏备份恢复被拒绝(400)", s == 400, f"got {s}")
        s, _, raw = http("GET", GW + "/admin/api/backup?sanitize=false", None, admin)
        bak_full = jbody(raw)
        s, _, raw = http("POST", GW + "/admin/api/restore", {"config": bak_full}, admin)
        rr = jbody(raw)
        check("恢复导入成功（含密钥完整备份）", s == 200 and rr.get("channels") == len(bak_full["channels"]),
              json.dumps(rr, ensure_ascii=False)[:150])
        s, _, raw = http("GET", GW + "/admin/api/settings", None, admin)
        check("onboarded 设置存在", s == 200 and "onboarded" in jbody(raw))

        print(f"\n===== 结果: {len(PASS)} 通过 / {len(FAIL)} 失败 =====")
        if FAIL:
            print("失败项:", FAIL)
            sys.exit(1)
    finally:
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass


if __name__ == "__main__":
    main()
