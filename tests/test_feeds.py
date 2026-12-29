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

    def test_old_rss_feed_reports_staleness(self):
        xml = b'''<rss><channel><item>
          <title>old</title>
          <link>https://example.org/old</link>
          <pubDate>Fri, 25 Dec 2026 08:59:00 GMT</pubDate>
        </item></channel></rss>'''
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return xml
        statuses = []
        with patch.object(feeds, "urlopen", return_value=Response()):
            feeds.fetch_entries(
                [{"url": "https://example.org/feed", "kind": "rss"}],
                datetime.fromisoformat("2026-12-27T07:30:00+08:00"),
                datetime.fromisoformat("2026-12-28T07:30:00+08:00"),
                statuses=statuses,
            )
        self.assertEqual(statuses[0]["warning"], "feed_older_than_window_end")

    def test_release_atom_uses_updated_as_release_time(self):
        xml = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <title>release</title>
          <link rel="alternate" href="https://github.com/example/project/releases/tag/v1.0.0" />
          <updated>2026-12-27T20:29:53Z</updated>
          <content>summary</content>
        </entry></feed>'''
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return xml
        with patch.object(feeds, "urlopen", return_value=Response()):
            rows = feeds.fetch_entries(
                [{"url": "https://github.com/example/project/releases.atom", "kind": "release"}],
                datetime.fromisoformat("2026-12-27T07:30:00+08:00"),
                datetime.fromisoformat("2026-12-28T07:30:00+08:00"),
            )
        self.assertEqual(rows[0]["published_at"], "2026-12-28T04:29:53+08:00")

    def test_rss_updated_without_published_is_not_a_candidate(self):
        xml = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <title>updated only</title>
          <link rel="alternate" href="https://example.org/post" />
          <updated>2026-12-27T20:29:53Z</updated>
        </entry></feed>'''
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return xml
        with patch.object(feeds, "urlopen", return_value=Response()):
            rows = feeds.fetch_entries(
                [{"url": "https://example.org/feed.atom", "kind": "rss"}],
                datetime.fromisoformat("2026-12-27T07:30:00+08:00"),
                datetime.fromisoformat("2026-12-28T07:30:00+08:00"),
            )
        self.assertEqual(rows, [])

    def test_huggingface_daily_papers_json_uses_paper_timestamp(self):
        payload = [{
            "paper": {"id": "2612.41052", "title": "A new model paper", "publishedAt": "2026-12-27T20:00:00.000Z",
                      "summary": "Paper summary"},
            "publishedAt": "2026-12-27T20:00:00.000Z",
            "title": "A new model paper",
            "summary": "Paper summary",
        }]
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps(payload).encode()
        with patch.object(feeds, "urlopen", return_value=Response()):
            rows = feeds.fetch_entries(
                [{"url": "https://huggingface.co/api/daily_papers?limit=50", "kind": "json"}],
                datetime.fromisoformat("2026-12-27T07:30:00+08:00"),
                datetime.fromisoformat("2026-12-28T07:30:00+08:00"),
            )
        self.assertEqual(rows[0]["url"], "https://huggingface.co/papers/2612.41052")
        self.assertEqual(rows[0]["published_at"], "2026-12-28T04:00:00+08:00")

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

    def test_follow_builders_uses_latest_tweet_for_staleness(self):
        payload = {
            "generatedAt": "2026-12-27T06:26:12.000Z",
            "x": [{"handle": "thsottiaux", "tweets": [{
                "id": "2136595292728484104",
                "text": "A reset is landing today.",
                "createdAt": "2026-12-27T22:49:48.000Z",
            }]}],
        }
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps(payload).encode()

        statuses = []
        with patch.object(feeds, "urlopen", return_value=Response()):
            feeds.fetch_entries(
                [{"id": "follow-builders-x", "url": feeds.FOLLOW_BUILDERS_X_FEED,
                  "kind": "json_x"}],
                datetime.fromisoformat("2026-12-27T07:30:00+08:00"),
                datetime.fromisoformat("2026-12-28T07:30:00+08:00"),
                statuses=statuses,
            )
        self.assertNotIn("warning", statuses[0])
        self.assertEqual(statuses[0]["latest_tweet_at"], "2026-12-28T06:49:48+08:00")

    def test_x_rate_limit_falls_back_to_follow_builders(self):
        fallback = [{
            "title": "A reset is landing",
            "url": "https://x.com/thsottiaux/status/2136595292728484104",
            "handle": "thsottiaux",
            "published_at": "2026-12-28T06:49:48+08:00",
            "summary": "A reset is landing today.",
        }]
        statuses = []
        with patch.object(feeds, "_fetch_x_entries", side_effect=feeds.HTTPError(
                "https://syndication.twitter.com", 429, "rate limited", {}, None)), \
             patch.object(feeds, "_fetch_json_x_entries", return_value=(fallback, {})):
            rows = feeds.fetch_entries(
                [{"id": "x-thsottiaux", "name": "Tibo · @thsottiaux",
                  "url": "https://x.com/thsottiaux", "kind": "x", "tier": "priority_x"}],
                datetime.fromisoformat("2026-12-28T00:00:00+08:00"),
                datetime.fromisoformat("2026-12-28T07:30:00+08:00"),
                statuses=statuses,
            )
        self.assertEqual(rows[0]["handle"], "thsottiaux")
        self.assertEqual(statuses[0]["ok"], True)
        self.assertEqual(statuses[0]["fallback"], "follow-builders-x")
        self.assertEqual(statuses[0]["upstream_error"], "rate_limited")


if __name__ == "__main__":
    unittest.main()
