"""Tests for configurable notification channels."""
from datetime import date
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core import digest, notify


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

    def test_feishu_preview_matches_delivery_with_edition_link_and_daily_board(self):
        destination = dict(id="card", type="feishu", enabled=True, include_trending=True,
                           reader_url="https://news.example.org/reader/",
                           webhook="https://open.feishu.cn/open-apis/bot/v2/hook/mock-id", secret="mock-secret")
        self.config.write_text(json.dumps({"notifications": [destination]}), encoding="utf-8")
        row = dict(self.issue["items"][0], channel="来源", label="报道")
        issue = dict(self.issue, items=[row], layout="channels", note="本期重点", edition="evening")
        with patch.object(digest, "ROOT", self.root), patch.object(digest, "load_issues", return_value=[issue]), \
                patch.object(notify.notification_trending, "load_boards", return_value=[BOARD]), \
                patch.object(notify.feishu, "post", return_value=(0, "")) as post:
            path = digest.feishu_command("preview", None)["preview"]
            post.assert_not_called()
            preview = Path(path).read_text(encoding="utf-8")
            data = json.loads(preview.split('id="data">')[1].split('</script>')[0])
            self.assertEqual(notify.deliver(self.root, issue)["status"], "sent")
        card = json.loads(post.call_args.args[1])["card"]
        self.assertEqual(data["headlines"]["pages"], [card])
        lead, navigation, stories, board = card["body"]["elements"]
        self.assertIn(issue["note"], lead["content"])
        url = "https://news.example.org/reader?issue=2026-01-02-evening"
        self.assertIn(f"[阅读本期网页版 ↗]({url})", navigation["content"])
        self.assertIn(f"[GitHub 日榜 ↗]({url}#trending)", navigation["content"])
        self.assertTrue(stories["expanded"])
        self.assertFalse(board["expanded"])
        self.assertIn("GitHub 日榜", board["header"]["title"]["content"])
        self.assertIn("https://github.com/org/tool", str(board))
        for secret in ("mock-secret", "mock-id"):
            self.assertNotIn(secret, preview)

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
            self.assertEqual(again["status"], "already_sent")
            self.assertTrue(all(x["status"] == "already_sent" for x in again["channels"][:2]))

    def test_test_mode_does_not_consume_production_markers(self):
        self.config.write_text(json.dumps({"notifications": [
            {"id": "hook", "type": "webhook", "enabled": True, "webhook": "https://example.org/hook"}
        ]}), encoding="utf-8")
        with patch.object(notify, "_post", return_value=(200, "")) as post:
            first = notify.deliver(self.root, self.issue, test_mode=True)
            second = notify.deliver(self.root, self.issue, test_mode=True)
            self.assertEqual(first["status"], "sent")
            self.assertEqual(second["status"], "sent")
            self.assertTrue(first["channels"][0]["test_mode"])
            self.assertTrue(post.call_args.args[1]["title"].startswith("【测试】"))
            self.assertFalse((self.root / ".notify").exists())
            self.assertEqual(post.call_count, 2)
            normal = notify.deliver(self.root, self.issue)
            self.assertEqual(normal["status"], "sent")
            self.assertNotIn("【测试】", post.call_args.args[1]["title"])
            self.assertTrue((self.root / ".notify" / "hook" / "2026-01-02.state").exists())

    def test_test_draft_targets_one_channel_without_touching_sent_archive(self):
        channel = dict(id="card", type="feishu", enabled=True,
                       webhook="https://open.feishu.cn/open-apis/bot/v2/hook/mock-id")
        self.config.write_text(json.dumps({"notifications": [channel, dict(channel, id="other"),
                                                               dict(channel, id="off", enabled=False)]}), encoding="utf-8")
        marker = self.root / ".notify" / "card" / "2026-01-02.state"
        marker.parent.mkdir(parents=True)
        marker.write_bytes(b"sent")
        day = date.fromisoformat(self.issue["date"])
        draft = self.root / "drafts" / "2026-01-02.json"
        draft.parent.mkdir()
        draft.write_text(json.dumps(self.issue), encoding="utf-8")
        board = dict(BOARD, items=[dict(rank=rank, repo=f"org/tool{rank}") for rank in range(1, 12)])
        with patch.object(digest, "ROOT", self.root), patch.object(notify.feishu, "post", return_value=(0, "")) as post, \
                patch.object(notify.notification_trending, "load_boards", return_value=[board]), \
                patch.object(notify, "_claim", side_effect=AssertionError):
            for options in (dict(draft=True), dict(test_mode=True, draft=True),
                            dict(test_mode=True, draft=True, channel_id="off")):
                with self.assertRaises(ValueError):
                    digest.notify_command("send", day, **options)
            post.assert_not_called()
            options = dict(test_mode=True, channel_id="card", draft=True, include_trending=True)
            result = digest.notify_command("send", day, **options)
            self.assertEqual(result["source"], "draft")
            self.assertEqual(result["notifications"]["channels"][0]["id"], "card")
            card = json.loads(post.call_args.args[1])["card"]
            self.assertIn("【测试】", card["header"]["title"]["content"])
            self.assertIn("【测试】", card["config"]["summary"]["content"])
            self.assertEqual(len(card["body"]["elements"][-1]["elements"]), 12)
            draft.write_text(json.dumps(dict(self.issue, edition="evening")), encoding="utf-8")
            with self.assertRaises(ValueError):
                digest.notify_command("send", day, **options)
            post.assert_called_once()
        self.assertEqual(marker.read_bytes(), b"sent")
        self.assertFalse((self.root / "archive").exists())

    def test_uncertain_production_response_stays_pending_across_tests(self):
        self.config.write_text(json.dumps({"notifications": [dict(id="card", type="feishu", enabled=True,
            webhook="https://open.feishu.cn/open-apis/bot/v2/hook/mock-id")]}), encoding="utf-8")
        with patch.object(notify.feishu, "post", side_effect=[ValueError("private"), (0, ""), (19021, "拒绝")]) as post:
            result = notify.deliver(self.root, self.issue)
            self.assertEqual(result["status"], "unknown")
            self.assertNotIn("private", str(result))
            self.assertEqual(notify.deliver(self.root, self.issue, test_mode=True)["status"], "sent")
            self.assertEqual(notify.deliver(self.root, self.issue, test_mode=True)["status"], "failed")
            self.assertEqual(notify.deliver(self.root, self.issue)["status"], "unknown")
            self.assertEqual(post.call_count, 3)
        self.assertEqual((self.root / ".notify/card/2026-01-02.state").read_bytes(), b"pending")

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

