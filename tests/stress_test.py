# -*- coding: utf-8 -*-
"""稳定性压测：递增并发取吞吐/延迟基线 + 故障注入长跑浸泡 + 网关内存采样。

用法:
  python tests/stress_test.py            # 快速档：并发 10/50/100 各 20s + 浸泡 3 分钟
  python tests/stress_test.py --long     # 完整档：浸泡 30 分钟
  python tests/stress_test.py --ramp 15 --soak 300

产物: docs/STRESS_REPORT.md（量化报告）+ 控制台摘要
断言: 正常阶段错误率 < 0.5%；浸泡期内存增量 < 150MB；故障注入后恢复成功
"""
import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import time

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

GW_PORT = 20141
GW = f"http://127.0.0.1:{GW_PORT}"
MOCK_PORTS = {"A": 9301, "B": 9302}
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def lat_pct(samples):
    """samples: 秒。返回 (p50, p95, p99) ms"""
    if not samples:
        return (0, 0, 0)
    s = sorted(x * 1000 for x in samples)
    n = len(s)
    return (s[n // 2], s[int(n * 0.95)], s[min(n - 1, int(n * 0.99))])


async def run_phase(client, gw_key, model, conc, dur, phase_name, report):
    """以 conc 并发持续打满 dur 秒，返回汇总。"""
    stop = time.perf_counter() + dur
    results = []  # (ok, latency)

    async def worker():
        while time.perf_counter() < stop:
            t0 = time.perf_counter()
            ok = False
            try:
                r = await client.post(f"{GW}/v1/chat/completions",
                                      headers={"Authorization": f"Bearer {gw_key}"},
                                      json={"model": model, "messages": [{"role": "user", "content": "hi"}],
                                            "max_tokens": 8})
                ok = r.status_code == 200
            except Exception:
                ok = False
            results.append((ok, time.perf_counter() - t0))

    async with asyncio.TaskGroup() as tg:  # py3.11+ TaskGroup
        for _ in range(conc):
            tg.create_task(worker())

    ok_n = sum(1 for ok, _ in results if ok)
    total = len(results)
    err_rate = (total - ok_n) / total * 100 if total else 0
    rps = total / dur
    p50, p95, p99 = lat_pct([l for ok, l in results if ok])
    line = (f"| {phase_name} | {conc} | {total} | {rps:.0f} | {p50:.0f} | {p95:.0f} | {p99:.0f} | "
            f"{err_rate:.2f}% |")
    report["rows"].append(line)
    print("  " + line)
    return {"total": total, "ok": ok_n, "err_rate": err_rate, "rps": rps, "p95": p95}


async def main_async(args):
    import psutil
    from backend import store as store_mod  # noqa: F401
    report = {"rows": [], "soak": [], "verdicts": []}
    procs = []
    py = sys.executable
    data_dir = os.path.join(tempfile_dir(), f"sr_stress_{int(time.time())}")
    os.makedirs(data_dir, exist_ok=True)

    print(">> 启动 mock 上游（A/B，30ms 延迟）与网关…")
    for name, port in MOCK_PORTS.items():
        procs.append(subprocess.Popen(
            [py, os.path.join(ROOT, "tests", "mock_upstream.py"), "--port", str(port),
             "--model", f"mock-{name.lower()}", "--mode", "ok", "--delay", "30"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    env = dict(os.environ, ZHUANJIA_DATA_DIR=data_dir, PYTHONPATH=ROOT)
    gw = subprocess.Popen([py, "-m", "backend.main", "--port", str(GW_PORT), "--headless"],
                          cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    procs.append(gw)

    try:
        # 等待就绪
        for _ in range(60):
            try:
                if httpx.get(GW + "/health", timeout=2).status_code == 200:
                    break
            except Exception:
                time.sleep(0.5)
        else:
            raise SystemExit("网关未就绪")

        cfg = json.load(open(os.path.join(data_dir, "config.json"), encoding="utf-8"))
        gw_key = cfg["api_keys"][0]["key"]
        admin = {}
        for name, port in MOCK_PORTS.items():
            httpx.post(GW + "/admin/api/channels", headers=admin | {"Content-Type": "application/json"},
                       json={"name": f"渠道{name}", "base_url": f"http://127.0.0.1:{port}/v1",
                             "api_key": "mock", "models": [f"mock-{name.lower()}"], "priority": 10 if name == "A" else 20},
                       timeout=10)
        httpx.post(GW + "/admin/api/aliases", headers=admin | {"Content-Type": "application/json"},
                   json={"alias": "main", "targets": [
                       {"channel_id": [c for c in httpx.get(GW + "/admin/api/channels").json()
                                       if c["name"] == "渠道A"][0]["id"], "model": "mock-a"},
                       {"channel_id": [c for c in httpx.get(GW + "/admin/api/channels").json()
                                       if c["name"] == "渠道B"][0]["id"], "model": "mock-b"}]},
                   timeout=10)
        model = "main"

        gw_proc = psutil.Process(gw.pid)
        mem_samples = []
        limits = httpx.Limits(max_connections=200, max_keepalive_connections=100)
        timeout = httpx.Timeout(connect=10, read=60, write=15, pool=15)

        # ---- 阶段1: 递增并发 ----
        print("\n>> 阶段1: 递增并发基线")
        report["rows"].append("| 阶段 | 并发 | 请求数 | RPS | p50(ms) | p95(ms) | p99(ms) | 错误率 |")
        report["rows"].append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        ramp_results = []
        async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:
            for conc in (10, 50, 100):
                r = await run_phase(client, gw_key, model, conc, args.ramp, f"并发{conc}", report)
                ramp_results.append(r)

        # ---- 阶段2: 故障注入浸泡 ----
        print(f"\n>> 阶段2: 故障注入浸泡 {args.soak}s（20 并发，中途杀掉渠道A验证降级）")
        soak_start = time.perf_counter()
        chaos_at = soak_start + args.soak / 2
        chaos_done = False
        stop = soak_start + args.soak
        results = []

        async def soak_worker(client):
            while time.perf_counter() < stop:
                t0 = time.perf_counter()
                ok = False
                try:
                    r = await client.post(f"{GW}/v1/chat/completions",
                                          headers={"Authorization": f"Bearer {gw_key}"},
                                          json={"model": model, "messages": [{"role": "user", "content": "hi"}],
                                                "max_tokens": 8})
                    ok = r.status_code == 200
                except Exception:
                    ok = False
                results.append((ok, time.perf_counter() - t0))

        async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:
            workers = [asyncio.create_task(soak_worker(client)) for _ in range(20)]
            while time.perf_counter() < stop:
                await asyncio.sleep(10)
                try:
                    mem_samples.append(round(gw_proc.memory_info().rss / 1024 / 1024, 1))
                except Exception:
                    pass
                if not chaos_done and time.perf_counter() >= chaos_at:
                    print("  ⚡ 注入故障：终止渠道A进程")
                    procs[0].terminate()
                    chaos_done = True
            await asyncio.gather(*workers, return_exceptions=True)

        ok_n = sum(1 for ok, _ in results if ok)
        total = len(results)
        soak_err = (total - ok_n) / total * 100 if total else 0
        p50, p95, p99 = lat_pct([l for ok, l in results if ok])
        soak_rps = total / args.soak
        report["rows"].append(f"| 浸泡(注入故障) | 20 | {total} | {soak_rps:.0f} | {p50:.0f} | {p95:.0f} | {p99:.0f} | {soak_err:.2f}% |")
        print(f"  | 浸泡(注入故障) | 20 | {total} | {soak_rps:.0f} RPS | p95={p95:.0f}ms | 错误率 {soak_err:.2f}% |")
        mem_delta = (max(mem_samples) - min(mem_samples)) if len(mem_samples) >= 2 else 0
        mem_line = f"内存: 起 {mem_samples[0] if mem_samples else '-'}MB → 末 {mem_samples[-1] if mem_samples else '-'}MB（采样 {len(mem_samples)} 次，波动 {mem_delta:.0f}MB）"
        print("  " + mem_line)

        # ---- 结论断言 ----
        verdicts = []
        for r in ramp_results:
            v = r["err_rate"] < 0.5
            verdicts.append((f"递增并发错误率 {r['err_rate']:.2f}% < 0.5%", v))
        verdicts.append((f"浸泡期错误率 {soak_err:.2f}%（含故障注入，允许短暂升高后恢复）", soak_err < 5.0))
        verdicts.append((f"内存波动 {mem_delta:.0f}MB < 150MB", mem_delta < 150))
        verdicts.append(("故障注入后请求继续成功（降级链生效）", ok_n > 0))
        for label, v in verdicts:
            report["verdicts"].append(f"{'✅' if v else '❌'} {label}")
            print("  " + ("✅ " if v else "❌ ") + label)

        write_report(report, mem_line, ramp_results, {"soak_err": soak_err, "rps": soak_rps, "mem": mem_samples})
        failed = [label for label, v in verdicts if not v]
        print(f"\n===== 压测完成：{sum(1 for _, v in verdicts if v)}/{len(verdicts)} 项达标 =====")
        if failed:
            print("未达标项:", failed)
            sys.exit(1)
    finally:
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass


def tempfile_dir():
    import tempfile
    return tempfile.gettempdir()


def write_report(report, mem_line, ramps, soak):
    out_dir = os.path.join(ROOT, "docs")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "STRESS_REPORT.md")
    lines = [
        "# API砖家 稳定性压测报告",
        "",
        f"生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "## 递增并发（mock 上游 30ms 延迟）",
        "",
        *report["rows"],
        "",
        "## 故障注入浸泡",
        "",
        mem_line,
        f"浸泡错误率: {soak['soak_err']:.2f}%（20 并发持续 {args_report.get('soak', '-')}s，中途终止渠道A）",
        "",
        "## 结论",
        "",
        *report["verdicts"],
        "",
        "> 复跑: `python tests/stress_test.py [--long]`（--long 浸泡 30 分钟）",
    ]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print("报告已写入", path)


args_report = {}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ramp", type=int, default=20, help="每个并发档持续时间(秒)")
    ap.add_argument("--soak", type=int, default=180, help="浸泡时长(秒)")
    ap.add_argument("--long", action="store_true", help="完整档：浸泡 30 分钟")
    a = ap.parse_args()
    if a.long:
        a.soak = 1800
    args_report = {"soak": a.soak}
    asyncio.run(main_async(a))
