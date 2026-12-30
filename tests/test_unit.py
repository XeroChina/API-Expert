# -*- coding: utf-8 -*-
"""核心逻辑单元测试（离线、纯逻辑、不依赖真实网络）。

运行: python -m unittest tests.test_unit -v
"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ZHUANJIA_DATA_DIR", tempfile.mkdtemp(prefix="sr_unit_"))


def make_cfg(channels=(), aliases=(), settings_over=None):
    from backend import store as store_mod
    settings = {**store_mod.DEFAULT_SETTINGS, **(settings_over or {})}
    return {
        "settings": settings,
        "channels": list(channels),
        "aliases": list(aliases),
        "api_keys": [],
        "free_custom": [],
        "free_results": {},
    }


def ch(cid, name="渠道", base="http://x/v1", models=("m1",), priority=100, weight=1, enabled=True, key="k"):
    return {"id": cid, "name": name, "base_url": base, "api_key": key, "models": list(models),
            "priority": priority, "weight": weight, "enabled": enabled, "timeout": None, "note": ""}


class FakeStore:
    """注入 router_engine / keys / freecatalog 的轻量替身，避免触碰真实配置。"""

    def __init__(self, cfg):
        self.config = cfg

    @property
    def settings(self):
        return self.config["settings"]

    def save(self):
        pass

    def today_stats(self):
        return {"total": 0, "success": 0}


def inject(cfg):
    from backend import store as store_mod
    fake = FakeStore(cfg)
    patches = [mock.patch.object(store_mod, "store", fake),
               mock.patch.object(store_mod, "get_store", lambda: fake)]
    for p in patches:
        p.start()
    return patches


def release(patches):
    for p in patches:
        p.stop()


# ---------------------------------------------------------------- 熔断器

class TestCircuitBreaker(unittest.TestCase):
    def setUp(self):
        self.patches = inject(make_cfg())
        from backend import router_engine
        self.re = router_engine
        self.br = self.re.CircuitBreaker()

    def tearDown(self):
        release(self.patches)

    def test_below_threshold_not_open(self):
        for _ in range(2):  # 阈值 3
            self.br.record_failure("a", "err")
        self.assertFalse(self.br.is_open("a"))

    def test_reaches_threshold_opens(self):
        for _ in range(3):
            self.br.record_failure("a", "err")
        self.assertTrue(self.br.is_open("a"))

    def test_success_resets(self):
        self.br.record_failure("a", "err")
        self.br.record_failure("a", "err")
        self.br.record_success("a")
        for _ in range(2):
            self.br.record_failure("a", "err")
        self.assertFalse(self.br.is_open("a"))

    def test_cooldown_expires(self):
        for _ in range(3):
            self.br.record_failure("a", "err")
        self.assertTrue(self.br.is_open("a"))
        # 时间推进 61 秒（冷却 60s）
        with mock.patch.object(self.re, "time") as t:
            t.time.return_value = __import__("time").time() + 61
            self.assertFalse(self.br.is_open("a"))

    def test_channels_isolated(self):
        for _ in range(3):
            self.br.record_failure("a", "err")
        self.assertFalse(self.br.is_open("b"))

    def test_snapshot_filters(self):
        for _ in range(3):
            self.br.record_failure("a", "err")
        snap = self.br.snapshot()
        self.assertIn("a", snap)


# ---------------------------------------------------------------- 候选选择

class TestCandidates(unittest.TestCase):
    def setUp(self):
        self.channels = [
            ch("c1", "A", models=("m",), priority=30),
            ch("c2", "B", models=("m",), priority=10),
            ch("c3", "C", models=("m",), priority=20),
            ch("c4", "D", models=("other",), priority=1, enabled=False),
        ]
        self.patches = inject(make_cfg(self.channels))
        from backend import router_engine
        self.re = router_engine
        # 每个用例独立熔断器，避免模块级单例跨用例串扰
        self.re.breaker = self.re.CircuitBreaker()

    def tearDown(self):
        release(self.patches)

    def test_priority_order(self):
        got = [c["id"] for c, _ in self.re.candidates_for("m")]
        self.assertEqual(got, ["c2", "c3", "c1"])

    def test_disabled_channel_excluded(self):
        got = [c["id"] for c, _ in self.re.candidates_for("m")]
        self.assertNotIn("c4", got)

    def test_alias_chain_order_and_dedupe(self):
        release(self.patches)
        cfg = make_cfg(
            self.channels[:3],
            aliases=[{"id": "al", "alias": "best", "targets": [
                {"channel_id": "c3", "model": "m"},
                {"channel_id": "c3", "model": "m"},  # 重复
                {"channel_id": "c1", "model": "m"},
            ], "enabled": True}],
        )
        p = inject(cfg)
        try:
            got = [c["id"] for c, _ in self.re.candidates_for("best")]
            self.assertEqual(got, ["c3", "c1"])
        finally:
            release(p)

    def test_alias_disabled_falls_back_to_direct(self):
        release(self.patches)
        cfg = make_cfg(self.channels[:3], aliases=[
            {"id": "al", "alias": "best", "targets": [{"channel_id": "c3", "model": "m"}], "enabled": False}])
        p = inject(cfg)
        try:
            # 别名停用 + 无渠道声明 "best" → 无候选；请求渠道声明的模型仍正常直连
            self.assertEqual([c["id"] for c, _ in self.re.candidates_for("best")], [])
            self.assertEqual([c["id"] for c, _ in self.re.candidates_for("m")], ["c2", "c3", "c1"])
        finally:
            release(p)

    def test_case_insensitive_fallback(self):
        release(self.patches)
        cfg = make_cfg([ch("c5", "E", models=("GLM-4-Flash",))])
        p = inject(cfg)
        try:
            got = [c["id"] for c, _ in self.re.candidates_for("glm-4-flash")]
            self.assertEqual(got, ["c5"])
        finally:
            release(p)

    def test_auto_model(self):
        got = [c["id"] for c, _ in self.re.candidates_for("auto")]
        self.assertEqual(len(got), 3)

    def test_open_breaker_skipped(self):
        self.re.breaker.record_failure("c2", "e")
        self.re.breaker.record_failure("c2", "e")
        self.re.breaker.record_failure("c2", "e")
        got = [c["id"] for c, _ in self.re.candidates_for("m")]
        self.assertNotIn("c2", got)

    def test_all_open_fallback_still_returns(self):
        for cid in ("c1", "c2", "c3"):
            for _ in range(3):
                self.re.breaker.record_failure(cid, "e")
        got = [c["id"] for c, _ in self.re.candidates_for("m")]
        self.assertEqual(len(got), 3)  # 兜底：全部熔断时不至于无候选

    def test_round_robin_rotates(self):
        release(self.patches)
        cfg = make_cfg(self.channels[:3])
        cfg["settings"]["default_strategy"] = "round_robin"
        p = inject(cfg)
        try:
            first = [c["id"] for c, _ in self.re.candidates_for("m")]
            second = [c["id"] for c, _ in self.re.candidates_for("m")]
            self.assertEqual(len(first), 3)
            self.assertNotEqual(first, second)
        finally:
            release(p)

    def test_weighted_returns_all(self):
        release(self.patches)
        cfg = make_cfg(self.channels[:3])
        cfg["settings"]["default_strategy"] = "weighted"
        p = inject(cfg)
        try:
            got = sorted(c["id"] for c, _ in self.re.candidates_for("m"))
            self.assertEqual(got, ["c1", "c2", "c3"])  # 全量返回，仅顺序随机
        finally:
            release(p)

    def test_unknown_model_no_candidates(self):
        self.assertEqual(self.re.candidates_for("nope"), [])


# ---------------------------------------------------------------- Key 鉴权

class TestKeys(unittest.TestCase):
    def setUp(self):
        cfg = make_cfg(settings_over={"auth_required": True})
        cfg["api_keys"] = [{"id": "k1", "name": "t", "key": "sk-zj-abc", "enabled": True},
                           {"id": "k2", "name": "t2", "key": "sk-zj-off", "enabled": False}]
        self.patches = inject(cfg)
        from backend import keys as keys_mod
        self.keys = keys_mod

    def tearDown(self):
        release(self.patches)

    def test_valid_key(self):
        self.assertTrue(self.keys.check_api_key("Bearer sk-zj-abc"))

    def test_invalid_key(self):
        self.assertFalse(self.keys.check_api_key("Bearer wrong"))

    def test_disabled_key_rejected(self):
        self.assertFalse(self.keys.check_api_key("Bearer sk-zj-off"))

    def test_x_api_key_header(self):
        self.assertTrue(self.keys.check_api_key(None, "sk-zj-abc"))

    def test_auth_disabled_allows_any(self):
        release(self.patches)
        p = inject(make_cfg(settings_over={"auth_required": False}))
        try:
            self.assertTrue(self.keys.check_api_key(None))
        finally:
            release(p)

    def test_generate_prefix(self):
        self.assertTrue(self.keys.generate_key().startswith("sk-zj-"))


# ---------------------------------------------------------------- 免费目录

class TestFreeCatalog(unittest.TestCase):
    def setUp(self):
        self.patches = inject(make_cfg())
        from backend import freecatalog
        self.fc = freecatalog

    def tearDown(self):
        release(self.patches)

    def test_builtin_count_and_fields(self):
        es = self.fc.builtin_entries()
        self.assertGreaterEqual(len(es), 15)
        for e in es:
            self.assertIn(e["kind"], ("tier", "limited", "keyless"))
            self.assertIn("needs_key", e)

    def test_add_custom_strict_requires_url(self):
        with self.assertRaises(ValueError):
            self.fc.add_custom(self.fc._ensure_sections and self._store(), {"name": "x", "models": ["m"]}, strict=True)

    def _store(self):
        from backend import store as store_mod
        return store_mod.store

    def test_add_custom_nonstrict_allows_empty_url(self):
        e = self.fc.add_custom(self._store(), {"name": "仅信息", "quota": "限免"}, strict=False)
        self.assertEqual(e["base_url"], "")

    def test_update_custom(self):
        st = self._store()
        e = self.fc.add_custom(st, {"name": "A", "base_url": "http://a/v1", "models": ["m"]}, strict=False)
        upd = self.fc.update_custom(st, e["id"], {"base_url": "http://b/v1", "models": ["m2"]})
        self.assertEqual(upd["base_url"], "http://b/v1")
        self.assertEqual(upd["models"], ["m2"])
        self.assertIsNone(self.fc.update_custom(st, "nope", {}))

    def test_remove_custom(self):
        st = self._store()
        e = self.fc.add_custom(st, {"name": "A", "base_url": "http://a/v1", "models": ["m"]}, strict=False)
        self.assertTrue(self.fc.remove_custom(st, e["id"]))
        self.assertFalse(self.fc.remove_custom(st, e["id"]))

    def test_results_capped(self):
        st = self._store()
        for i in range(120):
            self.fc.save_result(st, f"id{i}", {"ts": i})
        self.assertLessEqual(len(st.config["free_results"]), 100)


class TestFreesearch(unittest.TestCase):
    def setUp(self):
        self.patches = inject(make_cfg())
        from backend import freesearch
        self.fs = freesearch

    def tearDown(self):
        release(self.patches)

    def test_parse_aihot_fixture(self):
        fixture = os.path.join(ROOT, "tests", "fixtures", "aihot_page.html")
        if not os.path.exists(fixture):
            self.skipTest("fixture 不存在")
        items = self.fs.parse_aihot_html(open(fixture, encoding="utf-8").read())
        self.assertGreaterEqual(len(items), 60)
        kinds = {it["kind"] for it in items}
        self.assertIn("points", kinds)
        self.assertIn("tier", kinds)
        self.assertTrue(any(it["signup"] for it in items))

    def test_parse_catalog_json_wrapper(self):
        obj = {"services": [{"name": "X", "base_url": "http://x/v1", "models": ["m"], "needs_key": False}]}
        items = self.fs.parse_catalog_json(obj)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["kind"], "tier")
        self.assertFalse(items[0]["needs_key"])

    def test_parse_catalog_json_bare_list(self):
        items = self.fs.parse_catalog_json([{"name": "Y"}])
        self.assertEqual(items[0]["name"], "Y")

    def test_dedupe_by_brand_token(self):
        existing = [{"name": "硅基流动 SiliconFlow", "id": "free_siliconflow"}]
        items = [{"name": "硅基流动全新活动上线"}, {"name": "毫不相关的东西"}]
        self.fs.annotate_duplicates(items, existing)
        self.assertEqual(items[0]["existing"], "硅基流动 SiliconFlow")
        self.assertEqual(items[1]["existing"], "")

    def test_classify_points(self):
        self.assertEqual(self.fs._classify("TRAE 每天签到领 100 积分"), "points")
        self.assertEqual(self.fs._classify("某模型限时免费开放"), "limited")
        # 「试用/体验版」不判 junk，仍是可 API 调用的 tier
        self.assertEqual(self.fs._classify("Zed 14 天试用"), "tier")

    def test_parse_ld_json_offers(self):
        html = '''<html><head><script type="application/ld+json">
        {"@type":"CollectionPage","mainEntity":{"@type":"ItemList","itemListElement":[
          {"item":{"@type":"Offer","name":"Groq 免费层 每分钟 20 次（20 次）","seller":{"name":"Groq"},"url":"https://groq.com"}},
          {"item":{"@type":"Offer","name":"某音乐 · 每天签到领 500 积分（500 积分）","seller":{"name":"某音乐"},"url":"https://music.example"}}
        ]}}
        </script></head></html>'''
        items = self.fs.parse_ld_json(html)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["kind"], "tier")
        self.assertEqual(items[1]["kind"], "points")
        self.assertEqual(items[1]["name"], "某音乐")  # 取 " · " 左侧作名称
        self.assertEqual(items[0]["signup"], "https://groq.com")

    def test_parse_jidan_table(self):
        html = '''<table><tbody><tr>
        <th scope="row"><span class="topic-directory-name">Groq</span></th>
        <td><p>每分钟 30 次、每天 1,000 次</p><p class="entry-note muted">需要 API Key</p></td>
        <td><button data-copy-baseurl="https://api.groq.com/openai/v1/">x</button>
        <a class="topic-directory-button" href="https://console.groq.com/keys">申请 Key</a></td>
        </tr></tbody></table>'''
        items = self.fs.parse_jidan_html(html)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "Groq")
        self.assertEqual(items[0]["base_url"], "https://api.groq.com/openai/v1")
        self.assertEqual(items[0]["signup"], "https://console.groq.com/keys")
        self.assertIn("每分钟", items[0]["quota"])

    def test_merge_entries_dedup(self):
        a = [{"name": "硅基流动 SiliconFlow", "kind": "tier",
              "base_url": "https://api.siliconflow.cn/v1", "models": ["x"], "_source": "A"}]
        b = [{"name": "硅基流动实名认证送16元代金券", "kind": "points",
              "base_url": "", "models": [], "_source": "B"}]
        merged = self.fs._merge_entries(a + b)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["name"], "硅基流动 SiliconFlow")  # 优选含 base_url+models 那条
        self.assertEqual(merged[0]["from_sources"], 2)
        self.assertEqual(len(merged[0]["alternatives"]), 1)


class TestFreeSourcesV2(unittest.TestCase):
    """阶段 C：检索源 v2 模型 / GitHub 地址助手 / Markdown 解析 / 日期提取（全部离线夹具）。"""

    def setUp(self):
        self.patches = inject(make_cfg())
        from backend import freesearch
        self.fs = freesearch

    def tearDown(self):
        release(self.patches)

    def _fixture(self, name):
        return open(os.path.join(ROOT, "tests", "fixtures", name), encoding="utf-8").read()

    def test_github_url_helpers(self):
        fs = self.fs
        raw = "https://raw.githubusercontent.com/o/r/main/README.zh-CN.md"
        self.assertEqual(fs.to_raw_url("https://github.com/o/r/blob/main/README.zh-CN.md"), raw)
        self.assertEqual(fs.mirror_url("https://github.com/o/r/blob/main/README.zh-CN.md"),
                         "https://cdn.jsdelivr.net/gh/o/r@main/README.zh-CN.md")
        self.assertEqual(fs.to_raw_url("https://github.com/o/r"), "https://raw.githubusercontent.com/o/r/HEAD/README.md")
        info = fs.parse_github_url("https://cdn.jsdelivr.net/gh/o/r@main/README.zh-CN.md")
        self.assertEqual(info["raw"], raw)
        self.assertEqual(fs.guess_source_type(raw), "github")
        self.assertEqual(fs.guess_source_type("https://aihot.news/free-tokens"), "web")
        self.assertIsNone(fs.parse_github_url("https://example.com/a"))

    def test_normalize_sources_filters_dedupes_and_caps(self):
        fs = self.fs
        raw = [
            "https://a.example/free",
            {"url": "ftp://bad.example/x"},
            {"url": "https://b.example/x", "type": "ftp", "name": "N" * 80},
            {"url": "https://a.example/free"},  # 重复
        ] + [f"https://s{i}.example/list" for i in range(30)]
        norm, warns = fs.normalize_sources(raw)
        self.assertEqual(len(norm), fs.MAX_FREE_SOURCES)
        self.assertEqual(len(norm[0]["id"]) <= 40, True)
        urls = [s["url"] for s in norm]
        self.assertIn("https://a.example/free", urls)
        self.assertEqual(len(urls), len(set(urls)))
        b = [s for s in norm if s["url"] == "https://b.example/x"][0]
        self.assertEqual(b["type"], "web")       # 未知 type 归 web
        self.assertEqual(len(b["name"]), 60)     # 名称截断 60
        self.assertTrue(any("非法" in w for w in warns))
        self.assertTrue(any("超过上限" in w for w in warns))
        self.assertTrue(any("未知" in w for w in warns))

    def test_legacy_migration_and_sync(self):
        fs = self.fs
        v2 = fs.legacy_to_v2(["https://aihot.news/free-tokens", "https://github.com/o/r/blob/main/README.md"])
        self.assertEqual([s["type"] for s in v2], ["web", "github"])
        self.assertEqual(fs.v2_to_legacy(v2), ["https://aihot.news/free-tokens", "https://github.com/o/r/blob/main/README.md"])
        # 空/非法旧列表回落默认源
        self.assertEqual(len(fs.legacy_to_v2([])), len(fs.DEFAULT_SOURCES_V2))
        # 禁用源不写入旧副本
        v2[0]["enabled"] = False
        self.assertEqual(fs.v2_to_legacy(v2), ["https://github.com/o/r/blob/main/README.md"])

    def test_sanitize_settings_migrates_and_syncs(self):
        from backend import store as store_mod
        # 旧配置（只有 free_sources）→ 自动迁移出 v2，且旧字段与 v2 启用源同步
        s = {"port": 20128, "host": "127.0.0.1", "default_strategy": "priority",
             "timeout_seconds": 120, "connect_timeout": 10, "cooldown_failures": 3,
             "cooldown_seconds": 60, "auth_required": True, "admin_password": "",
             "free_sources": ["https://custom.example/list"], "autostart": False,
             "tray_on_close": False, "onboarded": True, "window_geometry": ""}
        warns = store_mod.sanitize_settings(s)
        self.assertEqual(warns, [])
        self.assertEqual(len(s["free_sources_v2"]), 1)
        self.assertEqual(s["free_sources_v2"][0]["url"], "https://custom.example/list")
        self.assertEqual(s["free_sources"], ["https://custom.example/list"])
        self.assertIs(s["free_auto_check"], True)
        # v2 权威：禁用后旧副本移除；非法条目告警并丢弃
        s2 = dict(s)
        s2["free_sources_v2"] = [{"type": "web", "name": "A", "url": "https://a.example/x", "enabled": False},
                                 {"type": "web", "url": "javascript:alert(1)"}]
        w2 = store_mod.sanitize_settings(s2)
        self.assertEqual(s2["free_sources"], [])
        self.assertEqual(len(s2["free_sources_v2"]), 1)
        self.assertTrue(any("free_sources_v2" in w for w in w2))
        # 非列表 v2 回落默认
        s3 = dict(s)
        s3["free_sources_v2"] = "oops"
        w3 = store_mod.sanitize_settings(s3)
        self.assertEqual(len(s3["free_sources_v2"]), len(self.fs.DEFAULT_SOURCES_V2))
        self.assertTrue(w3)

    def test_parse_ld_json_merges_all_blocks(self):
        html = '''<script type="application/ld+json">{"@type":"BreadcrumbList","itemListElement":[{"name":"a"}]}</script>
        <script type="application/ld+json">{"@type":"CollectionPage","mainEntity":{"itemListElement":[
          {"item":{"@type":"Offer","name":"A 免费层","url":"https://a.example"}}]}}</script>
        <script type="application/ld+json">{"@type":"CollectionPage","mainEntity":{"itemListElement":[
          {"item":{"@type":"Offer","name":"B 免费层","url":"https://b.example"}}]}}</script>'''
        items = self.fs.parse_ld_json(html)
        self.assertEqual([it["name"] for it in items], ["A 免费层", "B 免费层"])

    def test_parse_next_data_fallback(self):
        html = '<script id="__NEXT_DATA__" type="application/json">{"props":{"services":[{"name":"X 免费","url":"https://x.example"}]}}</script>'
        items = self.fs.parse_next_data(html)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "X 免费")

    def test_dates_extraction(self):
        import datetime
        fs = self.fs
        today = datetime.date(2026, 12, 30)
        self.assertEqual(fs.extract_latest_checked("目录数据更新: 2026-12-29 · README", today), "2026-12-29")
        self.assertEqual(fs.extract_latest_checked("资料最后整理：2026 年 12 月 10 日", today), "2026-12-10")
        self.assertEqual(fs.extract_latest_checked("> 最近核查：**2026 年 10 月 30 日**", today), "2026-10-30")
        self.assertEqual(fs.extract_latest_checked("Last checked: **2026-12-10**", today), "2026-12-10")
        self.assertEqual(fs.extract_latest_checked("12月30日核实", today), "2026-12-30")
        self.assertEqual(fs.extract_latest_checked("12月31日核实", today), "2025-12-31")  # 跨年回退上一年
        self.assertEqual(fs.extract_latest_checked("没有日期", today), "")

    def test_aihot_live_fixture(self):
        import datetime
        html = self._fixture("free_aihot_live.html")
        items = self.fs.parse_ld_json(html)
        self.assertGreaterEqual(len(items), 50)
        self.assertEqual(self.fs.extract_latest_checked(html, datetime.date(2026, 12, 30)), "2026-12-30")
        self.assertTrue(all(it["name"] and it["quota"] for it in items))

    def test_jidan_live_fixture(self):
        html = self._fixture("free_jidan_live.html")
        items = self.fs.parse_jidan_html(html)
        self.assertGreaterEqual(len(items), 15)
        self.assertTrue(any(it["base_url"] for it in items))

    def test_awesome_markdown_fixture(self):
        import datetime
        md = self._fixture("free_awesome_zh.md")
        items = self.fs.parse_markdown_catalog(md, datetime.date(2026, 12, 30))
        self.assertEqual(len(items), 20)
        self.assertEqual(self.fs.detect_markdown_style(md), "md-awesome")
        by = {it["name"]: it for it in items}
        self.assertIn("NVIDIA NIM", by)
        nv = by["NVIDIA NIM"]
        self.assertEqual(nv["base_url"], "https://integrate.api.nvidia.com/v1")
        self.assertTrue(nv["models"])
        self.assertTrue(nv["signup"].startswith("https://"))
        self.assertEqual(nv["checked"], "2026-12-29")
        self.assertIn("上下文", nv["quota"])
        self.assertGreaterEqual(len(nv["models"]), 5)
        for it in items:
            for key in ("name", "kind", "base_url", "models", "needs_key", "quota", "notes", "signup", "checked"):
                self.assertIn(key, it)
        self.assertEqual(by["Google Gemini"]["base_url"], "https://generativelanguage.googleapis.com/v1beta")
        self.assertEqual(by["Mistral AI"]["kind"], "limited")  # Credits† 标为限时/额度类

    def test_cybird_markdown_fixture(self):
        import datetime
        md = self._fixture("free_cybird_zh.md")
        items = self.fs.parse_markdown_catalog(md, datetime.date(2026, 12, 30))
        self.assertGreaterEqual(len(items), 15)
        self.assertEqual(self.fs.detect_markdown_style(md), "md-provider")
        by = {it["name"]: it for it in items}
        gem = [v for k, v in by.items() if "Google Gemini" in k][0]
        self.assertEqual(gem["base_url"], "https://generativelanguage.googleapis.com")
        self.assertEqual(gem["checked"], "2026-12-10")
        nv = by.get("NVIDIA NIM") or {}
        self.assertEqual(nv.get("base_url"), "https://integrate.api.nvidia.com/v1")
        self.assertFalse(any("已停止服务" in k for k in by))
        self.assertFalse(any("Pricing" in k for k in by))

    def test_parse_markdown_catalog_unknown_returns_empty(self):
        self.assertEqual(self.fs.parse_markdown_catalog("# 空白页面\n\n没有表格也没有分段"), [])


class TestFreeApiV2(unittest.TestCase):
    """阶段 C：检索接口缓存/并发锁/自动检查节流/overrides/备份恢复。"""

    def setUp(self):
        self.cfg = make_cfg(settings_over={"admin_password": ""})
        self.cfg["free_overrides"] = {}
        self.cfg["free_search_cache"] = {}
        self.patches = inject(self.cfg)
        from backend import store as store_mod
        fake = store_mod.get_store()
        def upd(patch):
            self.cfg["settings"].update(patch)
            return store_mod.sanitize_settings(self.cfg["settings"])
        fake.update_settings = upd
        from fastapi.testclient import TestClient
        from backend import server
        self.server = server
        self.client = TestClient(server.app)

    def tearDown(self):
        self.client.close()
        self.server._FREE_INFLIGHT = False
        release(self.patches)

    def _mock_fetch(self):
        from backend import freesearch, upstream
        async def fake_fetch(client, url, source_type=None, with_commit=False):
            return {
                "ok": True, "kind": "md",
                "items": [{"name": "Groq", "kind": "tier", "base_url": "", "models": [], "needs_key": True,
                           "quota": "新额度 2026-12-30", "notes": "", "signup": "", "checked": "2026-12-30"}],
                "error": "",
                "meta": {"status": 200, "bytes": 100, "parser": "md-provider", "item_count": 1,
                         "latest_checked": "2026-12-30", "via_mirror": False},
            }
        async def fake_client():
            return object()
        return mock.patch.object(freesearch, "fetch_source", fake_fetch), mock.patch.object(upstream, "get_client", fake_client)

    def test_settings_put_v2_and_legacy_paths(self):
        r = self.client.put("/admin/api/settings", json={
            "free_sources_v2": [
                {"type": "github", "name": "我的清单", "url": "https://github.com/o/r/blob/main/README.zh-CN.md"},
                {"type": "web", "url": "ftp://bad.example"},
            ],
            "free_auto_check": False,
        })
        self.assertEqual(r.status_code, 200)
        v2 = self.cfg["settings"]["free_sources_v2"]
        self.assertEqual(len(v2), 1)
        self.assertEqual(v2[0]["type"], "github")
        self.assertEqual(self.cfg["settings"]["free_sources"], ["https://github.com/o/r/blob/main/README.zh-CN.md"])
        self.assertIs(self.cfg["settings"]["free_auto_check"], False)
        # 旧入口：15 个源不再被截断到 10（上限放宽到 20）
        old = [f"https://s{i}.example/list" for i in range(15)]
        r2 = self.client.put("/admin/api/settings", json={"free_sources": old})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(len(self.cfg["settings"]["free_sources_v2"]), 15)

    def test_search_cache_ts_update_candidate_and_import(self):
        p1, p2 = self._mock_fetch()
        with p1, p2:
            r = self.client.post("/admin/api/free/search")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(len(data["sources"]), 4)  # 默认 4 源：2 网页 + 2 GitHub
        self.assertGreaterEqual(data["updatable_count"], 1)
        self.assertIsNotNone(data["merged"][0]["update_candidate"])
        cache = self.cfg["free_search_cache"]
        self.assertGreaterEqual(cache["last_attempt_ts"], cache["manual_last_ts"])
        self.assertEqual(cache["last_success_ts"], cache["last_attempt_ts"])
        # 缓存可秒显
        c = self.client.get("/admin/api/free/cache").json()
        self.assertTrue(c["cached"])
        self.assertTrue(c["merged"])
        # meta 摘要
        m = self.client.get("/admin/api/free/meta").json()
        self.assertGreaterEqual(m["builtin_count"], 20)
        self.assertEqual(m["builtin_checked"], "2026-12-30")
        self.assertGreaterEqual(m["updatable_count"], 1)
        self.assertEqual(len(m["sources"]), 4)
        # 手动检索后自动检查被 24h 节流（不会重复抓）
        cache_before = cache["last_attempt_ts"]
        r_auto = self.client.post("/admin/api/free/auto_check")
        self.assertEqual(r_auto.json().get("skipped"), "fresh")
        self.assertEqual(self.cfg["free_search_cache"]["last_attempt_ts"], cache_before)

    def test_import_updates_builtin_via_overrides(self):
        r = self.client.post("/admin/api/free/import", json={"items": [], "updates": [
            {"id": "free_groq", "quota": "新额度测试", "checked": "2026-12-30", "kind": "tier", "evil": "x"},
            {"id": "not_exist", "quota": "无效"},
        ]})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(len(body["updated"]), 1)
        self.assertNotIn("evil", self.cfg["free_overrides"]["free_groq"])
        lst = self.client.get("/admin/api/free/list").json()
        groq = [e for e in lst if e["id"] == "free_groq"][0]
        self.assertEqual(groq["quota"], "新额度测试")
        self.assertEqual(groq["checked"], "2026-12-30")
        self.assertTrue(groq["overridden"])
        # 重复更新不会产生重复条目
        self.assertEqual(len([e for e in lst if e["id"] == "free_groq"]), 1)
        # 空请求 400
        r0 = self.client.post("/admin/api/free/import", json={"items": [], "updates": []})
        self.assertEqual(r0.status_code, 400)

    def test_restore_keeps_overrides_migrates_legacy_and_clears_cache(self):
        self.cfg["free_search_cache"] = {"ts": 123, "sources": [{"url": "x"}], "merged": []}
        r = self.client.post("/admin/api/restore", json={
            "settings": {"admin_password": "", "free_sources": ["https://x.example/list"]},
            "free_overrides": {"free_groq": {"quota": "恢复的额度", "kind": "tier", "bad_field": "1"}},
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.cfg["free_overrides"], {"free_groq": {"quota": "恢复的额度", "kind": "tier"}})
        self.assertEqual(self.cfg["free_search_cache"], {})
        self.assertEqual(self.cfg["settings"]["free_sources_v2"][0]["url"], "https://x.example/list")
        self.assertEqual(self.cfg["settings"]["free_sources"], ["https://x.example/list"])
        lst = self.client.get("/admin/api/free/list").json()
        self.assertEqual([e for e in lst if e["id"] == "free_groq"][0]["quota"], "恢复的额度")

    def test_inflight_guard_and_auto_check_switch(self):
        self.server._FREE_INFLIGHT = True
        r = self.client.post("/admin/api/free/search")
        self.assertEqual(r.status_code, 409)
        self.assertIn("进行中", r.json()["detail"])
        r2 = self.client.post("/admin/api/free/auto_check")
        self.assertEqual(r2.json().get("busy"), True)
        self.server._FREE_INFLIGHT = False
        # 关闭自动检查开关 → 直接跳过
        self.cfg["settings"]["free_auto_check"] = False
        self.assertEqual(self.client.post("/admin/api/free/auto_check").json().get("skipped"), "disabled")

    def test_sources_test_endpoint_single_source(self):
        from backend import freesearch, upstream
        calls = []
        async def fake_fetch(client, url, source_type=None, with_commit=False):
            calls.append((url, source_type))
            return {"ok": True, "kind": "md", "items": [{"name": "X", "quota": "q"}], "error": "",
                    "meta": {"status": 200, "parser": "md-provider", "item_count": 1, "latest_checked": "2026-12-29"}}
        async def fake_client():
            return object()
        with mock.patch.object(freesearch, "fetch_source", fake_fetch), mock.patch.object(upstream, "get_client", fake_client):
            r = self.client.post("/admin/api/free/sources/test", json={"type": "github", "url": "https://github.com/o/r"})
            bad = self.client.post("/admin/api/free/sources/test", json={"type": "web", "url": "ftp://x"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        self.assertEqual(r.json()["item_count"], 1)
        self.assertEqual(calls[0][1], "github")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.cfg["free_search_cache"], {})  # 检测不写缓存


# ---------------------------------------------------------------- 渠道重排

class TestChannelReorder(unittest.TestCase):
    def setUp(self):
        cfg = make_cfg(settings_over={"admin_password": ""})
        cfg["channels"] = [ch("a", priority=100), ch("b", priority=100), ch("c", priority=100)]
        self.cfg = cfg
        self.patches = inject(cfg)
        from fastapi.testclient import TestClient
        from backend import server
        self.client = TestClient(server.app)

    def tearDown(self):
        self.client.close()
        release(self.patches)

    def test_reorder_rewrites_priority_monotonic(self):
        r = self.client.post("/admin/api/channels/reorder", json={"ordered_ids": ["c", "a", "b"]})
        self.assertEqual(r.status_code, 200)
        pri = {c["id"]: c["priority"] for c in self.cfg["channels"]}
        self.assertEqual(pri, {"c": 1, "a": 2, "b": 3})

    def test_reorder_conflict_returns_409(self):
        r = self.client.post("/admin/api/channels/reorder", json={"ordered_ids": ["c", "a"]})  # 缺 b
        self.assertEqual(r.status_code, 409)


# ---------------------------------------------------------------- 恢复防呆

class TestRestoreGuard(unittest.TestCase):
    def setUp(self):
        cfg = make_cfg(settings_over={"admin_password": ""})
        self.patches = inject(cfg)
        from fastapi.testclient import TestClient
        from backend import server
        self.client = TestClient(server.app)

    def tearDown(self):
        self.client.close()
        release(self.patches)

    def test_restore_rejects_sanitized_keys(self):
        r = self.client.post("/admin/api/restore", json={"channels": [ch("a", key="***")]})
        self.assertEqual(r.status_code, 400)


# ---------------------------------------------------------------- 免费判定 / 请求摘要

class TestIsFreeEntry(unittest.TestCase):
    def setUp(self):
        from backend import upstream
        self.u = upstream

    def test_openrouter_pricing_zero(self):
        m = {"id": "a:free", "pricing": {"prompt": "0", "completion": "0"}}
        self.assertIs(self.u._is_free_entry(m), True)

    def test_pricing_paid(self):
        m = {"id": "gpt", "pricing": {"prompt": "0.001", "completion": "0.002"}}
        self.assertIs(self.u._is_free_entry(m), False)

    def test_no_pricing_unknown(self):
        self.assertIsNone(self.u._is_free_entry({"id": "some-model"}))

    def test_free_in_id(self):
        self.assertIs(self.u._is_free_entry({"id": "x-free-tier"}), True)


class TestSummarize(unittest.TestCase):
    def test_basic(self):
        from backend.server import _summarize_request
        s = _summarize_request({"messages": [{"role": "user", "content": "你好"}]})
        self.assertIn("1 条消息", s)
        self.assertIn("你好", s)

    def test_multimodal_content(self):
        from backend.server import _summarize_request
        s = _summarize_request({"messages": [
            {"role": "user", "content": [{"type": "text", "text": "看这张图"}]},
            {"role": "assistant", "content": "好"},
            {"role": "user", "content": [{"type": "text", "text": "里面有什么"}]},
        ]})
        self.assertIn("里面有什么", s)

    def test_truncated(self):
        from backend.server import _summarize_request
        s = _summarize_request({"messages": [{"role": "user", "content": "长" * 500}]})
        self.assertLessEqual(len(s), 180)


# ---------------------------------------------------------------- Store

class TestStore(unittest.TestCase):
    def setUp(self):
        import importlib
        from backend import store as store_mod
        self.sm = importlib.reload(store_mod)  # 用临时数据目录重新初始化

    def test_settings_defaults_merged(self):
        self.assertIn("onboarded", self.sm.get_store().settings)
        self.assertIn("free_sources", self.sm.get_store().settings)

    def test_timeseries_points(self):
        ts = self.sm.get_store().timeseries(24)
        self.assertEqual(len(ts), 24)

    def test_today_stats(self):
        s = self.sm.get_store().today_stats()
        self.assertIn("total", s)

    def test_timeseries_local_hour_alignment(self):
        import time
        ts = self.sm.get_store().timeseries(24)
        self.assertEqual(len(ts), 24)
        for p in ts:
            lt = time.localtime(p["ts"])
            self.assertEqual(lt.tm_min, 0, "小时桶未对齐本地整点")
            self.assertEqual(lt.tm_sec, 0)

    def test_local_midnight_is_local_zero(self):
        import time
        m = self.sm._local_midnight_epoch()
        lt = time.localtime(m)
        self.assertEqual((lt.tm_hour, lt.tm_min, lt.tm_sec), (0, 0, 0))


class TestCrypto(unittest.TestCase):
    def test_roundtrip_same_machine(self):
        from backend import crypto
        plain = "sk-secret-key-123"
        enc = crypto.protect(plain)
        self.assertTrue(crypto.is_encrypted(enc))
        self.assertNotEqual(enc, plain)
        self.assertEqual(crypto.unprotect(enc), plain)

    def test_plain_passthrough(self):
        from backend import crypto
        self.assertEqual(crypto.unprotect("sk-plain"), "sk-plain")
        self.assertFalse(crypto.is_encrypted("sk-plain"))

    def test_empty(self):
        from backend import crypto
        self.assertEqual(crypto.protect(""), "")


class TestBalanceParse(unittest.TestCase):
    def setUp(self):
        from backend import balance
        self.b = balance

    def test_detect_openrouter(self):
        self.assertEqual(self.b.detect_provider("https://openrouter.ai/api/v1", ""), "openrouter")

    def test_detect_deepseek_by_preset(self):
        self.assertEqual(self.b.detect_provider("http://127.0.0.1:1/v1", "deepseek"), "deepseek")

    def test_detect_siliconflow(self):
        self.assertEqual(self.b.detect_provider("https://api.siliconflow.cn/v1", ""), "siliconflow")

    def test_unsupported(self):
        self.assertIsNone(self.b.detect_provider("https://example.com/v1", "custom"))

    def test_parse_openrouter(self):
        r = self.b._parse_openrouter({"data": {"usage": 1.5, "limit_remaining": 8.5, "is_free_tier": False}})
        self.assertTrue(r["ok"])
        self.assertIn("$8.5", r["text"])

    def test_parse_deepseek(self):
        r = self.b._parse_deepseek({"balance_infos": [{"currency": "CNY", "total_balance": "28.66"}]})
        self.assertTrue(r["ok"])
        self.assertIn("28.66", r["text"])

    def test_parse_siliconflow(self):
        r = self.b._parse_siliconflow({"data": {"balance": "8.88", "totalBalance": "108.88"}})
        self.assertTrue(r["ok"])
        self.assertIn("8.88", r["text"])


class TestKeySequence(unittest.TestCase):
    def test_sequence_rotation(self):
        # 直接验证 server 层轮换助手
        import os, tempfile
        os.environ.setdefault("ZHUANJIA_DATA_DIR", tempfile.mkdtemp(prefix="sr_ks_"))
        from backend import server, store as store_mod
        ch = {"id": "c9", "api_key": "dpapi:fake", "api_keys": ["dpapi:fake1", "dpapi:fake2"]}
        fake = type("F", (), {})
        fake.config = {"channels": []}
        fake.settings = {}
        fake.channel_keys = lambda c: ["k1", "k2"]  # 解密结果
        p1 = mock.patch.object(store_mod, "store", fake)
        p2 = mock.patch.object(store_mod, "get_store", lambda: fake)
        p1.start(); p2.start()
        try:
            seq = server._channel_key_sequence(fake, ch)
            self.assertEqual(len(seq), 2)
            nxt = server._channel_key_sequence(fake, ch)  # 无成功标记时序列稳定
            self.assertEqual(seq, nxt)
            server._mark_key_success(fake, ch, seq[1])  # 成功第 2 把 → 下次从它开始
            seq2 = server._channel_key_sequence(fake, ch)
            self.assertEqual(seq2[0], seq[1])
        finally:
            p1.stop(); p2.stop()


class TestHardening(unittest.TestCase):
    """阶段 6 P1：F1 配置校验 / F2 CORS 收窄 / F3 并发锁。"""

    def setUp(self):
        self.cfg = make_cfg(settings_over={"admin_password": ""})
        self.patches = inject(self.cfg)
        from backend import store as store_mod
        fake = store_mod.get_store()
        fake.update_settings = lambda patch: self.cfg["settings"].update(patch) or []
        fake.save = lambda: None
        from fastapi.testclient import TestClient
        from backend import server
        self.client = TestClient(server.app)

    def tearDown(self):
        self.client.close()
        release(self.patches)

    def test_sanitize_settings_fixes_illegal_values(self):
        from backend import store as store_mod
        s = {
            "port": "abc", "host": "", "default_strategy": "magic", "timeout_seconds": -1,
            "connect_timeout": "x", "cooldown_failures": 0, "cooldown_seconds": 99999,
            "auth_required": "yes", "admin_password": 123, "free_sources": "not-a-list",
            "autostart": False, "tray_on_close": False, "onboarded": False,
        }
        warns = store_mod.sanitize_settings(s)
        self.assertEqual(s["port"], store_mod.DEFAULT_SETTINGS["port"])
        self.assertEqual(s["host"], "127.0.0.1")
        self.assertEqual(s["default_strategy"], "priority")
        self.assertEqual(s["timeout_seconds"], 120)
        self.assertEqual(s["cooldown_failures"], 3)
        self.assertEqual(s["cooldown_seconds"], 60)
        self.assertIs(s["auth_required"], True)
        self.assertEqual(s["admin_password"], "")
        self.assertIsInstance(s["free_sources"], list)
        self.assertGreaterEqual(len(warns), 8)

    def test_sanitize_settings_keeps_valid_and_coerces_port(self):
        from backend import store as store_mod
        s = {"port": "20129", "host": "0.0.0.0", "default_strategy": "quota_aware",
             "timeout_seconds": 60, "connect_timeout": 5, "cooldown_failures": 3,
             "cooldown_seconds": 30, "auth_required": True, "admin_password": "",
             "free_sources": [], "autostart": False, "tray_on_close": False, "onboarded": True}
        warns = store_mod.sanitize_settings(s)
        self.assertEqual(s["port"], 20129)
        self.assertEqual(warns, [])

    def test_channel_sanitize_tolerates_dirty_numbers(self):
        from backend.server import _channel_sanitize
        c = _channel_sanitize({"name": "x", "base_url": "http://x/v1", "models": ["m"],
                               "priority": "abc", "weight": None, "timeout": "NaN"})
        self.assertEqual(c["priority"], 100)
        self.assertEqual(c["weight"], 1)
        self.assertIsNone(c["timeout"])

    def test_settings_put_rejects_bad_numbers(self):
        r = self.client.put("/admin/api/settings", json={"timeout_seconds": "abc"})
        self.assertEqual(r.status_code, 400)
        r = self.client.put("/admin/api/settings", json={"port": "abc"})
        self.assertEqual(r.status_code, 400)
        r = self.client.put("/admin/api/settings", json={"timeout_seconds": 60})
        self.assertEqual(r.status_code, 200)

    def test_cors_rejects_external_origin_and_allows_loopback(self):
        evil = {"Origin": "http://evil.example", "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "content-type,x-admin-token"}
        r = self.client.options("/admin/api/settings", headers=evil)
        self.assertNotEqual(r.headers.get("access-control-allow-origin"), "http://evil.example")
        ok = {"Origin": "http://127.0.0.1:20128", "Access-Control-Request-Method": "PUT",
              "Access-Control-Request-Headers": "content-type,x-admin-token"}
        r2 = self.client.options("/admin/api/settings", headers=ok)
        self.assertEqual(r2.headers.get("access-control-allow-origin"), "http://127.0.0.1:20128")
        # 普通跨域读取：外部 Origin 响应不带 ACAO
        r3 = self.client.get("/health", headers={"Origin": "http://evil.example"})
        self.assertIsNone(r3.headers.get("access-control-allow-origin"))

    def test_round_robin_counter_thread_safe(self):
        from backend import router_engine as re_mod
        cfg = make_cfg([ch("a", "A"), ch("b", "B")], settings_over={"default_strategy": "round_robin"})
        p = inject(cfg)
        try:
            re_mod.breaker = re_mod.CircuitBreaker()
            re_mod._order_by_strategy._rr = 0
            firsts = []
            import threading

            def worker():
                for _ in range(50):
                    got = re_mod.candidates_for("m1")
                    firsts.append(got[0][0]["id"])

            ts = [threading.Thread(target=worker) for _ in range(8)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual(len(firsts), 400)
            self.assertEqual(firsts.count("a"), 200)  # 严格轮转：各半
            self.assertEqual(firsts.count("b"), 200)
        finally:
            release(p)


class TestLatencyStrategy(unittest.TestCase):
    """阶段 5 D3：latency 策略按最近延迟 EMA 排序（未测过的按中性先验 1500ms）。"""

    def setUp(self):
        self.channels = [
            ch("a", "A", models=("m",), priority=1),
            ch("b", "B", models=("m",), priority=2),
            ch("c", "C", models=("m",), priority=3),
        ]
        self.patches = inject(make_cfg(self.channels, settings_over={"default_strategy": "latency"}))
        from backend import router_engine
        self.re = router_engine
        self.re.breaker = self.re.CircuitBreaker()
        self.re.latency.reset()

    def tearDown(self):
        self.re.latency.reset()
        release(self.patches)

    def test_unknown_latency_keeps_priority(self):
        got = [c["id"] for c, _ in self.re.candidates_for("m")]
        self.assertEqual(got, ["a", "b", "c"])

    def test_fastest_channel_first_and_slow_last(self):
        self.re.latency.record("a", 5000)
        self.re.latency.record("b", 200)
        got = [c["id"] for c, _ in self.re.candidates_for("m")]
        self.assertEqual(got, ["b", "c", "a"])  # b=200 < c=1500(先验) < a=5000

    def test_ema_smooths(self):
        self.re.latency.record("a", 1000)
        self.re.latency.record("a", 2000)
        self.assertAlmostEqual(self.re.latency.get("a"), 1300.0)  # 1000*0.7 + 2000*0.3
        self.assertIsNone(self.re.latency.get("nope"))


class _FakeStreamResp:
    """流式竞速测试用：最小 httpx 流响应替身（headers / aiter_bytes / aclose）。"""

    def __init__(self, chunks, headers=None):
        self._chunks = chunks
        self.headers = headers or {}
        self.status_code = 200

    async def aiter_bytes(self):
        for c in self._chunks:
            yield c

    async def aclose(self):
        pass


class TestRaceStrategy(unittest.TestCase):
    """阶段 5 D3：race 策略并发竞速——先成功者胜出；流式先建立者胜出。"""

    def setUp(self):
        self.cfg = make_cfg(settings_over={"admin_password": "", "auth_required": False,
                                           "default_strategy": "race"})
        self.cfg["channels"] = [
            ch("a", "Slow", models=("m",), priority=1),
            ch("b", "Fast", models=("m",), priority=2),
        ]
        self.patches = inject(self.cfg)
        from backend import store as store_mod
        fake = store_mod.get_store()
        fake.save = lambda: None
        fake.channel_keys = lambda c: [c.get("api_key")] if c.get("api_key") else []
        fake.log_request = lambda **kw: None
        from fastapi.testclient import TestClient
        from backend import server, router_engine
        self.server = server
        router_engine.breaker = router_engine.CircuitBreaker()
        router_engine.latency.reset()
        self.client = TestClient(server.app)

    def tearDown(self):
        self.client.close()
        release(self.patches)

    def test_race_nonstream_fast_wins(self):
        from backend import upstream
        import asyncio as aio

        async def fake_chat_once(ch, payload):
            if ch["name"] == "Slow":
                await aio.sleep(0.3)
                return ({"choices": [{"message": {"content": "slow"}}], "usage": {}}, 300, {})
            await aio.sleep(0.01)
            return ({"choices": [{"message": {"content": "fast"}}], "usage": {"total_tokens": 3}}, 10, {})

        with mock.patch.object(upstream, "chat_once", side_effect=fake_chat_once):
            r = self.client.post("/v1/chat/completions",
                                 json={"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("X-Route-Channel"), "Fast")
        self.assertEqual(r.json()["choices"][0]["message"]["content"], "fast")

    def test_race_nonstream_first_fails_second_wins(self):
        from backend import upstream

        async def fake_chat_once(ch, payload):
            if ch["name"] == "Slow":
                raise upstream.UpstreamError("[Slow] HTTP 500: boom", status_code=500)
            return ({"choices": [{"message": {"content": "fast"}}], "usage": {}}, 10, {})

        with mock.patch.object(upstream, "chat_once", side_effect=fake_chat_once):
            r = self.client.post("/v1/chat/completions",
                                 json={"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("X-Route-Channel"), "Fast")

    def test_race_nonstream_all_fail(self):
        from backend import upstream

        async def fake_chat_once(ch, payload):
            raise upstream.UpstreamError(f"[{ch['name']}] HTTP 500: boom", status_code=500)

        with mock.patch.object(upstream, "chat_once", side_effect=fake_chat_once):
            r = self.client.post("/v1/chat/completions",
                                 json={"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        self.assertGreaterEqual(r.status_code, 500)

    def test_race_stream_first_opened_wins(self):
        from backend import upstream
        import asyncio as aio

        async def fake_stream(ch, payload):
            if ch["name"] == "Slow":
                await aio.sleep(0.3)
                return _FakeStreamResp([b'data: {"choices":[{"delta":{"content":"slow"}}]}\n\n', b"data: [DONE]\n\n"])
            await aio.sleep(0.01)
            return _FakeStreamResp([b'data: {"choices":[{"delta":{"content":"fast"}}]}\n\n', b"data: [DONE]\n\n"])

        with mock.patch.object(upstream, "chat_stream", side_effect=fake_stream):
            with self.client.stream("POST", "/v1/chat/completions",
                                    json={"model": "m", "stream": True,
                                          "messages": [{"role": "user", "content": "hi"}]}) as r:
                self.assertEqual(r.status_code, 200)
                body = "".join(r.iter_text())
        self.assertIn("fast", body)
        self.assertNotIn("slow", body)

    def test_priority_stream_fallback_still_works(self):
        # 回归：非竞速（priority）流式：A 500 → 降级 B（重构 _relay_stream 后行为不变）
        self.cfg["settings"]["default_strategy"] = "priority"
        from backend import upstream

        async def fake_stream(ch, payload):
            if ch["name"] == "Slow":
                raise upstream.UpstreamError("[Slow] HTTP 500: boom", status_code=500)
            return _FakeStreamResp([b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n', b"data: [DONE]\n\n"])

        with mock.patch.object(upstream, "chat_stream", side_effect=fake_stream):
            with self.client.stream("POST", "/v1/chat/completions",
                                    json={"model": "m", "stream": True,
                                          "messages": [{"role": "user", "content": "hi"}]}) as r:
                body = "".join(r.iter_text())
        self.assertIn("Fast", body)  # 胜出渠道的 SSE 注释行
        self.assertIn("ok", body)


class TestQuotaAwareRouting(unittest.TestCase):
    """阶段 5 D1b：quota_aware 按剩余额度排序；免费耗尽渠道被跳过（绝不转付费）。"""

    def setUp(self):
        self.channels = [
            ch("c1", "A", models=("m",), priority=10),
            ch("c2", "B", models=("m",), priority=20),
            ch("c3", "C", models=("m",), priority=30),
        ]
        now = time.time()
        self.channels[0]["quota"] = {"quota_type": "free_tier", "remaining": 500, "quota_unit": "tokens", "last_updated": now}
        self.channels[1]["quota"] = {"quota_type": "free_tier", "remaining": 8000, "quota_unit": "tokens", "last_updated": now}
        self.channels[2]["quota"] = {"quota_type": "free_tier", "remaining": 0, "quota_unit": "tokens", "last_updated": now}
        cfg = make_cfg(self.channels, settings_over={"default_strategy": "quota_aware"})
        self.patches = inject(cfg)
        from backend import router_engine
        self.re = router_engine
        self.re.breaker = self.re.CircuitBreaker()

    def tearDown(self):
        release(self.patches)

    def test_quota_aware_orders_by_remaining_and_skips_exhausted(self):
        usable, skipped = self.re.candidates_for_detail("m")
        self.assertEqual([c["id"] for c, _ in usable], ["c2", "c1"])
        self.assertEqual([s["channel_id"] for s in skipped], ["c3"])

    def test_unknown_quota_keeps_priority_in_middle(self):
        # c2 额度过期（未知）→ 已知剩余的 c1 排前面，未知的 c2 排中间
        self.channels[1]["quota"]["last_updated"] = 0
        usable, _ = self.re.candidates_for_detail("m")
        self.assertEqual([c["id"] for c, _ in usable], ["c1", "c2"])

    def test_all_exhausted_returns_empty_not_paid(self):
        for c in self.channels[:2]:
            c["quota"]["free_exhausted"] = True
        usable, skipped = self.re.candidates_for_detail("m")
        self.assertEqual(usable, [])
        self.assertEqual(len(skipped), 3)

    def test_paid_channel_never_skipped(self):
        self.channels[2]["quota"]["quota_type"] = "paid"
        usable, _ = self.re.candidates_for_detail("m")
        self.assertIn("c3", [c["id"] for c, _ in usable])


class TestStrategyValidation(unittest.TestCase):
    """阶段 5 D1b：default_strategy 只接受白名单内的策略名。"""

    def setUp(self):
        self.cfg = make_cfg(settings_over={"admin_password": ""})
        self.patches = inject(self.cfg)
        from backend import store as store_mod
        fake = store_mod.get_store()
        fake.update_settings = lambda patch: self.cfg["settings"].update(patch)
        fake.save = lambda: None
        from fastapi.testclient import TestClient
        from backend import server
        self.client = TestClient(server.app)

    def tearDown(self):
        self.client.close()
        release(self.patches)

    def test_accepts_quota_aware(self):
        r = self.client.put("/admin/api/settings", json={"default_strategy": "quota_aware"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.cfg["settings"]["default_strategy"], "quota_aware")

    def test_rejects_unknown_strategy(self):
        r = self.client.put("/admin/api/settings", json={"default_strategy": "magic"})
        self.assertEqual(r.status_code, 400)


class TestFreeExhaustedRouting(unittest.TestCase):
    """阶段 5 D2b：免费额度用尽 → 标记并降级到下一免费候选；全耗尽 → 明确报错，绝不转付费。"""

    def setUp(self):
        self.cfg = make_cfg(settings_over={"admin_password": "", "auth_required": False})
        now = time.time()
        self.cfg["channels"] = [
            {**ch("a", "FreeA", models=("m",), priority=1),
             "quota": {"quota_type": "free_tier", "remaining": 100, "quota_unit": "tokens", "last_updated": now}},
            {**ch("b", "FreeB", models=("m",), priority=2),
             "quota": {"quota_type": "free_tier", "remaining": 100, "quota_unit": "tokens", "last_updated": now}},
        ]
        self.patches = inject(self.cfg)
        from backend import store as store_mod
        fake = store_mod.get_store()
        fake.saved = 0
        fake.save = lambda: setattr(fake, "saved", fake.saved + 1)
        fake.channel_keys = lambda c: [c.get("api_key")] if c.get("api_key") else []
        fake.log_request = lambda **kw: None
        from fastapi.testclient import TestClient
        from backend import server, router_engine
        self.server = server
        router_engine.breaker = router_engine.CircuitBreaker()
        self.client = TestClient(server.app)

    def tearDown(self):
        self.client.close()
        release(self.patches)

    def test_detect_exhausted_error_semantics(self):
        from backend import quota as qm
        d = qm.detect_exhausted_error
        self.assertTrue(d(402, "Payment Required"))
        self.assertTrue(d(429, "You exceeded your current quota, please check your plan"))
        self.assertTrue(d(429, "额度已用尽，请充值"))
        # 普通限流（含 gateway 拼接的提示文字）不算耗尽
        self.assertFalse(d(429, "Rate limit exceeded, retry in 20s（提示：触发限流/额度用尽，稍后重试或检查免费额度余量）"))
        # Key 无效的 403 提示里带「欠费」字样，也不能误判
        self.assertFalse(d(403, "Invalid API key（提示：API Key 无效或未授权 —— 是否已过期或欠费）"))
        self.assertFalse(d(401, "invalid api key"))

    def test_exhausted_429_marks_and_falls_back_to_next_free(self):
        from backend import upstream
        calls = []

        async def fake_chat_once(ch, payload):
            calls.append(ch["name"])
            if ch["name"] == "FreeA":
                raise upstream.UpstreamError(
                    "[FreeA] HTTP 429: You exceeded your current quota（提示：触发限流/额度用尽，稍后重试或检查免费额度余量）",
                    status_code=429)
            return ({"choices": [{"message": {"content": "hi"}}],
                     "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}}, 12, {})

        with mock.patch.object(upstream, "chat_once", side_effect=fake_chat_once):
            r = self.client.post("/v1/chat/completions",
                                 json={"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("X-Route-Channel"), "FreeB")
        self.assertEqual(calls, ["FreeA", "FreeB"])
        self.assertTrue(self.cfg["channels"][0]["quota"]["free_exhausted"])
        # 第二次请求：FreeA 直接跳过（不再打上游），FreeB 按 usage 实扣
        calls.clear()
        with mock.patch.object(upstream, "chat_once", side_effect=fake_chat_once):
            r2 = self.client.post("/v1/chat/completions",
                                  json={"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(calls, ["FreeB"])
        self.assertEqual(self.cfg["channels"][1]["quota"]["remaining"], 90.0)  # 两次成功各扣 5 tokens

    def test_all_exhausted_returns_429_without_calling_upstream(self):
        self.cfg["channels"][0]["quota"]["free_exhausted"] = True
        self.cfg["channels"][1]["quota"]["remaining"] = 0
        from backend import upstream
        calls = []

        async def boom(ch, payload):
            calls.append(1)
            return ({}, 1, {})

        with mock.patch.object(upstream, "chat_once", side_effect=boom):
            r = self.client.post("/v1/chat/completions",
                                 json={"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(calls, [])  # 一个上游都没打：不会静默改用付费
        self.assertIn("免费", r.text)


class TestQuotaLedger(unittest.TestCase):
    """阶段 5 D2a：额度账本（响应后实扣 / L1 响应头解析 / 并发锁）。"""

    def setUp(self):
        from backend import quota
        self.q = quota

    def test_parse_reset_formats(self):
        now = 1_700_000_000.0
        self.assertAlmostEqual(self.q.parse_reset("58s", now), now + 58)
        self.assertAlmostEqual(self.q.parse_reset("1m30s", now), now + 90)
        self.assertAlmostEqual(self.q.parse_reset("500ms", now), now + 0.5)
        self.assertAlmostEqual(self.q.parse_reset("1767100000", now), 1_767_100_000.0)
        self.assertAlmostEqual(self.q.parse_reset("1767100000000", now), 1_767_100_000.0)
        self.assertAlmostEqual(self.q.parse_reset("60", now), now + 60)
        self.assertIsNone(self.q.parse_reset("", now))
        self.assertIsNone(self.q.parse_reset("soon", now))

    def test_parse_rate_headers_case_insensitive(self):
        now = 1_700_000_000.0
        h = {"X-RateLimit-Remaining-Requests": "7", "X-RateLimit-Reset": "58s",
             "x-ratelimit-remaining-tokens": "4200"}
        p = self.q.parse_rate_headers(h, now)
        self.assertEqual(p["remaining_requests"], 7)
        self.assertEqual(p["remaining_tokens"], 4200)
        self.assertAlmostEqual(p["reset_at"], now + 58)
        self.assertEqual(self.q.parse_rate_headers({"content-type": "application/json"}, now), {})

    def test_apply_headers_prefers_configured_unit(self):
        now = time.time()
        ch = {"id": "a", "quota": {"quota_type": "free_tier", "quota_unit": "tokens", "remaining": 1000,
                                   "last_updated": now}}
        upd = self.q.apply_headers(ch, {"x-ratelimit-remaining-requests": "9",
                                        "x-ratelimit-remaining-tokens": "800"}, now)
        self.assertEqual(upd["remaining"], 800)
        self.assertEqual(ch["quota"]["quota_unit"], "tokens")
        # 只有 requests 头且本地剩余未知 → 采用 requests 口径
        ch2 = {"id": "b", "quota": {"quota_type": "free_tier", "quota_unit": "tokens"}}
        self.q.apply_headers(ch2, {"x-ratelimit-remaining-requests": "5"}, now)
        self.assertEqual(ch2["quota"]["quota_unit"], "requests")
        self.assertEqual(ch2["quota"]["remaining"], 5.0)

    def test_apply_headers_zero_marks_free_exhausted(self):
        ch = {"id": "a", "quota": {"quota_type": "free_tier", "quota_unit": "requests", "remaining": 3,
                                   "last_updated": time.time()}}
        self.q.apply_headers(ch, {"x-ratelimit-remaining-requests": "0"})
        self.assertTrue(ch["quota"]["free_exhausted"])

    def test_record_usage_tokens_and_requests(self):
        now = time.time()
        ch = {"id": "a", "quota": {"quota_type": "free_tier", "quota_unit": "tokens", "remaining": 1000,
                                   "last_updated": now}}
        self.assertTrue(self.q.record_usage(ch, total_tokens=300, now=now))
        self.assertEqual(ch["quota"]["remaining"], 700.0)
        ch2 = {"id": "b", "quota": {"quota_type": "free_tier", "quota_unit": "requests", "remaining": 2,
                                    "last_updated": now}}
        self.q.record_usage(ch2, total_tokens=999, requests=1, now=now)
        self.assertEqual(ch2["quota"]["remaining"], 1.0)
        self.q.record_usage(ch2, requests=1, now=now)
        self.assertEqual(ch2["quota"]["remaining"], 0.0)
        self.assertTrue(ch2["quota"]["free_exhausted"])
        # 未知剩余不扣减、不报错
        ch3 = {"id": "c", "quota": {"quota_type": "free_tier"}}
        self.assertFalse(self.q.record_usage(ch3, total_tokens=10, now=now))

    def test_concurrent_usage_no_lost_update(self):
        import threading
        now = time.time()
        ch = {"id": "a", "quota": {"quota_type": "free_tier", "quota_unit": "requests", "remaining": 1000,
                                   "last_updated": now}}

        def worker():
            for _ in range(100):
                self.q.record_usage(ch, requests=1, now=now)

        ts = [threading.Thread(target=worker) for _ in range(10)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(ch["quota"]["remaining"], 0.0)  # 1000 次并发扣减，无丢失

    def test_settle_header_wins_over_usage_double_count(self):
        from backend.server import _quota_settle
        now = time.time()
        cfg = make_cfg()
        fake = FakeStore(cfg)
        saves = []
        fake.save = lambda: saves.append(1)
        ch = {"id": "a", "name": "A", "quota": {"quota_type": "free_tier", "quota_unit": "tokens",
                                                 "remaining": 1000, "last_updated": now}}
        _quota_settle(fake, ch, {"x-ratelimit-remaining-tokens": "900"}, {"total_tokens": 50})
        self.assertEqual(ch["quota"]["remaining"], 900.0)  # 响应头为准，不再重复扣 50
        self.assertEqual(len(saves), 1)
        _quota_settle(fake, ch, {}, {"total_tokens": 50})
        self.assertEqual(ch["quota"]["remaining"], 850.0)  # 无响应头 → 按 usage 实扣
        self.assertEqual(len(saves), 2)


class TestChannelQuotaUpdate(unittest.TestCase):
    """阶段 5：渠道编辑不丢账本字段；手填新的剩余额度后解除「已耗尽」。"""

    def setUp(self):
        self.cfg = make_cfg(settings_over={"admin_password": ""})
        self.cfg["channels"] = [{
            **ch("a", "A"),
            "quota": {"quota_type": "free_tier", "remaining": 0, "quota_unit": "tokens",
                      "free_exhausted": True, "last_updated": 123.0},
        }]
        self.patches = inject(self.cfg)
        from backend import store as store_mod
        fake = store_mod.get_store()
        fake.save = lambda: None
        from fastapi.testclient import TestClient
        from backend import server
        self.client = TestClient(server.app)

    def tearDown(self):
        self.client.close()
        release(self.patches)

    def test_priority_edit_keeps_quota_and_exhausted(self):
        r = self.client.put("/admin/api/channels/a", json={"priority": 5})
        self.assertEqual(r.status_code, 200)
        q = self.cfg["channels"][0]["quota"]
        self.assertEqual(q["quota_type"], "free_tier")
        self.assertTrue(q["free_exhausted"])

    def test_new_remaining_clears_exhausted(self):
        r = self.client.put("/admin/api/channels/a", json={
            "quota": {"quota_type": "free_tier", "remaining": 5000, "quota_unit": "tokens", "reset_cycle": "daily"}})
        self.assertEqual(r.status_code, 200)
        q = self.cfg["channels"][0]["quota"]
        self.assertEqual(q["remaining"], 5000.0)
        self.assertFalse(q["free_exhausted"])
        self.assertGreater(q["last_updated"], 123.0)

    def test_balance_parsers_expose_numeric_remaining(self):
        from backend import balance as b
        r = b._parse_openrouter({"data": {"usage": 1.5, "limit_remaining": 8.5, "is_free_tier": True}})
        self.assertEqual((r["remaining"], r["unit"]), (8.5, "usd"))
        r2 = b._parse_deepseek({"balance_infos": [{"currency": "CNY", "total_balance": "28.66"}]})
        self.assertEqual((r2["remaining"], r2["unit"]), (28.66, "cny"))
        r3 = b._parse_siliconflow({"data": {"balance": "8.88", "totalBalance": "108.88"}})
        self.assertEqual((r3["remaining"], r3["unit"]), (8.88, "cny"))


class TestQuotaModel(unittest.TestCase):
    """阶段 5 D1a：quota 字段归一化 + 渠道配置保留 + 面板状态文案。"""

    def setUp(self):
        from backend import quota
        self.q = quota

    def test_normalize_defaults_and_illegal(self):
        q = self.q.normalize({"quota_type": "bogus", "quota_unit": "x", "reset_cycle": "weekly",
                              "remaining": "-5", "rpm_limit": "abc"})
        self.assertEqual(q["quota_type"], "paid")
        self.assertEqual(q["quota_unit"], "tokens")
        self.assertEqual(q["reset_cycle"], "none")
        self.assertEqual(q["remaining"], 0.0)  # 负数夹到 0
        self.assertEqual(q["rpm_limit"], 0)
        self.assertEqual(q["free_exhausted"], False)

    def test_normalize_keeps_valid(self):
        q = self.q.normalize({"quota_type": "free_tier", "remaining": "5000", "quota_unit": "requests",
                              "reset_cycle": "daily", "rpm_limit": "60", "tpm_limit": "1000"})
        self.assertEqual(q["remaining"], 5000.0)
        self.assertEqual(q["rpm_limit"], 60)
        self.assertEqual(q["tpm_limit"], 1000)
        self.assertEqual(q["reset_cycle"], "daily")

    def test_sanitize_keeps_quota(self):
        from backend.server import _channel_sanitize
        c = _channel_sanitize({"name": "x", "base_url": "http://x/v1", "models": ["m"],
                               "quota": {"quota_type": "free_tier", "remaining": 100}})
        self.assertEqual(c["quota"]["quota_type"], "free_tier")
        self.assertEqual(c["quota"]["remaining"], 100.0)

    def test_state_text_paid_and_free(self):
        paid = {"id": "a", "quota": {"quota_type": "paid"}}
        self.assertEqual(self.q.state(paid)["text"], "付费/不限额")
        free = {"id": "b", "quota": {"quota_type": "free_tier", "remaining": 2000, "quota_unit": "tokens",
                                     "reset_cycle": "daily", "last_updated": 0}}
        st = self.q.state(free, now=1_000_000.0)
        self.assertIn("剩余 2,000 tokens", st["text"])
        self.assertIn("每日重置", st["text"])
        self.assertTrue(st["stale"])  # last_updated=0 → 过期


class LauncherPathTests(unittest.TestCase):
    """launcher._find_main_exe 需匹配构建产物真实布局（onedir 在 Program/ZhuanJia/ 下）。"""

    def _touch(self, *parts):
        p = os.path.join(self.tmp, *parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"stub")
        return p

    def setUp(self):
        import tempfile
        self._td = tempfile.TemporaryDirectory()
        self.tmp = self._td.name

    def tearDown(self):
        self._td.cleanup()

    def test_standard_onedir_layout(self):
        import launcher
        exe = self._touch("Program", "ZhuanJia", "ZhuanJia.exe")
        self.assertEqual(os.path.normcase(launcher._find_main_exe(self.tmp)), os.path.normcase(exe))

    def test_legacy_flat_paths(self):
        import launcher
        exe = self._touch("Program", "ZhuanJia.exe")
        self.assertEqual(os.path.normcase(launcher._find_main_exe(self.tmp)), os.path.normcase(exe))
        os.remove(exe)
        exe2 = self._touch("ZhuanJia.exe")
        self.assertEqual(os.path.normcase(launcher._find_main_exe(self.tmp)), os.path.normcase(exe2))

    def test_missing_returns_none(self):
        import launcher
        self.assertIsNone(launcher._find_main_exe(self.tmp))

    def test_error_box_uses_user32_and_never_raises(self):
        import types
        import launcher
        calls = []
        fake = types.SimpleNamespace(windll=types.SimpleNamespace(
            user32=types.SimpleNamespace(MessageBoxW=lambda *a: calls.append(a) or 1)))
        old = sys.modules.get("ctypes")
        sys.modules["ctypes"] = fake
        try:
            if sys.platform == "win32":
                launcher._error_box("单元测试文本", "标题")
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][1], "单元测试文本")
            # ctypes 损坏时也不能抛异常
            sys.modules["ctypes"] = object()
            launcher._error_box("再测一次")
        finally:
            if old is not None:
                sys.modules["ctypes"] = old
            else:
                sys.modules.pop("ctypes", None)


class SingleInstanceTests(unittest.TestCase):
    """D1：Windows 命名互斥体单实例锁（同数据目录第二次返回 False；不同目录互不影响）。"""

    @unittest.skipUnless(sys.platform == "win32", "仅 Windows 命名互斥体")
    def test_second_instance_detected(self):
        import ctypes
        import uuid
        from backend.main import acquire_single_instance
        d1 = os.path.join(tempfile.gettempdir(), "zj_mutex_test_" + uuid.uuid4().hex)
        d2 = d1 + "_other"
        ok1, h1 = acquire_single_instance(d1)
        try:
            self.assertTrue(ok1)
            ok2, _h2 = acquire_single_instance(d1)
            self.assertFalse(ok2)
            ok3, h3 = acquire_single_instance(d2)
            self.assertTrue(ok3)
            if h3:
                ctypes.windll.kernel32.CloseHandle(h3)
        finally:
            if h1:
                ctypes.windll.kernel32.CloseHandle(h1)
        # 释放后应能再次获取
        ok4, h4 = acquire_single_instance(d1)
        self.assertTrue(ok4)
        if h4:
            ctypes.windll.kernel32.CloseHandle(h4)


class WindowGeometryTests(unittest.TestCase):
    """主窗口几何解析/夹取（纯函数，不依赖真实 GUI）。"""

    def test_parse_valid(self):
        from backend.window import parse_geometry
        self.assertEqual(parse_geometry("520x560+100+80"), (520, 560, 100, 80))
        self.assertEqual(parse_geometry(" 800x600-20-5 "), (800, 600, -20, -5))

    def test_parse_invalid(self):
        from backend.window import parse_geometry
        for bad in ("", None, "abc", "12x12+0+0", "520x560", "520x560+1+2+3", 123):
            self.assertIsNone(parse_geometry(bad))

    def test_format_roundtrip(self):
        from backend.window import format_geometry, parse_geometry
        g = (640, 520, 12, 34)
        self.assertEqual(parse_geometry(format_geometry(*g)), g)

    def test_clamp_min_size_and_offscreen(self):
        from backend.window import clamp_geometry, MIN_W, MIN_H
        # 比最小尺寸还小 → 抬到最小尺寸
        w, h, x, y = clamp_geometry(100, 100, 50, 50, 1920, 1080)
        self.assertEqual((w, h), (MIN_W, MIN_H))
        # 窗口跑到屏幕右下角外 → 拉回保证标题栏可见
        w, h, x, y = clamp_geometry(600, 600, 5000, 4000, 1920, 1080)
        self.assertLessEqual(x, 1920 - 80)
        self.assertLessEqual(y, 1080 - 30)
        # 左侧/上方为负坐标时至少露出 80px 宽标题栏
        w, h, x, y = clamp_geometry(600, 600, -9999, -9999, 1920, 1080)
        self.assertEqual(x, -(600 - 80))
        self.assertEqual(y, 0)

    def test_centered_geometry_on_screen(self):
        from backend.window import centered_geometry
        w, h, x, y = centered_geometry(520, 560, 1920, 1080)
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
        self.assertLess(x + w, 1920)
        self.assertLess(y + h, 1080)

    def test_settings_sanitize_window_geometry(self):
        from backend.store import sanitize_settings, DEFAULT_SETTINGS
        s = dict(DEFAULT_SETTINGS)
        s["window_geometry"] = "520x560+100+80"
        sanitize_settings(s)
        self.assertEqual(s["window_geometry"], "520x560+100+80")
        s["window_geometry"] = "garbage!"
        sanitize_settings(s)
        self.assertEqual(s["window_geometry"], "")


class TestStartMinimizedAndTray(unittest.TestCase):
    """v1.2.1：start_minimized 设置项 + 托盘非阻塞启动/通知暂存。"""

    def test_start_minimized_default_silent_and_validated(self):
        from backend import store as store_mod
        self.assertIs(store_mod.DEFAULT_SETTINGS["start_minimized"], False)
        # 旧配置缺该键：静默补默认 False，不产生告警
        s = {"port": 20128, "host": "127.0.0.1", "default_strategy": "priority",
             "timeout_seconds": 120, "connect_timeout": 10, "cooldown_failures": 3,
             "cooldown_seconds": 60, "auth_required": True, "admin_password": "",
             "free_sources": [], "autostart": False, "tray_on_close": False, "onboarded": True}
        warns = store_mod.sanitize_settings(s)
        self.assertEqual(warns, [])
        self.assertIs(s["start_minimized"], False)
        # 非法类型 → 告警并回落 False
        s["start_minimized"] = "yes"
        warns = store_mod.sanitize_settings(s)
        self.assertIs(s["start_minimized"], False)
        self.assertTrue(any("start_minimized" in w for w in warns))
        # 合法 True 保留且不告警
        s["start_minimized"] = True
        self.assertEqual(store_mod.sanitize_settings(s), [])
        self.assertIs(s["start_minimized"], True)

    def test_settings_put_start_minimized(self):
        cfg = make_cfg(settings_over={"admin_password": ""})
        patches = inject(cfg)
        from backend import store as store_mod
        fake = store_mod.get_store()
        fake.update_settings = lambda patch: cfg["settings"].update(patch) or []
        from fastapi.testclient import TestClient
        from backend import server
        client = TestClient(server.app)
        try:
            r = client.put("/admin/api/settings", json={"start_minimized": True})
            self.assertEqual(r.status_code, 200)
            self.assertIs(cfg["settings"]["start_minimized"], True)
            self.assertIs(client.get("/admin/api/settings").json()["start_minimized"], True)
            r2 = client.put("/admin/api/settings", json={"start_minimized": False})
            self.assertEqual(r2.status_code, 200)
            self.assertIs(cfg["settings"]["start_minimized"], False)
        finally:
            client.close()
            release(patches)

    def test_tray_start_fails_fast_without_pystray(self):
        import sys
        import time
        from unittest import mock
        from backend import tray
        app = tray.TrayApp(20128)
        with mock.patch.dict(sys.modules, {"pystray": None}):
            t0 = time.monotonic()
            ok = app.start()
            # 旧版会在这里 _ready.wait(3s) 卡满 3 秒；现在必须立刻返回 False
            self.assertFalse(ok)
            self.assertLess(time.monotonic() - t0, 0.5)

    def test_tray_notify_buffered_until_ready(self):
        from backend import tray
        app = tray.TrayApp(20128)

        class FakeIcon:
            HAS_NOTIFICATION = True
            def __init__(self):
                self.visible = False
                self.calls = []
            def notify(self, message, title=None):
                self.calls.append((title, message))

        icon = FakeIcon()
        app.icon = icon
        # 图标未就绪：通知先暂存，不直接下发
        app.notify("T1", "M1")
        self.assertEqual(icon.calls, [])
        app._on_ready(icon)
        self.assertTrue(app._ready.is_set())
        self.assertTrue(icon.visible)
        self.assertEqual(icon.calls, [("T1", "M1")])
        # 就绪后：直接下发
        app.notify("T2", "M2")
        self.assertEqual(icon.calls[-1], ("T2", "M2"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
