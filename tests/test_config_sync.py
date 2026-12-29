"""Tests for configuration and archive synchronization."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from datetime import date

from core import config, db


class ConfigAndSyncTests(unittest.TestCase):
    def test_example_and_builtin_sources_are_identical_and_unique(self):
        example = json.loads((config.ROOT / "config.example.json").read_text(encoding="utf-8"))
        defaults = list(config.DEFAULT_NEWS_SOURCES)
        self.assertEqual(defaults, example["source_pool"]["sources"])
        self.assertEqual(len(defaults), len({row["id"].lower() for row in defaults}))
        self.assertEqual(len(defaults), len({row["url"] for row in defaults}))
        for row in defaults:
            config.source_options({}, row)
        self.assertEqual(config.parse_settings(example).selection_min_score, 7)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "test.db"
        self.config_path = self.root / "config.json"
        self.config_path.write_text(json.dumps({"api_key": "x", "news_sources": []}), encoding="utf-8")
        self.db_patch = patch.object(db, "DB_PATH", self.db_path)
        self.db_patch.start()
        db.init()

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_add_source_is_configurable_and_duplicate_safe(self):
        result = config.add_news_source({"id": "custom", "name": "自定义", "url": "https://example.org/feed.xml"}, self.root)
        self.assertTrue(result["enabled"])
        self.assertEqual(config.source_configs(self.root)[0]["id"], "custom")
        with self.assertRaises(ValueError):
            config.add_news_source({"id": "custom", "name": "重复", "url": "https://example.org/2.xml"}, self.root)

    def test_source_pool_is_the_active_collection_layer(self):
        cfg = {
            "api_key": "x",
            "source_pool": {
                "enabled": True,
                "max_candidates": 23,
                "default_max_items": 5,
                "sources": [{"id": "pool", "name": "池内来源", "url": "https://example.org/pool.xml", "enabled": True},
                            {"id": "off", "name": "停用来源", "url": "https://example.org/off.xml", "enabled": False}],
            },
            "selection": {"min_items": 2, "max_items": 7},
            "news_sources": [{"id": "legacy", "name": "旧来源", "url": "https://example.org/legacy.xml", "enabled": True}],
        }
        self.config_path.write_text(json.dumps(cfg), encoding="utf-8")
        settings = config.parse_settings(cfg)
        self.assertTrue(settings.source_pool_enabled)
        self.assertEqual(settings.source_pool_max_candidates, 23)
        self.assertEqual(settings.source_pool_default_max_items, 5)
        self.assertEqual(settings.selection_min_items, 2)
        self.assertEqual(settings.selection_max_items, 7)
        self.assertEqual([x["id"] for x in settings.news_sources], ["pool"])
        self.assertEqual([x["id"] for x in config.source_configs(self.root)], ["pool", "off"])
        result = config.add_news_source({"id": "new", "name": "新来源", "url": "https://example.org/new.xml"}, self.root)
        self.assertEqual(result["id"], "new")
        self.assertEqual([x["id"] for x in config.source_configs(self.root)], ["pool", "off", "new"])

    def test_sync_two_issues_to_sqlite(self):
        issues = [{"date": f"2026-01-0{i}", "items": [{"title": f"标题{i}", "category": "开源与研究", "summary": "事实", "impact": "影响", "source": "来源", "url": f"https://example.org/{i}", "published_at": f"2026-01-0{i}T07:00:00+08:00"}]} for i in range(1, 4)]
        self.assertEqual(db.sync_issues(issues, limit=2, before="2026-01-03"), ["2026-01-02", "2026-01-01"])
        self.assertEqual([x["date"] for x in db.recent_issues(2)], ["2026-01-02", "2026-01-01"])

    def test_source_pool_batch_round_trip(self):
        from core.editions import Schedule
        slot = Schedule(config.Settings("key")).slot(date(2026, 1, 2), "morning")
        entries = [{"title": "池内候选", "url": "https://example.org/a",
                    "published_at": slot.end.isoformat(), "summary": "事实",
                    "source_id": "pool", "source_name": "池", "source_tier": "official"}]
        statuses = [{"id": "pool", "name": "池", "url": "https://example.org/feed",
                     "kind": "rss", "ok": True, "count": 1}]
        batch_id = db.save_source_pool(slot, entries, statuses)
        batch = db.source_pool(batch_id)
        self.assertEqual(batch["issue_key"], slot.key)
        self.assertEqual(batch["entries"], entries)
        self.assertEqual(batch["statuses"][0]["ok"], True)


if __name__ == "__main__":
    unittest.main()
