"""Offline contract tests. Replace the transport even for disabled and preview cases."""
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import feishu
from core import feishu_card as cards
from core import digest as news
from test_news import article
from test_notify import BOARD


class FeishuTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(news.config, "load_settings", return_value=news.config.Settings("")))
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        (self.root / "reader.html").write_bytes((news.ROOT / "reader.html").read_bytes())
        template = Path(feishu.__file__).parent / "templates" / "feishu_preview.html"
        (self.root / "feishu_preview.html").write_bytes(template.read_bytes())
        self.enterContext(patch.object(news, "ROOT", self.root))
        self.https = self.enterContext(patch.object(feishu, "HTTPSConnection"))
        self.http = self.https.return_value
        self.response = self.http.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = b'{"code":0,"msg":"success"}'
        self.day = date(2026, 1, 2)
        self.issue = {"date": str(self.day), "items": [article(self.day, str(i)) for i in range(5)]}
        self.config = self.root / feishu.CONFIG
        self.draft = self.root / "draft.json"
        self.marker = self.root / ".feishu" / f"{self.day}.state"

    def enable(self, **overrides):
        settings = {"enabled": True, "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/mock-id",
                    "secret": "mock-secret", **overrides}
        self.config.write_text(json.dumps(settings), encoding="utf-8-sig")

    def publish(self, now=None):
        self.draft.write_text(json.dumps(self.issue), encoding="utf-8")
        return news.publish(self.draft, now or news.cutoff(self.day))["feishu"]

    def test_disabled_preview_and_rebuild_never_connect(self):
        self.assertEqual(self.publish()["status"], "disabled")
        self.enable()
        news.rebuild(news.load_issues())
        self.assertEqual(self.publish()["status"], "skipped")
        output = news.feishu_command("preview", None)
        page = Path(output["preview"]).read_text(encoding="utf-8")
        self.assertNotIn("__CARDS__", page)
        self.assertIn(self.issue["items"][0]["title"], page)
        check = news.feishu_command("check", None)
        self.assertTrue(check["signed"])
        for sensitive in ("mock-id", "mock-secret"):
            self.assertNotIn(sensitive, page + str(check))
        self.https.assert_not_called()
        self.assertFalse(self.marker.exists())

    def test_send_only_after_success_and_only_once(self):
        self.enable(template="focus")
        def verify_archive(*args):
            self.assertTrue(news.issue_path(self.day, "daily").is_file())
            self.assertTrue((self.root / "index.html").is_file())
            self.assertEqual(len(news.load_issues()), 1)
            self.assertEqual(feishu.deliver(self.root, self.issue)["status"], "unknown")
        self.http.request.side_effect = verify_archive
        with patch.object(feishu.time, "time", return_value=1700000000):
            result = self.publish()
        self.assertEqual(result["status"], "sent")
        self.assertEqual(result["template"], "focus")
        self.assertEqual(self.publish()["status"], "skipped")
        manual = news.feishu_command("send", self.day)
        self.assertEqual(manual["feishu"]["status"], "already_sent")
        self.https.assert_called_once_with("open.feishu.cn", timeout=10)
        self.http.request.assert_called_once()
        method, path, body, headers = self.http.request.call_args.args
        self.assertEqual((method, path), ("POST", "/open-apis/bot/v2/hook/mock-id"))
        self.assertIn("application/json", headers["Content-Type"])
        obj = json.loads(body)
        self.assertEqual(obj["timestamp"], "1700000000")
        self.assertEqual(obj["sign"], "FioaJ4lOL0QJvcZu7gW5QyVmTDBAdGzEbCjB0kbsd/U=")
        self.assertNotIn(b"mock-secret", body)
        self.assertEqual(obj["msg_type"], "interactive")
        self.assertEqual(obj["card"]["schema"], "2.0")
        panel = obj["card"]["body"]["elements"][-1]
        self.assertFalse(panel["expanded"])
        self.assertEqual(len(panel["elements"]), 2)
        self.assertEqual(self.marker.read_text(), "sent")

    def test_test_mode_can_repeat_without_production_marker(self):
        self.enable()
        first = feishu.deliver(self.root, self.issue, test_mode=True)
        second = feishu.deliver(self.root, self.issue, test_mode=True)
        self.assertEqual(first["status"], "sent")
        self.assertEqual(second["status"], "sent")
        self.assertTrue(first["test_mode"])
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.https.call_count, 2)
        self.assertIn("【测试】", json.loads(self.http.request.call_args.args[2])["card"]["header"]["title"]["content"])
        self.assertEqual(self.publish()["status"], "sent")
        self.assertEqual(news.feishu_command("send", self.day, test_mode=True)["feishu"]["status"], "sent")
        self.assertEqual(news.feishu_command("send", self.day)["feishu"]["status"], "already_sent")
        self.assertEqual(self.marker.read_bytes(), b"sent")

    def test_focus_layout_preserves_order_and_never_repeats_a_story(self):
        for count in (1, 2, 3, 4, 5, 10, 15):
            with self.subTest(count=count):
                rows = [dict(article(self.day, f"{i:02}"), summary=f"事实{i:02}。条件{i:02}。",
                             impact=f"影响{i:02}。") for i in range(1, count + 1)]
                issue = news.validate(dict(self.issue, items=rows))
                payload, template = cards.prepare(issue, "focus")
                self.assertEqual(template, "focus")
                blocks = payload["card"]["body"]["elements"]
                top = min(count, 3)
                self.assertEqual(len(blocks), top + int(count > 3))
                for block in blocks[:top]:
                    col = block["columns"][0]
                    self.assertEqual(col["background_style"], "blue-50")
                    self.assertEqual(col["padding"], "12px")
                    details = col["elements"][-1]
                    self.assertEqual(details["tag"], "collapsible_panel")
                    self.assertFalse(details["expanded"])
                articles = blocks[:top]
                if count > 3:
                    more = blocks[-1]
                    self.assertEqual(more["header"]["title"]["content"], f"更多动态 · {count-3} 条")
                    self.assertFalse(more["expanded"])
                    articles.extend(more["elements"])
                self.assertEqual(len(articles), count)
                content = cards.encode(payload).decode()
                for i, (row, block) in enumerate(zip(rows, articles), 1):
                    self.assertIn(f"{i:02}  " if i > 3 else f"**{i:02}**", str(block))
                    for part in (row["title"], f"事实{i:02}。", f"条件{i:02}。", row["impact"]):
                        self.assertIn(part, str(block))
                        self.assertEqual(content.count(part), 1)
        self.https.assert_not_called()

    def test_legacy_webhook_and_preview_support_cached_trending_in_all_templates(self):
        self.enable(include_trending=True)
        with patch.object(feishu.notification_trending, "load_boards", return_value=[BOARD]):
            result = self.publish()
            preview = news.feishu_command("preview", self.day, include_trending=True)
        self.assertEqual(result["template"], "headlines")
        self.assertIn(b"https://github.com/org/tool", self.http.request.call_args.args[2])
        page = Path(preview["preview"]).read_text(encoding="utf-8")
        self.assertEqual(page.count("https://github.com/org/tool"), 3)
        self.https.assert_called_once()

    def test_trending_does_not_force_a_smaller_feishu_template(self):
        issue = dict(self.issue, items=[dict(self.issue["items"][0], summary="")])
        base = len(cards.encode(cards.build(issue, "full")))
        issue["items"][0]["summary"] = "x" * (cards.MAX_BYTES - cards.SIGNATURE_BYTES - base)
        original, _ = cards.prepare(issue, "full")
        actual, template = cards.prepare(issue, "full", boards=[BOARD])
        self.assertEqual(actual, original)
        self.assertEqual(template, "full")
        with self.assertRaises(ValueError):
            cards.prepare(issue, "full", boards=[BOARD], require_trending=True)

    def test_no_send_for_backfill_empty_or_invalid(self):
        self.enable()
        self.assertEqual(self.publish(news.cutoff(self.day + news.DAY))["status"], "skipped")
        self.issue = {"date": str(self.day + news.DAY), "items": [], "note": "无更新"}
        self.assertEqual(self.publish(news.cutoff(self.day + news.DAY))["status"], "empty")
        self.issue["items"] = [{"url": "javascript:alert(1)"}]
        with self.assertRaises(ValueError):
            self.publish()
        self.https.assert_not_called()

    def test_failed_local_build_never_sends(self):
        self.enable()
        with patch.object(news, "rebuild", side_effect=OSError):
            with self.assertRaises(OSError):
                self.publish()
        self.https.assert_not_called()

    def test_rejection_retains_digest_and_permits_manual_retry(self):
        self.enable(secret="", template="full")
        self.response.read.return_value = b'{"code":19021,"StatusCode":0,"msg":"mock-id"}'
        result = self.publish()
        self.assertEqual(result["code"], 19021)
        self.assertNotIn("mock-id", str(result))
        self.assertFalse(self.marker.exists())
        self.assertTrue(news.issue_path(self.day, "daily").is_file())
        self.response.read.return_value = b'{"StatusCode":0}'
        self.assertEqual(news.feishu_command("send", self.day)["feishu"]["status"], "sent")
        obj = json.loads(self.http.request.call_args.args[2])
        self.assertNotIn("sign", obj)
        self.assertNotIn("timestamp", obj)

    def test_card_rejection_hints_are_sanitized(self):
        self.enable()
        self.response.read.return_value = b'{"code":11246,"msg":"ErrCode: 11310; column corner_radius mock-id"}'
        result = self.publish()
        self.assertIn("11310", result["message"])
        self.assertIn("corner_radius", result["message"])
        self.assertNotIn("mock-id", result["message"])
        self.http.request.assert_called_once()
        self.assertFalse(self.marker.exists())
        payload = json.loads(self.http.request.call_args.args[2])
        column = payload["card"]["body"]["elements"][0]["columns"][0]
        self.assertNotIn("corner_radius", column)

    def test_ambiguous_responses_block_duplicate_and_do_not_leak(self):
        self.enable()
        for status, data in [(200, b"{}"), (200, b'{"code":false}'), (302, b""), (500, b"fail"),
                             (200, b"malformed"), (200, TimeoutError("mock-secret"))]:
            with self.subTest(data=data):
                self.response.status = status
                self.response.read.side_effect = [data]
                self.http.request.reset_mock()
                first = feishu.deliver(self.root, self.issue)
                self.assertEqual(first["status"], "unknown")
                self.assertNotIn("mock-secret", str(first))
                self.assertEqual(feishu.deliver(self.root, self.issue)["status"], "unknown")
                self.http.request.assert_called_once()
                self.marker.unlink()

    def test_bad_config_does_not_break_publish_or_leak(self):
        self.config.write_text('{"mock-secret":', encoding="utf-8")
        result = self.publish()
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("mock-secret", str(result))
        self.assertTrue(news.issue_path(self.day, "daily").is_file())
        for data in [{"webhook": "https://open.feishu.cn.evil.test/open-apis/bot/v2/hook/mock-id"},
                     {"webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/mock-id?x=1"},
                     {"enabled": "true"}, {"template": "bad"}, {"secret": 123}]:
            self.enable(**data)
            info = feishu.deliver(self.root, self.issue)
            self.assertEqual(info["status"], "failed")
            self.assertNotIn("mock-id", str(info))
        self.https.assert_not_called()

    def test_article_markup_and_oversized_content(self):
        row = self.issue["items"][0]
        row.update(title="</script><at id=all> [点击](https://bad.example)",
                   url="https://example.org/a(b)", evidence="https://example.org/reference")
        issue = news.validate(self.issue)
        for template in cards.TEMPLATES:
            payload, actual = cards.prepare(issue, template)
            text = cards.encode(payload).decode()
            self.assertEqual(actual, template)
            self.assertNotIn("<at", text)
            self.assertNotIn("</script>", text)
            self.assertNotIn("[点击](", text)
            self.assertIn("a%28b%29", text)
            if template != "headlines":
                self.assertIn(row["evidence"], text)
        row["summary"] = "文" * 8000
        self.enable()
        self.assertEqual(cards.prepare(self.issue, "focus")[1], "headlines")
        row["title"] = "文" * 8000
        self.assertEqual(feishu.deliver(self.root, self.issue)["status"], "failed")
        self.https.assert_not_called()


if __name__ == "__main__":
    unittest.main()
