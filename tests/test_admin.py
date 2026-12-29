import json
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from core import admin, config, db, feeds, notify, web


class AdminTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(web, "ROOT", self.root))
        self.enterContext(patch.object(config, "ROOT", self.root))
        self.enterContext(patch.object(admin, "_attempts", {}))
        self.enterContext(patch.object(admin, "_sessions", {}))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True).start()
        self.creds = dict(user="编辑", password="temporary-password")
        self.cookie = ""
        config.write_config(self.root, dict(api_key="private-key", auth_token="private-token",
            notifications=[dict(id="team", type="dingtalk", enabled=True,
                                webhook="https://example.org/private-hook", secret="private-secret")]))

    def call(self, path, body=None, expected=200, origin="same-origin"):
        conn = HTTPConnection(*self.server.server_address, timeout=5)
        headers = {"Content-Type": "application/json", "X-Ainews-Admin": "1",
                   "Cookie": self.cookie, "Sec-Fetch-Site": origin}
        conn.request("GET" if body is None else "POST", path,
                     None if body is None else json.dumps(body), headers)
        response = conn.getresponse()
        raw = response.read().decode()
        conn.close()
        self.assertEqual(response.status, expected)
        self.assertNotIn("private-", raw)
        if response.getheader("Set-Cookie"):
            cookie = response.getheader("Set-Cookie")
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Strict", cookie)
            self.cookie = cookie.split(";")[0]
        if response.getheader("Content-Type").startswith("application/json"):
            return json.loads(raw)
        return raw

    def sign_in(self):
        admin.set_account(self.root, **self.creds)
        self.call("/api/admin/login", self.creds)

    def test_auth(self):
        self.call("/admin", expected=303)
        self.call("/api/admin/config", expected=401)
        self.call("/api/admin/config", {}, 401)
        self.call("/api/admin/login", self.creds, 401)
        self.sign_in()
        self.assertNotIn(self.creds["password"], (self.root / admin.ACCOUNT).read_text())
        self.call("/api/admin/login", dict(self.creds, password="wrong"), 401)
        self.assertIn("后台配置", self.call("/admin"))
        self.call("/api/admin/config", {}, 403, "cross-site")
        cookie = self.cookie
        self.call("/api/admin/logout", {})
        self.cookie = cookie
        self.call("/api/admin/config", expected=401)
        self.sign_in()
        admin.set_account(self.root, **self.creds)
        self.call("/api/admin/config", expected=401)

    def test_reader_address_rejects_nonpublic_fields_and_keeps_channel_secrets(self):
        self.sign_in()
        endpoint = "/api/admin/config"
        state = self.call(endpoint)
        row = dict(id="card", type="feishu", enabled=True, include_trending=True,
                   webhook="https://open.feishu.cn/open-apis/bot/v2/hook/private-hook",
                   secret="private-secret", reader_url="http://example.org:8090/reader")
        state = self.call(endpoint, dict(section="notifications", value=[row], revision=state["revision"]))
        saved, = state["notifications"]
        self.assertEqual(saved["reader_url"], row["reader_url"])
        for url in ("javascript:alert(1)", "https://user:pass@news.example/reader",
                    "https://news.example/reader?key=private-value", "https://news.example/reader#trending",
                    "https://news.example/admin", "https://news.example:99999/reader"):
            self.call(endpoint, dict(section="notifications", value=[dict(saved, reader_url=url)],
                                     revision=state["revision"]), 400)
        state = self.call(endpoint, dict(section="notifications", value=[dict(saved, reader_url="")],
                                         revision=state["revision"]))
        self.assertTrue(state["notifications"][0]["include_trending"])
        self.assertEqual(state["notifications"][0]["reader_url"], "")
        self.assertTrue(state["notifications"][0]["has_webhook"])
        self.assertTrue(state["notifications"][0]["has_secret"])

    def test_service_routes(self):
        (self.root / "index.html").write_text("reader")
        self.assertEqual(self.call("/reader"), "reader")
        self.call("/dashboard", expected=303)
        self.call("/api/status", expected=401)
        self.call("/api/publish", {}, 401)
        self.sign_in()
        self.assertIn("任务", self.call("/dashboard"))
        self.assertTrue(self.call("/api/status")["ready"])
        with patch.object(web.service, "generate", return_value={"ok": True}) as generate:
            self.call("/api/generate", {})
            generate.assert_called_once_with(False)

    def test_preview_requires_admin_and_same_origin(self):
        path = "/api/admin/preview"
        self.call(path, {}, 401)
        self.sign_in()
        self.assertIn("立即生成预览", self.call("/admin"))
        self.call(path, {}, 403, "cross-site")
        self.call(path, {"edition": "invalid"}, 400)
        with patch.object(web.service, "preview_now", return_value={"collected": 0}) as preview:
            self.assertEqual(self.call(path, {"edition": "evening"}), {"collected": 0})
            preview.assert_called_once_with("evening")

    def test_edit(self):
        self.sign_in()
        url = "/api/admin/config"
        state = self.call(url)
        model = dict(state["model"], model="test-model", api_key="")
        change = dict(section="model", value=model, revision=state["revision"])
        state = self.call(url, change)
        self.assertEqual(config.load_settings().api_key, "private-key")
        self.assertEqual(config.load_settings().model, "test-model")
        self.call(url, change, 400)
        change["revision"] = state["revision"]
        model["base_url"] = "https://other.example.org/v1"
        self.call(url, change, 400)
        model["api_key"] = "private-replacement"
        state = self.call(url, change)
        self.assertEqual(config.load_settings().api_key, "private-replacement")
        self.assertEqual(config.load_settings().auth_token, "private-token")
        channel = dict(state["notifications"][0], webhook="", secret="", enabled=False, include_trending=True)
        change = dict(section="notifications", value=[channel], revision=state["revision"])
        state = self.call(url, change)
        saved = notify.channels(self.root)[0]
        self.assertEqual(saved["secret"], "private-secret")
        self.assertTrue(saved["webhook"].endswith("private-hook"))
        self.assertFalse(saved["enabled"])
        self.assertTrue(saved["include_trending"])
        self.assertTrue(state["notifications"][0]["include_trending"])
        change["revision"] = state["revision"]
        channel.update(id="../escape")
        self.call(url, change, 400)
        channel.update(id="team", webhook="http://example.org")
        self.call(url, change, 400)
        channel.update(webhook="", clear_webhook=True, clear_secret=True)
        state = self.call(url, change)
        self.assertNotIn("webhook", notify.channels(self.root)[0])
        self.assertFalse(state["notifications"][0]["has_secret"])
        source = dict(id="feed", name="测试", url="https://example.org/feed", enabled=True)
        change = dict(section="news_sources", value=[source, source], revision=state["revision"])
        self.call(url, change, 400)
        change["value"] = [source]
        state = self.call(url, change)
        self.assertEqual(config.load_settings().news_sources[0]["id"], "feed")
        change.update(value=[], revision=state["revision"])
        state = self.call(url, change)
        self.assertTrue(config.load_settings().sources_explicit)
        self.assertFalse(config.load_settings().news_sources)
        schedule = dict(state["schedule"], mode="both", morning_time="21:00", evening_time="18:00")
        change = dict(section="schedule", value=schedule, revision=state["revision"])
        self.call(url, change, 400)
        schedule.update(morning_time="07:00")
        self.call(url, change)
        self.assertEqual(config.load_settings().schedule_time, "07:00")

    def test_pool_and_selection_configuration(self):
        self.sign_in()
        url = "/api/admin/config"
        state = self.call(url)
        source = dict(id="pool-feed", name="池来源", url="https://example.org/feed", enabled=True,
                      kind="rss", tier="official", priority=90, max_items=4)
        value = dict(state["source_pool"], max_candidates=30, default_max_items=6, sources=[source])
        state = self.call(url, dict(section="source_pool", value=value, revision=state["revision"]))
        self.assertEqual(config.load_settings().source_pool_max_candidates, 30)
        self.assertEqual(config.load_settings().news_sources[0]["id"], "pool-feed")
        selection = dict(state["selection"], min_items=2, max_items=8,
                         interests=["Codex 和 AI 编程"], avoid=["闲聊"],
                         prefer_tiers=["official", "priority_x"])
        state = self.call(url, dict(section="selection", value=selection, revision=state["revision"]))
        settings = config.load_settings()
        self.assertEqual(settings.selection_mode, "channels")
        self.assertEqual(settings.selection_min_items, 2)
        self.assertEqual(settings.selection_prefer_tiers, ("official", "priority_x"))
        self.assertEqual(settings.selection_min_score, 7)
        self.assertIn("github-sglang", [s["id"] for s in state["builtin_sources"]])
        self.assertEqual(len(state["news_sources"]), 1)
        for invalid in [True, -1, 11]:
            self.call(url, dict(section="selection", value=dict(selection, min_score=invalid),
                                revision=state["revision"]), 400)
        self.call(url, dict(section="selection", value=dict(selection, mode="bad"),
                            revision=state["revision"]), 400)
        selection.update(mode="curated", min_score=7, target_items=10, max_items=15)
        state = self.call(url, dict(section="selection", value=selection, revision=state["revision"]))
        self.assertEqual(state["selection"]["min_score"], 7)
        self.assertEqual(config.load_settings().selection_mode, "curated")
        self.assertEqual(config.load_settings().selection_target_items, 10)

    def test_trending_config_refresh_and_public_cache(self):
        self.enterContext(patch.object(db, "DB_PATH", self.root / "test.db"))
        db.init()
        url = "/api/admin/config"
        refresh = "/api/trending/refresh"
        self.call(refresh, {}, 401)
        self.sign_in()
        state = self.call(url)
        source = dict(id="chart", name="custom-name", kind="github_trending", enabled=True,
                      url="https://github.com/trending", language="Python", since="weekly", max_items=8)
        change = dict(section="news_sources", value=[source], revision=state["revision"])
        state = self.call(url, change)
        saved = state["news_sources"][0]
        self.assertEqual(saved["url"], "https://github.com/trending/python?since=weekly")
        self.assertEqual((saved["language"], saved["since"], saved["max_items"]), ("python", "weekly", 8))
        change.update(revision=state["revision"], value=[dict(source, since="yearly")])
        self.call(url, change, 400)
        self.call(refresh, {}, 403, origin="cross-site")
        html = b'<article class="Box-row"><h2><a href="/org/tool">tool</a></h2></article>'
        with patch.object(feeds, "_request_bytes", return_value=html) as fetch:
            result = self.call(refresh, {})
            self.assertEqual(result["errors"], [])
            self.assertIn("GitHub 热榜", self.call("/dashboard"))
            cookie, self.cookie = self.cookie, ""
            cached = self.call("/api/trending")
            self.assertEqual(cached["boards"][0]["items"][0]["repo"], "org/tool")
            self.assertNotIn("custom-name", json.dumps(cached))
            self.call("/api/pool", expected=401)
            fetch.assert_called_once_with(saved["url"])
            self.cookie = cookie
        change["value"] = [dict(source, enabled=False)]
        self.call(url, change)
        self.assertEqual(self.call("/api/trending")["boards"], [])
        self.call(refresh, {}, 400)
