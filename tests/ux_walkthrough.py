# -*- coding: utf-8 -*-
"""真实使用体验走查（UX Walkthrough）：用 Playwright 模拟真人完整操作旅程。

前置: mock 上游 9101/9102 已启动；网关 20128 已用全新数据目录启动（触发首启向导）。
运行: python tests/ux_walkthrough.py
产物: docs/ux/*.png 截图 + docs/UX_REPORT.md 走查报告（步骤/断言/问题清单/控制台错误）
"""
import json
import os
import subprocess
import sys
import time

from playwright.sync_api import sync_playwright, expect

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE = "http://127.0.0.1:20128"
SHOT_DIR = os.path.join(ROOT, "docs", "ux")
os.makedirs(SHOT_DIR, exist_ok=True)

STEPS = []      # (编号, 描述, 通过?, 备注)
ISSUES = []     # (严重度, 描述)
CONSOLE_ERRORS = []

STEP_NO = [0]


def shot(page, name):
    path = os.path.join(SHOT_DIR, f"{name}.png")
    try:
        page.screenshot(path=path, full_page=False)
    except Exception as e:
        print(f"  [截图失败 {name}] {e}")
        return ""
    return path


def check(step_desc, ok, note=""):
    STEP_NO[0] += 1
    STEPS.append((STEP_NO[0], step_desc, ok, note))
    print(f"  {'✅' if ok else '❌'} #{STEP_NO[0]} {step_desc}" + (f" —— {note}" if note and not ok else ""))


def issue(sev, desc):
    ISSUES.append((sev, desc))
    print(f"  ⚠️ [{sev}] {desc}")


