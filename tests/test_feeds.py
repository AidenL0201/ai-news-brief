"""Tests for feed timestamp normalization."""
from datetime import datetime
import json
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

    def test_public_x_timeline_is_normalized(self):
        payload = {
            "props": {"pageProps": {"timeline": {"entries": [{"content": {"tweet": {
                "id_str": "2136265656760963331",
                "created_at": "Fri Dec 25 00:59:57 +0000 2026",
                "full_text": "Qwen Audio 3.1 Realtime Flash costs $0.49 per hour.",
                "user": {"screen_name": "ArtificialAnlys"},
            }}}]}}}
        }
        html = ('<html><script id="__NEXT_DATA__" type="application/json">'
                + json.dumps(payload) + '</script></html>').encode()

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return html

        with patch.object(feeds, "urlopen", return_value=Response()):
            rows = feeds.fetch_entries(
                ["https://x.com/ArtificialAnlys"],
                datetime.fromisoformat("2026-12-25T07:30:00+08:00"),
                datetime.fromisoformat("2026-12-25T17:30:00+08:00"),
            )
        self.assertEqual(rows[0]["url"], "https://x.com/ArtificialAnlys/status/2136265656760963331")
        self.assertEqual(rows[0]["published_at"], "2026-12-25T08:59:57+08:00")

    def test_follow_builders_json_captures_tibo(self):
        payload = {
            "generatedAt": "2026-12-26T06:26:12.000Z",
            "x": [{"name": "Thibault Sottiaux", "handle": "thsottiaux", "tweets": [{
                "id": "2136595292728484104",
                "text": "Mostly propagated. Second reset landing tomorrow by 4pm PST.",
                "createdAt": "2026-12-25T22:49:48.000Z",
                "url": "https://x.com/thsottiaux/status/2136595292728484104",
            }]}],
        }
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps(payload).encode()

        with patch.object(feeds, "urlopen", return_value=Response()):
            rows = feeds.fetch_entries(
                [{"id": "follow-builders-x", "name": "Follow Builders X精选",
                  "url": feeds.FOLLOW_BUILDERS_X_FEED, "kind": "json_x", "tier": "curated_x"}],
                datetime.fromisoformat("2026-12-25T07:30:00+08:00"),
                datetime.fromisoformat("2026-12-26T07:30:00+08:00"),
            )
        self.assertEqual(rows[0]["url"], "https://x.com/thsottiaux/status/2136595292728484104")
        self.assertEqual(rows[0]["source_tier"], "curated_x")


if __name__ == "__main__":
    unittest.main()
