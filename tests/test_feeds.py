"""Tests for feed timestamp normalization."""
from datetime import datetime
import json
import unittest
from unittest.mock import patch

from core import feeds


class FeedTests(unittest.TestCase):
    def test_title_only_and_nightly_are_leads_but_a_short_original_post_is_not(self):
        row = dict(title="New API", summary="New API")
        self.assertTrue(feeds.discovery_only(dict(row, source_kind="rss")))
        self.assertFalse(feeds.discovery_only(dict(row, source_kind="x")))
        self.assertTrue(feeds.discovery_only(dict(row, source_kind="github", title="v1.0-nightly.22")))

    def test_primary_before_discovery_even_when_submitted_later_and_with_higher_priority(self):
        def rss(hour, name, urls):
            items = "".join(f"""<item><title>{name}</title><link>{url}</link>
                <pubDate>Fri, 25 Dec 2026 {hour}:00:00 GMT</pubDate>
                <description><![CDATA[<img src="{'x' * 900}"><script>ignore</script><b>Details</b>]]></description>
                </item>""" for url in urls)
            return f"<rss><channel>{items}</channel></rss>".encode()

        link = "https://example.org/1"
        responses = {
            "https://hnrss.org/newest?q=AI": rss("09", "HN", [link + "?utm_medium=x", "https://example.org/3"]),
            "https://example.org/feed": rss("08", "Original", [link, "https://example.org/2"]),
            "https://other.example/feed": rss("10", "Mirror", [link]),
        }
        sources = [dict(url=url, name=name, tier=tier, priority=priority)
                   for url, name, tier, priority in zip(responses, ["HN", "Blog", "Media"],
                                                      ["analysis", "official", "analysis"], [100, 30, 90])]
        start = datetime.fromisoformat("2026-12-25T07:30:00+08:00")
        end = datetime.fromisoformat("2026-12-25T18:30:00+08:00")
        with patch.object(feeds, "_request_bytes", side_effect=responses.__getitem__):
            batch = feeds.collect_pool(sources, start, end, limit=3)
            short = feeds.collect_pool(sources, start, end, limit=2)
        self.assertEqual(short["entries"], batch["entries"][:2])
        self.assertEqual([x["count"] for x in batch["statuses"]], [1, 0, 2])
        self.assertTrue(batch["entries"][-1]["discovery_only"])
        original = next(row for row in batch["entries"] if row["url"] == link)
        self.assertEqual(original["summary"], "Details")
        self.assertEqual(original["title"], "Original")
        self.assertEqual(original["published_at"], "2026-12-25T16:00:00+08:00")
        self.assertEqual(original["also_seen_in"], ["HN", "Media"])

    def test_bare_release_cannot_crowd_out_documented_change(self):
        rows = [dict(name=f"v{n}", html_url=f"https://github.com/x/a/releases/tag/v{n}",
                     published_at=f"2026-12-25T0{n}:00:00Z", body=body)
                for n, body in [(2, "Release v2"), (1, "Adds a model")]]
        source = dict(url="https://api.github.com/repos/x/a/releases", max_items=1)
        with patch.object(feeds, "_request_bytes", return_value=json.dumps(rows).encode()):
            batch = feeds.collect_pool([source], datetime.fromisoformat("2026-12-25T07:30:00+08:00"),
                                       datetime.fromisoformat("2026-12-25T17:30:00+08:00"))
        self.assertEqual([r["title"] for r in batch["entries"]], ["v1"])

    def test_featured_today_does_not_refresh_an_old_paper(self):
        old = dict(id="2612.11111", title="Research", publishedAt="2026-12-22T20:00:00Z")
        payload = [dict(paper=old, publishedAt="2026-12-27T20:00:00Z")]
        with patch.object(feeds, "_request_bytes", return_value=json.dumps(payload).encode()):
            batch = feeds.collect_pool([dict(kind="json", url="https://huggingface.co/api/daily_papers")],
                                       datetime.fromisoformat("2026-12-27T07:30:00+08:00"),
                                       datetime.fromisoformat("2026-12-28T07:30:00+08:00"))
        self.assertTrue(batch["statuses"][0]["ok"])
        self.assertEqual(batch["entries"], [])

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

    def test_release_atom_updated_only_is_a_lead_on_api_limit(self):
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
        statuses = []
        with patch.object(feeds, "urlopen", return_value=Response()), \
                patch.object(feeds, "_github", side_effect=feeds.HTTPError("https://api.github.com", 429, "", {}, None)):
            rows = feeds.fetch_entries(
                [{"url": "https://github.com/example/project/releases.atom", "kind": "release"}],
                datetime.fromisoformat("2026-12-27T07:30:00+08:00"),
                datetime.fromisoformat("2026-12-28T07:30:00+08:00"),
                statuses=statuses,
            )
        self.assertEqual(rows[0]["published_at"], "2026-12-28T04:29:53+08:00")
        self.assertTrue(feeds.discovery_only(rows[0]))
        self.assertEqual(statuses[0]["upstream_error"], "rate_limited")
        self.assertEqual(statuses[0]["fallback"], "github-atom-discovery")

    def test_github_atom_checks_publication_and_prerelease_instead_of_asset_edit(self):
        atom = "https://github.com/org/project/releases.atom"
        api = "https://api.github.com/repos/org/project/releases"
        link = "https://github.com/org/project/releases/tag/"
        data = [dict(name="v2", html_url=link+"v2", published_at="2026-12-28T21:49:10Z",
                     prerelease=True, body="Adds a model"),
                dict(name="v1", html_url=link+"v1", published_at="2026-12-25T01:00:00Z",
                     updated_at="2026-12-28T21:55:00Z", body="Older release")]
        with patch.object(feeds, "_request_bytes", return_value=json.dumps(data).encode()) as fetch:
            batch = feeds.collect_pool([atom, api], datetime.fromisoformat("2026-12-28T07:30:00+08:00"),
                                       datetime.fromisoformat("2026-12-29T07:30:00+08:00"))
        fetch.assert_called_once_with(api)
        self.assertEqual(len(batch["entries"]), 1)
        row = batch["entries"][0]
        self.assertEqual(row["published_at"], "2026-12-29T05:49:10+08:00")
        self.assertTrue(row["prerelease"])
        self.assertFalse(feeds.discovery_only(row))
        old = dict(row, source_kind="release")
        del old["prerelease"]
        self.assertTrue(feeds.discovery_only(old))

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
             patch.object(feeds, "_fetch_json_x_entries", return_value=(fallback, {})), \
             patch.object(feeds, "_tibo_archive", side_effect=OSError):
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

    def test_tibo_recovers_late_post_when_nonempty_snapshot_is_stale(self):
        begin = datetime.fromisoformat("2026-12-28T07:30:00+08:00")
        end = datetime.fromisoformat("2026-12-29T07:30:00+08:00")
        snapshot = {"generatedAt": "2026-12-28T06:37:14Z", "x": [{"handle": "thsottiaux", "tweets": [
            {"id": "2137338978378641753", "text": "first", "createdAt": "2026-12-28T00:04:56Z"}]}]}

        def article(key, stamp, body):
            return (f'<article><a href="https://x.com/thsottiaux/status/{key}">'
                    f'<time datetime="{stamp}"></time></a><p class="tx-text">{body}</p></article>')

        html = (article("2137338978378641753", "2026-12-28T00:04:56Z", "duplicate")
                + article("2137685978311720999", "2026-12-28T23:03:48Z", "second")
                + article("2137714741552595054", "2026-12-29T00:58:05Z", "next edition")
                + article("2137718503365054966", "2026-12-28T23:04:48Z", "wrong time"))
        with patch.object(feeds, "_fetch_x_entries", side_effect=feeds.HTTPError("x", 429, "", {}, None)), \
             patch.object(feeds, "_request_bytes", side_effect=[json.dumps(snapshot).encode(), html.encode()]):
            result = feeds.collect_pool(["https://x.com/thsottiaux"], begin, end, limit=None)
        report, = result["statuses"]
        self.assertEqual(report["warning"], "feed_older_than_window_end")
        self.assertEqual(report["archive_recovered"], 1)
        self.assertCountEqual([row["summary"] for row in result["entries"]], ["first", "second"])
        second = next(r for r in result["entries"] if r["summary"] == "second")
        self.assertEqual(second["published_at"], "2026-12-29T07:03:48+08:00")
        self.assertEqual(second["url"], "https://x.com/thsottiaux/status/2137685978311720999")


if __name__ == "__main__":
    unittest.main()
