"""Tests for configurable notification channels."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import notify


class NotifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.issue = {"date": "2026-01-02", "items": [{"title": "标题", "summary": "事实。", "impact": "影响", "source": "来源", "url": "https://example.org/a"}]}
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


if __name__ == "__main__":
    unittest.main()

