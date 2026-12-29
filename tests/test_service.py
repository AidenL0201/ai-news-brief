"""Tests for scheduler persistence and architecture adapters."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from datetime import datetime, date, timedelta
from core import db, service, config, digest, notify, feishu_card
from core.editions import Schedule, CN, DAY
from test_news import article


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "test.db"
        self.patch = patch.object(db, "DB_PATH", self.path)
        self.patch.start()
        db.init()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_schedule_claim_is_persistent_and_idempotent(self):
        self.assertTrue(db.claim_schedule("2026-01-02"))
        self.assertFalse(db.claim_schedule("2026-01-02"))
        db.finish_schedule("2026-01-02", "success")
        self.assertFalse(db.claim_schedule("2026-01-02"))

    def test_modes_times_and_boundaries(self):
        day = date(2026, 1, 2)
        default = Schedule(config.Settings(""))
        self.assertEqual(list(default.times), ["morning"])
        self.assertEqual(default.slot(day, "morning").due.hour, 8)
        with patch.object(config, "_read_config", return_value={"schedule": {"time": "07:35"}}):
            old = Schedule(config.load_settings()).slot(day, "morning")
            self.assertEqual(old.due.minute, 35)
            self.assertEqual(old.end, digest.cutoff(day))
        evening = Schedule(config.Settings("", schedule_mode="evening", schedule_evening_time="20:15"))
        slot = evening.slot(day, "evening")
        self.assertEqual(slot.end - slot.start, DAY)
        self.assertIsNone(evening.latest(datetime(2026, 1, 2, 20, 14, tzinfo=CN), scheduled=True))
        self.assertEqual(evening.latest(slot.due, scheduled=True), slot)
        for kwargs in ({"schedule_mode": "bad"}, {"schedule_time": "25:00"},
                       {"schedule_evening_time": "17:60"}, {"schedule_time": "8:00"},
                       {"schedule_mode": "both", "schedule_time": "18:00"}):
            with self.assertRaises(ValueError):
                Schedule(config.Settings("", **kwargs))
        both = Schedule(config.Settings("", schedule_mode="both", schedule_time="06:45"))
        morning = both.slot(day, "morning")
        night = both.slot(day, "evening")
        self.assertEqual(morning.start, both.slot(day-DAY, "evening").end)
        self.assertEqual(morning.end, night.start)
        self.assertEqual(night.end, both.slot(day+DAY, "morning").start)
        with self.assertRaises(ValueError):
            digest.validate({**night.metadata(), "items": [dict(article(day), published_at=night.start.isoformat())]})

    def test_evening_manual_and_legacy_archive(self):
        root = self.path.parent
        (root / "reader.html").write_bytes((digest.ROOT / "reader.html").read_bytes())
        self.enterContext(patch.object(digest, "ROOT", root))
        day = date(2026, 1, 2)
        old = {"date": str(day), "items": [article(day)]}
        digest.write_file(digest.issue_path(day, "archive"), json.dumps(old))
        self.enterContext(patch.object(config, "_read_config", return_value={"schedule": {
            "mode": "evening", "evening_time": "21:45"}}))
        slot = Schedule(config.load_settings()).slot(day, "evening")
        draft = root / "draft.json"
        digest.write_file(draft, json.dumps(old))
        self.assertTrue(digest.publish(draft, slot.due)["already_published"])
        evening = {**slot.metadata(), "items": [dict(article(day), published_at=slot.end.isoformat())]}
        digest.write_file(draft, json.dumps(evening))
        with self.assertRaisesRegex(ValueError, "重复"):
            digest.publish(draft, slot.due)
        evening["items"] = [dict(article(day, "B"), published_at=slot.end.isoformat())]
        digest.write_file(draft, json.dumps(evening))
        with patch.object(notify, "deliver", return_value={"status": "sent"}) as deliver:
            digest.publish(draft, slot.due)
            digest.publish(draft, slot.due)
            deliver.assert_called_once()
        with patch.object(config, "_read_config", return_value={}):
            self.assertEqual(digest.load_issues()[0]["through"], slot.end.isoformat())

    def test_both_editions_keep_new_posts_and_send_each_edition_once(self):
        root = self.path.parent
        (root / "reader.html").write_bytes((digest.ROOT / "reader.html").read_bytes())
        self.enterContext(patch.object(digest, "ROOT", root))
        self.enterContext(patch.object(service, "ROOT", root))
        settings = config.Settings("", schedule_mode="both", schedule_enabled=True)
        self.enterContext(patch.object(service.llm, "load_settings", return_value=settings))
        self.enterContext(patch.object(config, "load_settings", return_value=settings))
        day = date(2026, 1, 2)
        am, pm = [Schedule(settings).slot(day, name) for name in ("morning", "evening")]
        first = article(day)
        fresh = dict(article(day, "B"), published_at=pm.end.isoformat())
        same_link = dict(fresh, title="新标题", url=first["url"] + "?utm_medium=test")
        same_title = dict(fresh, title="测试稿件 Ａ！", url="https://example.org/c")
        rows = [same_link, same_title, fresh]
        fetch = self.enterContext(patch.object(service.feeds, "fetch_entries", side_effect=[[first], rows]))
        self.enterContext(patch.object(service.llm, "chat_json", side_effect=AssertionError))
        self.enterContext(patch.object(notify, "channels", return_value=[
            {"id": "test", "type": "webhook", "enabled": True, "webhook": "https://example.org"}]))
        post = self.enterContext(patch.object(notify, "_post", return_value=(200, "")))
        for slot in (am, pm):
            result = service.scheduled_once(slot.due)
            self.assertNotIn("error", result)
            self.assertEqual(result["editing"]["included"], 1 if slot == am else len(rows))
            self.assertIsNone(service.scheduled_once(slot.due))
            self.assertFalse(db.claim_schedule(slot.key))
            self.assertTrue((root / "drafts" / (slot.key+".json")).exists())
            self.assertTrue(Path(result["published"]["daily"]).is_file())
            notify.deliver(root, result["issue"])
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(post.call_count, 2)
        archived = digest.load_issues()
        self.assertCountEqual([r["url"] for r in archived[0]["items"]], [r["url"] for r in rows])
        self.assertIn("晚报", str(feishu_card.build(archived[0], "focus")))
        self.assertEqual(db.sync_issues(archived), [pm.key, am.key])
        self.assertEqual([x["edition"] for x in db.recent_issues()], ["evening", "morning"])
        self.assertEqual(len(digest.brief(day, archived, pm)["recent"]), 1)

    def test_conflicting_repeat_publish_is_reported_as_skip(self):
        root = self.path.parent
        (root / "reader.html").write_bytes((digest.ROOT / "reader.html").read_bytes())
        self.enterContext(patch.object(digest, "ROOT", root))
        self.enterContext(patch.object(service, "ROOT", root))
        day = date(2026, 1, 2)
        settings = config.Settings("key", schedule_enabled=False)
        now = Schedule(settings).slot(day, "morning").end
        self.enterContext(patch.object(service.feeds, "fetch_entries", return_value=[]))
        self.enterContext(patch.object(service.news, "publish", side_effect=ValueError("该期已发布且稿件不同，保留原稿。请先核对差异")))
        result = service.generate(True, slot=Schedule(settings).slot(day, "morning"), settings=settings, now=now)
        self.assertEqual(result["published"]["status"], "skipped")
        self.assertTrue(result["published"]["already_published"])
        self.assertEqual(db.recent_jobs()[0]["status"], "skipped")

    def test_draft_reuses_saved_collection_and_only_edits_copy(self):
        root = self.path.parent
        self.enterContext(patch.object(service, "ROOT", root))
        settings = config.Settings("key", schedule_enabled=False)
        slot = Schedule(settings).slot(date(2026, 1, 2), "morning")
        candidate = {"title": "池内原文", "url": "https://example.org/pool",
                     "published_at": slot.end.isoformat(), "summary": "事实",
                     "source_id": "test", "source_name": "测试源", "source_tier": "official",
                     "source_priority": 100}
        status = {"id": "test", "name": "测试源", "url": "https://example.org/feed",
                  "kind": "rss", "ok": True, "count": 1}
        with patch.object(service.feeds, "collect_pool", return_value={"entries": [candidate], "statuses": [status]}) as collect:
            batch = service.collect(slot=slot, settings=settings, now=slot.end)
        self.assertEqual(batch["entry_count"], 1)
        answer = {"items": [{"id": 1, "title": "池内原文标题",
                              "category": digest.TOPICS[0], "summary": "事实",
                              "impact": "开发者会受到影响"}]}
        with patch.object(service.llm, "chat_json", side_effect=[answer, {}]) as chat:
            result = service.compose_batch(batch["id"], settings=settings, now=slot.end)
        collect.assert_called_once()
        self.assertEqual(chat.call_count, 2)
        self.assertEqual(result["editing"], dict(channels=1, included=1, edited=1, fallback=0))
        self.assertEqual(result["batch_id"], batch["id"])
        self.assertEqual(result["issue"]["items"][0]["url"], candidate["url"])

    def test_all_collection_failures_block_editor(self):
        root = self.path.parent
        self.enterContext(patch.object(service, "ROOT", root))
        settings = config.Settings("key", schedule_enabled=False)
        slot = Schedule(settings).slot(date(2026, 1, 2), "morning")
        status = {"id": "test", "name": "测试源", "url": "https://example.org/feed",
                  "kind": "rss", "ok": False, "count": 0, "error": "rate_limited"}
        with patch.object(service.feeds, "collect_pool", return_value={"entries": [], "statuses": [status]}):
            batch = service.collect(slot=slot, settings=settings, now=slot.end)
        with self.assertRaisesRegex(service.PoolError, "所有渠道采集失败"):
            service.compose_batch(batch["id"], settings=settings, now=slot.end)

    def test_saved_batch_retains_short_posts_and_multiple_releases_without_model(self):
        self.enterContext(patch.object(service, "ROOT", self.path.parent))
        settings = config.Settings("")
        slot = Schedule(settings).slot(date(2026, 1, 2), "morning")
        rows = [dict(title="新版本", url=f"https://github.com/x/a/releases/tag/v{i}",
                     published_at=slot.end.isoformat(), source_kind="release",
                     source_name="版本发布", source_tier="release", summary="") for i in range(120)]
        rows.append(dict(title="一条动态", url="https://x.com/example/status/1", handle="example",
                         source_name="公开账号", published_at=slot.end.isoformat(), summary="短帖"))
        batch = db.save_source_pool(slot, rows, [{"name": "测试源", "ok": True}])
        with patch.object(service.feeds, "collect_pool", side_effect=AssertionError), \
                patch.object(service.llm, "chat_json", side_effect=AssertionError):
            result = service.compose_batch(batch, settings=settings, now=slot.end)
        self.assertEqual(result["editing"]["included"], len(rows))
        self.assertCountEqual([row["url"] for row in result["issue"]["items"]], [r["url"] for r in rows])
        self.assertIsNone(result["published"])

    def test_preview_uses_current_cutoff_and_does_not_save_production_state(self):
        root = self.path.parent
        self.enterContext(patch.object(service, "ROOT", root))
        self.enterContext(patch.object(digest, "ROOT", root))
        now = datetime(2026, 1, 2, 13, 12, 34, tzinfo=CN)
        settings = config.Settings("key", schedule_mode="both", schedule_publish=True)
        draft = root / "drafts" / "2026-01-02-evening.json"
        digest.write_file(draft, "official draft")
        status = dict(name="测试源", ok=True, count=1, url="https://example.org/feed?private=1")
        row = dict(title="测试事件", published_at=now.isoformat(), url="https://example.org/preview",
                   summary="测试事实", source_name="测试源")
        answer = {"items": [dict(id=1, title="测试标题", category=digest.TOPICS[0],
                                summary="测试事实", impact="具体影响")]}
        with patch.object(service.feeds, "collect_pool", return_value={"statuses": [status], "entries": [row]}) as collect, \
                patch.object(service.llm, "chat_json", side_effect=[answer, {}] * 3) as chat, \
                patch.object(digest, "publish") as publish:
            morning = service.preview_now(settings=settings, now=now)
            evening = service.preview_now("evening", settings=settings, now=now)
            inactive = service.preview_now("evening", settings=config.Settings("key"), now=now)
        for result, edition, duration in ((morning, "morning", timedelta(hours=14)),
                                          (evening, "evening", timedelta(hours=10)),
                                          (inactive, "evening", DAY)):
            self.assertEqual(result["issue"]["edition"], edition)
            self.assertEqual(result["issue"]["through"], now.isoformat())
            self.assertEqual(result["issue"]["after"], (now - duration).isoformat())
            self.assertEqual(result["issue"]["items"][0]["url"], row["url"])
            self.assertEqual(result["sources"], [dict(name="测试源", ok=True, count=1)])
        self.assertEqual(collect.call_args_list[1].args[1:], (now - timedelta(hours=10), now))
        self.assertEqual(chat.call_count, 6)
        publish.assert_not_called()
        self.assertEqual(draft.read_text(encoding="utf-8"), "official draft")
        self.assertEqual(db.recent_jobs(), [])
        self.assertEqual(db.recent_source_pools(), [])
        self.assertFalse((root / "archive").exists())

    def test_preview_preserves_source_diagnostics_when_collection_fails(self):
        status = dict(name="测试源", ok=False, count=0, error="rate_limited")
        with patch.object(service.feeds, "collect_pool", return_value={"statuses": [status], "entries": []}), \
                patch.object(service.llm, "chat_json") as chat:
            result = service.preview_now("morning", settings=config.Settings("key"),
                                         now=datetime(2026, 1, 2, 13, tzinfo=CN))
        self.assertIn("所有渠道采集失败", result["error"])
        self.assertEqual(result["sources"], [status])
        self.assertNotIn("issue", result)
        chat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
