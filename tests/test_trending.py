"""Regression tests for GitHub ranking snapshots and independently dated Releases."""
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from core import config, db, digest, feeds, notify, service, trending
from core.editions import Schedule
from test_news import article


def card(repo, growth="1,234 stars today", description="小工具 &amp; CLI"):
    return f"""<article class="Box-row extra">
        <a href="/login">Sign in</a><h2><a href="/{repo}">project</a></h2>
        <p>{description}</p><span itemprop="programmingLanguage"> Python </span>
        <a href="/{repo}/stargazers"><svg></svg>12,345</a><a href="/{repo}/forks">6,789</a>
        <span><svg></svg>{growth}</span></article>"""


SPEC = dict(id="rank", name="custom-name", kind="github_trending", tier="release", enabled=True,
            url="https://github.com/trending?since=daily", max_items=2)
PAGE = (card("org/old") + card("org/tool", "9,999 stars today") + card("org/skipped")).encode()


class ParsingTests(unittest.TestCase):
    def test_stats_and_ranking(self):
        for growth in ("1,234 stars today", "1,234 stars this week", "1,234 stars this month"):
            items, errors = trending.parse(card("org/cli", growth))
            self.assertEqual(errors, 0)
            self.assertEqual(items[0], dict(repo="org/cli", rank=1, description="小工具 & CLI",
                                            language="Python", stars=12345, forks=6789, stars_period=1234,
                                            url="https://github.com/org/cli"))

    def test_missing_fields_duplicates_and_untrusted_links(self):
        page = card("Org/Cli") + card("org/cli") + card("../bad") + card("org/..")
        page += '<article class="Box-row"><h2><a href="https://bad.example/x/y">X</a></h2></article>'
        page += '<article class="Box-row"><h2><a href="/org/.github">ok</a></h2></article>'
        items, errors = trending.parse(page)
        self.assertEqual(errors, 4)
        self.assertEqual([x["rank"] for x in items], [1, 6])
        self.assertIsNone(items[1]["stars_period"])
        self.assertIsNone(items[1]["stars"])
        self.assertEqual(items[1]["language"], "")
        with self.assertRaises(ValueError):
            trending.parse("<h1>Sign in</h1>")
        self.assertEqual(trending.parse("There are no trending repositories"), ([], 0))
        self.assertEqual(trending.parse("It looks like we don’t have any trending repositories for Go."), ([], 0))
        html = "<title>Trending  repositories on GitHub today · GitHub</title>" + card("org/wrong")
        with self.assertRaises(trending.UnknownLanguage):
            trending.parse(html, "pythoon")
        self.assertEqual(len(trending.parse(html)[0]), 1)

    def test_config_defaults_and_urls(self):
        default = trending.configured(config.Settings(""))
        self.assertEqual(list(default), [SPEC["url"]])
        self.assertEqual(default[SPEC["url"]]["max_items"], 10)
        example = json.loads((config.ROOT / "config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(trending.configured(config.parse_settings(example)), default)
        self.assertEqual(trending.configured(config.parse_settings({"news_sources": []})), {})
        self.assertEqual(trending.configured(config.Settings("", rss_urls=("https://example.org/rss",))), {})
        for lang, slug in (("C++", "c++"), ("C#", "c%23"), ("Python", "python")):
            url = f"https://github.com/trending/{slug}?since=weekly"
            self.assertEqual(trending.normalize(dict(SPEC, since="weekly", language=lang))["url"], url)
            self.assertEqual(trending.options({"url": url}), ("weekly", lang.lower()))
        for extra in (dict(url="http://github.com/trending"), dict(url="https://github.com@other.org/trending"),
                      dict(url="https://github.com/trending/developers"), dict(url=SPEC["url"] + "&key=value"),
                      dict(language="../evil"), dict(language=False), dict(since="yearly")):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                config.parse_settings({"news_sources": [dict(SPEC, **extra)]})


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", root / "test.db"))
        self.enterContext(patch.object(service, "ROOT", root))
        (root / "reader.html").write_bytes((digest.ROOT / "reader.html").read_bytes())
        self.enterContext(patch.object(digest, "ROOT", root))
        db.init()
        self.settings = config.Settings("", news_sources=(SPEC,))
        self.slot = Schedule(self.settings).slot(date(2026, 1, 2), "morning")

    def collect(self, fetch):
        with patch.object(feeds, "_request_bytes", side_effect=fetch) as requests:
            batch = service.collect(settings=self.settings, slot=self.slot, now=self.slot.end)
        return batch, requests

    def test_board_and_release_times_are_independent(self):
        def fetch(url):
            if url == SPEC["url"]:
                return PAGE
            repo = url.split("/")[-2]
            release = dict(name="v1", body="A real feature.", html_url=f"https://github.com/org/{repo}/releases/tag/v1")
            if repo == "old":
                return json.dumps([dict(release, published_at=self.slot.start.isoformat())]).encode()
            return json.dumps([dict(release, published_at=self.slot.end.isoformat()),
                               dict(release, draft=True, published_at=self.slot.end.isoformat(), html_url="https://bad/"),
                               dict(release, published_at=None)]).encode()

        batch, requests = self.collect(fetch)
        self.assertEqual(requests.call_count, 3)
        board = batch["statuses"][0]["trending"]
        self.assertEqual([r["repo"] for r in board["items"]], ["org/old", "org/tool"])
        self.assertEqual(batch["entry_count"], 1)
        row = batch["entries"][0]
        self.assertEqual(row["trending"]["rank"], 2)
        self.assertEqual(row["published_at"], self.slot.end.isoformat())
        self.assertEqual(row["url"], "https://github.com/org/tool/releases/tag/v1")
        self.assertEqual(len(trending.public_boards(self.settings)[0]["items"]), 2)
        answer = {"items": [dict(candidate_id=1, title="新版本", category=digest.TOPICS[0],
                                 summary="实质更新", impact="开发者可以使用。")]}
        with patch.object(feeds, "_request_bytes", side_effect=AssertionError), \
                patch.object(service.llm, "chat_json", return_value=answer) as chat:
            result = service.select_batch(batch["id"], settings=self.settings, now=self.slot.end)
        candidates = json.loads(chat.call_args.args[0][1]["content"])["candidates"]
        self.assertEqual([r["trending"]["repo"] for r in candidates], ["org/tool"])
        self.assertEqual(result["issue"]["items"][0]["url"], row["url"])

    def test_rate_limit_retains_board_but_does_not_make_news(self):
        def fetch(url):
            if url == SPEC["url"]:
                return PAGE
            raise HTTPError(url, 403, "private-details", {"X-RateLimit-Remaining": "0"}, None)

        batch, _ = self.collect(fetch)
        self.assertEqual(batch["status"], "partial")
        self.assertEqual(batch["entries"], [])
        self.assertEqual(batch["statuses"][0]["release_errors"]["org/old"], "rate_limited")
        self.assertNotIn("private-details", str(batch))
        self.assertEqual(len(trending.public_boards(self.settings)[0]["items"]), 2)
        with self.assertRaises(service.PoolError):
            service.select_batch(batch["id"], settings=self.settings, now=self.slot.end)

    def test_cache_survives_failure_and_does_not_rewrite_batch(self):
        batch, _ = self.collect(lambda url: PAGE if url == SPEC["url"] else b"[]")
        self.assertEqual(batch["status"], "collected")
        self.assertEqual(batch["entries"], [])
        with patch.object(feeds, "_request_bytes", return_value=b"<h1>Unknown page</h1>") as request:
            result = service.refresh_trending(settings=self.settings)
        request.assert_called_once_with(SPEC["url"])
        self.assertEqual(result["errors"][0]["error"], "invalid_trending_page")
        self.assertTrue(result["boards"][0]["failed"])
        self.assertEqual(len(result["boards"][0]["items"]), 2)
        with patch.object(feeds, "_request_bytes", return_value=card("org/new").encode()):
            fresh = service.refresh_trending(settings=self.settings)["boards"][0]
        self.assertFalse(fresh["failed"])
        self.assertEqual(fresh["items"][0]["repo"], "org/new")
        self.assertEqual(db.source_pool(batch["id"]), batch)
        self.assertEqual(len(db.recent_source_pools()), 1)
        self.assertFalse(db.recent_jobs())

    def test_published_webhook_adds_cached_boards_only_for_opted_in_channels(self):
        root = digest.ROOT
        channels = [dict(id="extended", type="webhook", enabled=True, include_trending=True,
                         webhook="https://example.org/extended"),
                    dict(id="existing", type="webhook", enabled=True, webhook="https://example.org/existing")]
        settings = {"news_sources": [SPEC], "notifications": channels}
        (root / "config.json").write_text(json.dumps(settings), encoding="utf-8")
        draft = root / "draft.json"
        issue = dict(self.slot.metadata(), items=[article(self.slot.day)], note="编辑备注")
        draft.write_text(json.dumps(issue), encoding="utf-8")
        with patch.object(config, "ROOT", root), patch.object(notify, "_post", return_value=(200, "")) as post:
            with patch.object(feeds, "_request_bytes", return_value=PAGE):
                service.refresh_trending(settings=self.settings)
            with patch.object(feeds, "_request_bytes", return_value=b"bad html"):
                service.refresh_trending(settings=self.settings)
            post.assert_not_called()
            self.assertEqual(digest.publish(draft, self.slot.due)["notifications"]["status"], "sent")
            self.assertEqual(digest.publish(draft, self.slot.due)["notifications"]["status"], "skipped")
        self.assertEqual(post.call_count, 2)
        _, extended = post.call_args_list[0].args
        _, existing = post.call_args_list[1].args
        board, = extended.pop("trending")
        self.assertEqual(extended, existing)
        self.assertEqual(set(existing), {"title", "edition", "date", "items", "note"})
        self.assertEqual([row["repo"] for row in board["items"]], ["org/old", "org/tool"])
        self.assertEqual(board["items"][0]["url"], "https://github.com/org/old")
        self.assertTrue(board["fetched_at"])
        self.assertTrue(board["failed"])
        self.assertNotIn("trending", digest.load_issues()[0])

    def test_distinct_filters_disabled_sources_and_safe_offline_html(self):
        other = dict(SPEC, id="second", since="monthly", language="go", max_items=1)
        settings = config.Settings("", news_sources=(SPEC, other, dict(SPEC, id="off", enabled=False, language="rust")))
        html = (card("org/a", description="&lt;/script&gt;&lt;img src=x&gt;") + card("org/b")).encode()
        with patch.object(feeds, "_request_bytes", return_value=html) as fetch:
            boards = service.refresh_trending(settings=settings)["boards"]
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual([len(x["items"]) for x in boards], [2, 1])
        self.assertEqual(boards[1]["url"], "https://github.com/trending/go?since=monthly")
        digest.write_reader([], boards)
        page = (digest.ROOT / "index.html").read_text(encoding="utf-8")
        for text in ("custom-name", "</script><img src=x>", "__TRENDING_VIEW__", "__NEWS_DATA__"):
            self.assertNotIn(text, page)
        self.assertIn("org/a", page)
        self.assertEqual(trending.public_boards(config.Settings("", source_pool_enabled=False)), [])
        with self.assertRaises(service.PoolError):
            service.refresh_trending(settings=config.Settings("", news_sources=(dict(SPEC, enabled=False),)))

    def test_overlap_with_fixed_release_source_is_fetched_and_counted_once(self):
        fixed = dict(id="fixed", name="Fixed", priority=100, kind="github",
                     url="https://api.github.com/repos/org/tool/releases")
        settings = config.Settings("", news_sources=(SPEC, fixed, dict(SPEC, id="weekly", since="weekly")))
        release = dict(name="v2", html_url="https://github.com/org/tool/releases/tag/v2",
                       published_at=self.slot.end.isoformat())
        with patch.object(feeds, "_request_bytes", side_effect=lambda url: card("org/tool").encode()
                          if url.startswith(trending.BASE) else json.dumps([release]).encode()) as fetch:
            batch = service.collect(settings=settings, slot=self.slot, now=self.slot.end)
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(batch["entry_count"], 1)
        self.assertEqual(batch["entries"][0]["title"], "v2")
        self.assertEqual(len(trending.public_boards(settings)), 2)

    def test_invalid_release_cannot_poison_board_or_pool(self):
        release = dict(name="v2", html_url="https://bad.example/release", published_at=self.slot.end.isoformat())
        batch, _ = self.collect(lambda url: PAGE if url == SPEC["url"] else json.dumps([release]).encode())
        self.assertFalse(batch["entries"])
        self.assertEqual(batch["status"], "partial")
        self.assertEqual(len(trending.public_boards(self.settings)[0]["items"]), 2)

    def test_bad_filter_is_not_reported_as_a_successful_empty_board(self):
        settings = config.Settings("", news_sources=(dict(SPEC, language="pythoon"),))
        html = b"<title>Trending  repositories on GitHub today</title>" + PAGE
        with patch.object(feeds, "_request_bytes", return_value=html):
            board = service.refresh_trending(settings=settings)["boards"][0]
        self.assertTrue(board["unknown_language"])
        self.assertTrue(board["failed"])
        self.assertEqual(board["items"], [])

    def test_duplicate_boards_keep_the_larger_snapshot(self):
        smaller = dict(SPEC, id="short", max_items=1)
        settings = config.Settings("", news_sources=(SPEC, smaller))
        with patch.object(feeds, "_request_bytes", side_effect=lambda url: PAGE if url == SPEC["url"] else b"[]"):
            batch = service.collect(settings=settings, slot=self.slot, now=self.slot.end)
        self.assertEqual([len(s["trending"]["items"]) for s in batch["statuses"]], [2, 1])
        self.assertEqual([len(b["items"]) for b in trending.public_boards(settings)], [2])
