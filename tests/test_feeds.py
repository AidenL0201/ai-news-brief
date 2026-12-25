"""Tests for feed timestamp normalization."""
from datetime import datetime
import unittest
from unittest.mock import patch

from core import feeds


class FeedTests(unittest.TestCase):
    def test_candidates_use_beijing_time(self):
        xml = b'''<rss><channel><item>
          <title>release</title>
          <link>https://example.org/release</link>
          <pubDate>Fri, 25 Dec 2026 08:59:00 GMT</pubDate>
          <description>summary</description>
        </item></channel></rss>'''
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return xml
        with patch.object(feeds, "urlopen", return_value=Response()):
            rows = feeds.fetch_entries(
                ["https://example.org/feed"],
                datetime.fromisoformat("2026-12-25T07:30:00+08:00"),
                datetime.fromisoformat("2026-12-25T17:30:00+08:00"),
            )
        self.assertEqual(rows[0]["published_at"], "2026-12-25T16:59:00+08:00")


if __name__ == "__main__":
    unittest.main()
