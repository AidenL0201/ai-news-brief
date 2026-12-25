"""Tests for configuration and archive synchronization."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import config, db


class ConfigAndSyncTests(unittest.TestCase):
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

    def test_sync_two_issues_to_sqlite(self):
        issues = [{"date": f"2026-01-0{i}", "items": [{"title": f"标题{i}", "category": "开源与研究", "summary": "事实", "impact": "影响", "source": "来源", "url": f"https://example.org/{i}", "published_at": f"2026-01-0{i}T07:00:00+08:00"}]} for i in range(1, 4)]
        self.assertEqual(db.sync_issues(issues, limit=2, before="2026-01-03"), ["2026-01-02", "2026-01-01"])
        self.assertEqual([x["date"] for x in db.recent_issues(2)], ["2026-01-02", "2026-01-01"])


if __name__ == "__main__":
    unittest.main()
