"""Tests for configurable notification channels."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core import notify


BOARD = dict(url="https://github.com/trending?since=daily", since="daily", language="",
             fetched_at="2026-01-02T07:25:00+08:00", failed=True,
             items=[dict(rank=1, repo="org/tool")])


class NotifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.issue = {"date": "2026-01-02", "items": [{"title": "标题", "summary": "事实。", "impact": "影响",
                      "source": "来源", "url": "https://example.org/a", "category": "开源与研究",
                      "published_at": "2026-01-02T06:00:00+08:00"}]}
        self.config = self.root / "config.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_multiple_channels_and_markers(self):
        self.config.write_text(json.dumps({"notifications": [
            {"id": "a", "type": "webhook", "enabled": True, "webhook": "https://example.org/a"},
            {"id": "b", "type": "discord", "enabled": True, "webhook": "https://example.org/b"},
            {"id": "off", "type": "slack", "enabled": False, "webhook": "https://example.org/off"}
        ]}), encoding="utf-8")
        with patch.object(notify, "_post", return_value=(200, "")) as post:
            result = notify.deliver(self.root, self.issue)
            self.assertEqual(result["status"], "sent")
            self.assertEqual(post.call_count, 2)
            again = notify.deliver(self.root, self.issue)
            self.assertEqual(again["status"], "sent")
            self.assertTrue(all(x["status"] == "already_sent" for x in again["channels"][:2]))

    def test_dingtalk_signature_and_config_validation(self):
        self.config.write_text(json.dumps({"notifications": [
            {"id": "ding", "type": "dingtalk", "enabled": True,
             "webhook": "https://oapi.dingtalk.com/robot/send?access_token=x", "secret": "secret"}
        ]}), encoding="utf-8")
        with patch.object(notify, "_post", return_value=(200, "")) as post, patch.object(notify.time, "time", return_value=1700000000):
            self.assertEqual(notify.deliver(self.root, self.issue)["status"], "sent")
            url = post.call_args.args[0]
            self.assertIn("timestamp=1700000000000", url)
            self.assertIn("sign=", url)
        self.config.write_text(json.dumps({"notifications": [{"id": "bad", "type": "webhook", "enabled": True, "webhook": "http://example.org"}]}), encoding="utf-8")
        with self.assertRaises(ValueError):
            notify.check(self.root)

    def test_legacy_feishu_is_detected(self):
        (self.root / "feishu.local.json").write_text(json.dumps({"enabled": False}), encoding="utf-8")
        self.assertEqual(notify.check(self.root)["mode"], "legacy-feishu")

    def test_chat_payloads_preserve_the_digest_when_the_appendix_does_not_fit(self):
        for kind in ("dingtalk", "wecom", "slack", "discord"):
            with self.subTest(kind=kind):
                channel = dict(type=kind, webhook="https://example.org/hook")
                _, normal = notify._payload(channel, self.issue)
                _, extended = notify._payload(channel, self.issue, [BOARD])
                self.assertEqual(normal.keys(), extended.keys())
                self.assertIn("https://github.com/org/tool", str(extended))
                self.assertIn("上次成功快照", str(extended))
                long_issue = dict(self.issue, note="文" * 4000)
                self.assertEqual(notify._payload(channel, long_issue, [BOARD]), notify._payload(channel, long_issue))

    def test_missing_optional_cache_keeps_webhook_shape(self):
        self.config.write_text(json.dumps({"notifications": [dict(
            id="hook", type="webhook", enabled=True, include_trending=True, webhook="https://example.org/hook")]}),
            encoding="utf-8")
        with patch.object(notify.notification_trending.trending, "public_boards", side_effect=sqlite3.OperationalError), \
                patch.object(notify, "_post", return_value=(200, "")) as post:
            self.assertEqual(notify.deliver(self.root, self.issue)["status"], "sent")
        self.assertNotIn("trending", post.call_args.args[1])

    def test_configured_feishu_reports_actual_template_after_fallback(self):
        self.config.write_text(json.dumps({"notifications": [dict(
            id="card", type="feishu", enabled=True, include_trending=True, template="full",
            webhook="https://open.feishu.cn/open-apis/bot/v2/hook/mock-id")]}), encoding="utf-8")
        self.issue["items"][0]["summary"] = "文" * 8000
        with patch.object(notify.notification_trending, "load_boards", return_value=[BOARD]), \
                patch.object(notify.feishu, "post", return_value=(0, "")) as post:
            result = notify.deliver(self.root, self.issue)["channels"][0]
        self.assertEqual(result["status"], "sent")
        self.assertEqual(result["template"], "headlines")
        self.assertTrue(result["fallback"])
        body = post.call_args.args[1]
        self.assertEqual(result["bytes"], len(body))
        self.assertIn(b"https://github.com/org/tool", body)


if __name__ == "__main__":
    unittest.main()