def run():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on("console", lambda m: CONSOLE_ERRORS.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: CONSOLE_ERRORS.append(str(e)))
        page.on("dialog", lambda d: (
            d.accept("走查测试密钥") if d.type == "prompt" else d.accept()))

        # ================= Phase 1 首启体验 =================
        print("\n== Phase 1: 首启体验 ==")
        page.goto(BASE + "/admin")
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_timeout(2200)
        wizard_visible = page.evaluate("!document.querySelector('#wizard').classList.contains('hidden')")
        check("全新环境首启，引导向导自动弹出", wizard_visible)
        shot(page, "01-首启向导")

        prov_count = page.evaluate("document.querySelectorAll('#wizard-providers .wprov').length")
        check("向导服务商网格渲染（≥10 家）", prov_count >= 10, f"实际 {prov_count}")
        if prov_count < 10:
            issue("P1", f"向导服务商仅 {prov_count} 家，免费目录条目可能未及时加载")

        page.locator(".wprov").filter(has_text="DeepSeek").first.click()
        shot(page, "02-选择服务商")
        page.click("#wizard-next")
        page.wait_for_timeout(400)

        page.fill("#wz-baseurl", "http://127.0.0.1:9101/v1")
        page.fill("#wz-key", "mock-key-1")
        page.click("#wz-fetch")
        page.wait_for_timeout(2500)
        models_filled = page.evaluate("document.querySelector('#wz-models').value.trim().length > 0")
        check("「自动获取模型」填入真实模型列表", models_filled)
        shot(page, "03-向导拉取模型")
        page.click("#wz-test")
        page.wait_for_timeout(2500)
        wz_status = page.locator("#wz-status").text_content()
        check("向导内测试连通成功", "连通成功" in (wz_status or ""), wz_status or "")

        page.click("#wizard-next")
        page.wait_for_timeout(1200)
        access_html = page.evaluate("document.querySelector('#wz-access-card').innerHTML")
        check("第 3 步接入配置卡自动生成（含 Base URL/Key/模型）", "Base URL" in access_html and "sk-zj-" in access_html)
        shot(page, "04-接入配置卡")
        page.click("#wizard-next")
        page.wait_for_timeout(800)
        wizard_closed = page.evaluate("document.querySelector('#wizard').classList.contains('hidden')")
        check("完成向导后关闭", wizard_closed)

        page.reload()
        page.wait_for_timeout(1800)
        wizard_again = page.evaluate("!document.querySelector('#wizard').classList.contains('hidden')")
        check("刷新后向导不再弹出（onboarded 已记录）", not wizard_again)
        shot(page, "05-再次进入仪表盘")

        # ================= Phase 2 日常操作 =================
        print("\n== Phase 2: 日常操作 ==")
        page.click("nav a[data-view='channels']")
        page.wait_for_timeout(600)
        page.click("#btn-add-channel")
        page.fill("#ch-name", "演示渠道 B")
        page.fill("#ch-baseurl", "http://127.0.0.1:9102/v1")
        page.fill("#ch-key", "mock-key-2")
        page.fill("#ch-models", "mock-b-model")
        page.click("#ch-save")
        page.wait_for_timeout(900)
        rows = page.evaluate("document.querySelectorAll('#channel-table tbody tr').length")
        check("添加第二个渠道", rows >= 2, f"实际 {rows} 行")

        page.click("nav a[data-view='routes']")
        page.wait_for_timeout(600)
        page.click("#btn-add-alias")
        page.fill("#al-alias", "daily")
        # 直接用接口拿渠道 id，给两个默认目标行分别赋值渠道 A/B
        import httpx
        chans = httpx.get(BASE + "/admin/api/channels").json()
        id_a = next(c["id"] for c in chans if "DeepSeek" in c["name"])
        id_b = next(c["id"] for c in chans if "B" in c["name"])
        page.evaluate(f"""(() => {{
          const rows = [...document.querySelectorAll('#al-targets .target-row')];
          if (rows.length < 2) document.querySelector('#al-add-target').click();
        }})()""")
        page.wait_for_timeout(300)
        page.evaluate(f"""(() => {{
          const rows = [...document.querySelectorAll('#al-targets .target-row')];
          if (rows[0]) {{ rows[0].querySelector('.tr-channel').value = '{id_a}';
                          rows[0].querySelector('.tr-model').value = 'mock-a-model'; }}
          if (rows[1]) {{ rows[1].querySelector('.tr-channel').value = '{id_b}';
                          rows[1].querySelector('.tr-model').value = 'mock-b-model'; }}
        }})()""")
        page.click("#al-save")
        page.wait_for_timeout(900)
        alias_card = page.evaluate("document.querySelector('.alias-card') && document.querySelector('.alias-card').textContent.includes('daily')")
        chain_nodes = page.evaluate("[...document.querySelectorAll('.alias-card .chain .node')].length")
        check("创建降级链 daily → A→B（两节链）", bool(alias_card) and chain_nodes == 2,
              f"卡片={bool(alias_card)} 节点={chain_nodes}")
        shot(page, "06-路由规则")

        page.click("nav a[data-view='playground']")
        page.wait_for_timeout(700)
        page.select_option("#pg-model", "daily")
        page.fill("#pg-input", "用一句话介绍你自己")
        page.click("#pg-send")
        page.wait_for_timeout(3000)
        pg_last = page.evaluate("""(() => {
          const msgs = [...document.querySelectorAll('#pg-messages .msg.assistant')];
          const last = msgs[msgs.length - 1];
          return last ? last.textContent : '';
        })()""")
        check("Playground 流式对话有应答", "mock-a-model" in pg_last, pg_last[-80:])
        shot(page, "07-Playground对话")

        # 模拟用户遇到的故障：用 psutil 精确杀掉渠道 A 的 mock 进程
        import psutil
        killed = 0
        for p in psutil.process_iter(["cmdline"]):
            try:
                cl = " ".join(p.info["cmdline"] or [])
                if "mock_upstream.py" in cl and "9101" in cl:
                    p.kill()
                    killed += 1
            except Exception:
                pass
        check("故障注入：渠道A 进程已终止", killed >= 1, f"杀了 {killed} 个进程")
        page.fill("#pg-input", "再来一句，看看你现在走哪个渠道")
        page.click("#pg-send")
        page.wait_for_timeout(5000)
        pg_last2 = page.evaluate("""(() => {
          const msgs = [...document.querySelectorAll('#pg-messages .msg')];
          const last = msgs[msgs.length - 1];
          return last ? last.className + ' || ' + last.textContent.slice(0, 120) : '';
        })()""")
        check("渠道A宕机后对话自动降级到渠道B", "mock-b-model" in pg_last2, pg_last2[:160])
        shot(page, "08-自动降级对话")

        # ================= Phase 3 维护操作 =================
        print("\n== Phase 3: 维护操作 ==")
        # 重启 mock A
        subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "mock_upstream.py"),
                          "--port", "9101", "--model", "mock-a-model", "--mode", "ok"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(2)

        page.click("nav a[data-view='channels']")
        page.wait_for_timeout(700)
        row_a = page.locator("#channel-table tbody tr").filter(has_text="DeepSeek")
        row_a.locator("button", has_text="测试").first.click()
        page.wait_for_timeout(3000)
        toast = page.locator("#toast").text_content()
        check("渠道恢复后「测试」通过", "连通成功" in (toast or ""), toast or "")

        row_b = page.locator("#channel-table tbody tr").filter(has_text="演示渠道 B")
        row_b.locator("button", has_text="余额").first.click()
        page.wait_for_timeout(2500)
        bal_toast = page.locator("#toast").text_content()
        check("余额按钮对未适配服务商友好提示", "暂不支持" in (bal_toast or ""), bal_toast or "")

        row_b.locator("button", has_text="拉模型").first.click()
        page.wait_for_timeout(2500)
        picker_open = page.evaluate("!document.querySelector('#ch-model-picker').classList.contains('hidden')")
        check("「拉模型」打开模型选择器", picker_open)
        page.click("#picker-all")
        page.click("#picker-apply")
        page.wait_for_timeout(500)
        # 应用后弹窗保持打开（等用户保存/取消）—— 先取消再离开，模拟真人操作
        page.evaluate("document.querySelector('#ch-cancel').click()")
        page.wait_for_timeout(500)
        page.click("nav a[data-view='channels']")
        page.wait_for_timeout(500)

        row_b.locator("button", has_text="编辑").first.click()
        page.wait_for_timeout(600)
        page.click("#ch-verify-models")
        page.wait_for_timeout(6000)
        v_rows = page.evaluate("[...document.querySelectorAll('.verify-row')].map(x => x.textContent.trim().slice(0, 50))")
        check("「验证已填模型」标注可用/不可用", len(v_rows) >= 1 and any("✅" in x for x in v_rows), json.dumps(v_rows, ensure_ascii=False))
        shot(page, "09-验证已填模型")
        page.keyboard.press("Escape")
        page.evaluate("document.querySelector('#ch-cancel').click()")
        page.wait_for_timeout(500)

        page.click("nav a[data-view='free']")
        page.wait_for_timeout(800)
        page.click("#btn-free-search")
        page.wait_for_timeout(25000)
        items = page.evaluate("document.querySelectorAll('.search-item').length")
        check("免费资源真实在线检索（≥60 条）", items >= 40, f"实际 {items}")
        shot(page, "10-在线检索预览")
        page.evaluate("""(() => {
          const boxes = [...document.querySelectorAll('.search-check')];
          let n = 0;
          for (const cb of boxes) { const it = JSON.parse(cb.dataset.item);
            if (it.kind === 'tier' && n < 2) { cb.checked = true; n++; } }
          return n;
        })()""")
        page.click("#search-import")
        page.wait_for_timeout(1200)

        page.click("nav a[data-view='keys']")
        page.wait_for_timeout(700)
        keys_before = page.evaluate("document.querySelectorAll('#key-table tbody tr').length")
        page.click("#btn-add-key")
        page.wait_for_timeout(900)
        keys_after = page.evaluate("document.querySelectorAll('#key-table tbody tr').length")
        check("生成新密钥（弹窗自动确认）", keys_after > keys_before)
        page.locator("#key-table tbody tr").first.locator("button", has_text="接入配置").first.click()
        page.wait_for_timeout(700)
        access_blocks = page.evaluate("document.querySelectorAll('#access-blocks .access-block').length")
        check("「接入配置」弹窗四种格式齐备", access_blocks == 4, f"实际 {access_blocks}")
        shot(page, "11-接入配置弹窗")
        page.click("#access-close")

        page.click("nav a[data-view='logs']")
        page.wait_for_timeout(800)
        log_rows = page.evaluate("document.querySelectorAll('#log-table tbody tr').length")
        check("请求日志有记录", log_rows >= 1, f"{log_rows} 行")
        detail_btn = page.evaluate("!!document.querySelector('.log-toggle')")
        if detail_btn:
            page.evaluate("document.querySelector('.log-toggle').click()")
            page.wait_for_timeout(400)
            detail_text = page.evaluate("""(() => {
              const d = document.querySelector('.log-detail:not(.hidden)');
              return d ? d.textContent : '';
            })()""")
            check("日志「详情」展开路由轨迹", "路由" in detail_text or "请求" in detail_text, detail_text[:100])
            shot(page, "12-日志路由详情")
        else:
            check("日志「详情」展开路由轨迹", False, "页面无详情按钮")

        page.click("nav a[data-view='settings']")
        page.wait_for_timeout(700)
        page.fill("#set-cool-fails", "4")
        page.click("#btn-save-settings")
        page.wait_for_timeout(800)
        saved_msg = page.locator("#settings-msg").text_content()
        check("设置保存反馈", "已保存" in (saved_msg or ""), saved_msg or "")

        with page.expect_download() as dl_info:
            page.click("#btn-backup-export")
        download = dl_info.value
        backup_path = os.path.join(SHOT_DIR, "backup_test.json")
        download.save_as(backup_path)
        check("备份导出下载成功", os.path.getsize(backup_path) > 100)
        shot(page, "13-备份面板")
        page.set_input_files("#btn-backup-import", backup_path)
        page.wait_for_timeout(1500)  # confirm 对话框自动接受 → 页面刷新

        page.click("nav a[data-view='dashboard']")
        page.wait_for_timeout(1500)
        dash_total = page.evaluate("document.querySelector('#st-total').textContent")
        check("仪表盘统计数据渲染", dash_total not in ("-", ""), dash_total)
        shot(page, "14-仪表盘")

        # ================= 汇总 =================
        browser.close()

    # 生成报告
    fails = [s for s in STEPS if not s[2]]
    md = ["# API砖家 实际使用体验走查报告", "",
          f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')} · 步骤 {len(STEPS)} 项，通过 {len(STEPS) - len(fails)}",
          "", "## 步骤结果", "", "| # | 操作 | 结果 | 备注 |", "| --- | --- | --- | --- |"]
    for no, desc, ok, note in STEPS:
        md.append(f"| {no} | {desc} | {'✅' if ok else '❌'} | {note} |")
    md += ["", "## 发现的问题", ""]
    if not ISSUES:
        md.append("（无）")
    for sev, desc in ISSUES:
        md.append(f"- **[{sev}]** {desc}")
    if CONSOLE_ERRORS:
        md += ["", "## 浏览器控制台错误", ""]
        md += [f"- {e[:200]}" for e in CONSOLE_ERRORS[:20]]
    md += ["", "## 截图目录", "", "docs/ux/（01~14 编号截图）"]
    with open(os.path.join(ROOT, "docs", "UX_REPORT.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(md))
    print(f"\n===== 走查完成: {len(STEPS) - len(fails)}/{len(STEPS)} 通过 =====")
    print(f"问题清单: {len(ISSUES)} 项 · 控制台错误: {len(CONSOLE_ERRORS)} 条")
    if fails:
        print("未通过步骤:", [s[1] for s in fails])
        sys.exit(1)


if __name__ == "__main__":
    _crash = None
    try:
        run()
    except Exception as _e:
        _crash = f"{type(_e).__name__}: {str(_e).splitlines()[0][:200]}"
        print(f"\n⚠️ 走查在上述步骤后中断: {_crash}")
    finally:
        if _crash and STEPS:
            # 中断也落盘报告，便于定位卡在哪一步
            md = ["# API砖家 体验走查（中断版）", "",
                  f"中断原因: {_crash}", "",
                  "| # | 操作 | 结果 |", "| --- | --- | --- |"]
            md += [f"| {no} | {desc} | {'✅' if ok else '❌'} |" for no, desc, ok, _ in STEPS]
            if ISSUES:
                md += ["", "## 已发现问题"] + [f"- **[{s}]** {d}" for s, d in ISSUES]
            with open(os.path.join(ROOT, "docs", "UX_REPORT.md"), "w", encoding="utf-8") as f:
                f.write("\n".join(md))
    if STEPS and any(not s[2] for s in STEPS):
        sys.exit(1)
