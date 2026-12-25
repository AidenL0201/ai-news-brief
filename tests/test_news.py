"""Run with python -X utf8 -m unittest discover -s tests -v."""
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import digest as news


def article(day, name="A"):
    return {"category": news.TOPICS[0], "title": f"测试稿件 {name}",
            "summary": "用于验证数据处理。", "impact": "不代表实际事件。",
            "source": "本地测试", "url": "https://example.org/" + name,
            "published_at": news.cutoff(day).isoformat()}


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(news.config, "load_settings", return_value=news.config.Settings("")))
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        root = Path(sandbox.name)
        (root / "reader.html").write_bytes((news.ROOT / "reader.html").read_bytes())
        ctx = patch.object(news, "ROOT", root)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.day = date(2026, 1, 1)
        self.now = news.cutoff(self.day)
        self.draft = root / "draft.json"

    def publish(self, items, day=None, **extra):
        day = day or self.day
        payload = {"date": str(day), "items": items, **extra}
        self.draft.write_text(json.dumps(payload), encoding="utf-8-sig")
        return news.publish(self.draft, news.cutoff(day))

    def test_timezone_and_open_start_closed_end(self):
        self.assertEqual(news.current_day(self.now - timedelta(seconds=1)), date(2025, 12, 31))
        self.assertEqual(news.current_day(self.now), self.day)
        row = article(self.day)
        for stamp in ("2025-12-30T23:30:00Z", "2026-01-01T07:30:01+08:00", "2026-01-01"):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                self.publish([dict(row, published_at=stamp)])
        self.publish([dict(row, published_at="2025-12-31T23:30:00Z")])
        self.assertEqual(news.load_issues()[0]["items"][0]["published_at"], self.now.isoformat())

    def test_reject_future_and_malformed_drafts(self):
        day = self.day
        row = article(day)
        for rows in ([dict(row, url="javascript:alert(1)")], [dict(row, category="未知")],
                     [dict(row, title="")], [row] * 16, [], [None]):
            with self.subTest(rows=len(rows)), self.assertRaises(ValueError):
                self.publish(rows)
        self.draft.write_text(json.dumps({"date": str(day), "items": [row]}), encoding="utf-8")
        with self.assertRaises(ValueError):
            news.publish(self.draft, self.now - timedelta(seconds=1))
        self.assertFalse(news.load_issues())

    def test_repeat_and_conflict(self):
        row = article(self.day)
        result = self.publish([row])
        self.assertFalse(result["already_published"])
        self.assertTrue(self.publish([row])["already_published"])
        self.assertIn("测试稿件 A", Path(result["daily"]).read_text(encoding="utf-8"))
        with self.assertRaisesRegex(ValueError, "保留原稿"):
            self.publish([article(self.day, "B")])
        self.assertEqual(news.load_issues()[0]["items"][0]["url"], row["url"])
        self.assertTrue(news.brief(self.day, news.load_issues())["published"])

    def test_nonempty_regeneration_replaces_empty_archive(self):
        self.publish([], note="暂未发现合格事件")
        row = article(self.day)
        result = self.publish([row])
        self.assertTrue(result["already_published"])
        self.assertEqual(news.load_issues()[0]["items"], [row])

    def test_empty_regeneration_replaces_empty_archive_and_note(self):
        self.publish([], note="第一次检索没有可确认事件")
        result = self.publish([], note="重试后仍没有可确认事件")
        self.assertTrue(result["already_published"])
        self.assertEqual(news.load_issues()[0]["note"], "重试后仍没有可确认事件")

    def test_duplicate_title_or_tracking_url(self):
        row = article(self.day)
        with self.assertRaisesRegex(ValueError, "重复"):
            self.publish([row, dict(article(self.day,"B"), title="测试稿件 Ａ！")])
        with self.assertRaisesRegex(ValueError, "重复"):
            self.publish([row, dict(article(self.day,"B"), url=row["url"]+"?utm_medium=feed#x")])
        self.publish([row])
        when = self.day + timedelta(days=14)
        self.assertEqual(len(news.brief(when, news.load_issues())["recent"]), 1)
        with self.assertRaisesRegex(ValueError, "重复"):
            self.publish([dict(article(when, "B"), url=row["url"]+"/?utm_source=abc")], when)
        when += news.DAY
        self.assertEqual(news.brief(when, news.load_issues())["recent"], [])
        self.publish([article(when)], when)

    def test_empty_note_sort_and_rebuild(self):
        self.publish([], note="测试检索已完成。")
        day = self.day + news.DAY
        self.publish([article(day)], day)
        self.assertEqual(news.load_issues()[0]["date"], str(day))
        output = news.issue_path(self.day, "daily")
        output.unlink()
        news.rebuild(news.load_issues())
        self.assertIn("测试检索已完成。", output.read_text(encoding="utf-8"))

    def test_untrusted_markup(self):
        attack = '</script><img src=x onerror=alert(1)>'
        result = self.publish([dict(article(self.day), title=attack)])
        self.assertNotIn(attack, Path(result["index"]).read_text(encoding="utf-8"))
        self.assertNotIn(attack, Path(result["daily"]).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
