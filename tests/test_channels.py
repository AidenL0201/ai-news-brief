"""Coverage, immutable attribution, and delivery contracts for channel editions."""
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import channels, config, db, digest, feeds, feishu_card, notify, service
from core.editions import Schedule
from test_notify import BOARD


class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.settings = config.parse_settings({"api_key": "test", "selection": {"min_score": 10, "max_items": 1}})
        self.slot = Schedule(self.settings).slot(date(2026, 12, 29), "morning")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", self.root / "news.db"))
        db.init()
        self.enterContext(patch.object(channels.llm, "chat_json", side_effect=RuntimeError("unavailable")))
        self.enterContext(patch.object(service.screening, "screen", side_effect=AssertionError))
        self.enterContext(patch.object(service, "_select", side_effect=AssertionError))

    def row(self, i, **attrs):
        return dict(dict(title="相同标题", source_name="更新", source_id="example", source_kind="release",
                         source_tier="release", summary="仅一处更改", published_at=self.slot.end.isoformat(),
                         url=f"https://github.com/x/y/releases/tag/b{i}", prerelease=True), **attrs)

    def issue(self, entries):
        issue, count = service._edit(dict(entries=entries, status="collected"), self.slot, self.settings)
        self.assertEqual(len(issue["items"]), count)
        return issue

    def test_default_bypasses_quotas_keeps_discovery_and_merges_only_normalized_links(self):
        self.assertEqual(self.settings.selection_mode, "channels")
        self.assertEqual(config.Settings("").selection_mode, "channels")
        with patch.object(feeds, "_fetch_source", return_value=([self.row(i) for i in range(125)], {})):
            result = feeds.collect_pool([dict(url="https://example.org/rss", max_items=1)],
                                        self.slot.start, self.slot.end, limit=None)
        self.assertEqual(len(result["entries"]), 125)
        with patch.object(feeds, "collect_pool") as collect:
            service._collect_entries(self.slot, self.settings)
        self.assertIsNone(collect.call_args.kwargs["limit"])
        lead = self.row(130, title="只有标题", summary="", source_tier="discovery", source_name="媒体")
        issue = self.issue([*result["entries"], lead, dict(lead, url=lead["url"]+"?utm_medium=feed")])
        self.assertEqual(len(issue["items"]), 126)
        self.assertIn("125 条未能", issue["note"])
        self.assertEqual(len({x["title"] for x in issue["items"]}), 2)
        self.assertEqual(digest.validate(issue), issue)
        with self.assertRaises(ValueError):
            digest.validate(dict(issue, layout=None))
        with self.assertRaises(ValueError):
            self.issue([self.row(0, published_at=self.slot.start.isoformat())])

    def test_malformed_model_items_do_not_drop_or_rebind_candidates(self):
        answer = {"items": [dict(id=1, title="保留", summary="只依据原帖", url="https://bad.example",
                                 source="冒名", published_at="2025", channel="伪造"),
                            dict(id=2, title="A", summary="B"), dict(id=2, title="C", summary="D"),
                            dict(id=4, title="D", summary="https://bad.example"),
                            dict(id=999, title="额外", summary="禁止")]}
        post = self.row(9, source_name="聚合", handle="thsottiaux", summary="Something was pressed.",
                        source_kind="json_x", source_tier="priority_x", also_seen_in=["另一个源"])
        with patch.object(channels.llm, "chat_json", return_value=answer) as chat:
            issue = self.issue([self.row(i) for i in range(3)] + [post])
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(len(issue["items"]), 4)
        head = issue["items"][0]
        self.assertEqual(head["channel"], "Tibo · @thsottiaux")
        self.assertEqual(head["url"], post["url"])
        self.assertEqual(head["original"], post["summary"])
        self.assertEqual(head["also"], "另一个源")
        self.assertIn("重置观察", head["label"])
        self.assertEqual(head["title"], "保留")
        self.assertNotIn("bad.example", str(issue))
        self.assertIn("3 条未能", issue["note"])

    def test_publish_archive_markdown_reader_sync_and_idempotence(self):
        (self.root / "reader.html").write_bytes((digest.ROOT / "reader.html").read_bytes())
        self.enterContext(patch.object(digest, "ROOT", self.root))
        self.enterContext(patch.object(config, "load_settings", return_value=self.settings))
        self.enterContext(patch.object(digest.trending, "public_boards", return_value=[]))
        issue = self.issue([self.row(i, title="同名", summary="</script><img src=x>") for i in range(32)])
        old = dict(issue, date="2026-12-28", items=[dict(issue["items"][0], published_at=issue["after"])])
        old.pop("after")
        old.pop("through")
        digest.write_file(digest.issue_path(date(2026, 12, 28), "archive"), json.dumps(old))
        draft = self.root / "draft.json"
        digest.write_file(draft, json.dumps(issue))
        with patch.object(notify, "deliver", return_value={"status": "sent"}) as deliver:
            result = digest.publish(draft, self.slot.due)
            digest.publish(draft, self.slot.due)
        deliver.assert_called_once()
        self.assertEqual(digest.load_issues()[0], issue)
        text = Path(result["daily"]).read_text(encoding="utf-8")
        self.assertEqual(text.count("### "), 32)
        self.assertIn("## 更新", text)
        self.assertNotIn("今日要闻", text)
        self.assertNotIn("</script><img", Path(result["index"]).read_text(encoding="utf-8"))
        db.init()
        db.sync_issues([issue])
        self.assertEqual(db.recent_issues()[0]["items"][0]["channel"], "更新")

    def test_large_feishu_edition_preserves_all_links_and_stops_after_partial_dispatch(self):
        issue = self.issue([self.row(i, summary="摘要很长。" * 34) for i in range(91)])
        pages, template = feishu_card.prepare_pages(issue, "focus", boards=[BOARD])
        self.assertGreater(len(pages), 1)
        self.assertEqual(template, "focus")
        self.assertTrue(all(len(feishu_card.encode(p))+feishu_card.SIGNATURE_BYTES <= 20000 for p in pages))
        self.assertIn("org/tool", str(pages[-1]))
        for row in issue["items"]:
            self.assertEqual(str(pages).count(row["url"] + ")"), 1)
        channel = dict(id="test", type="feishu", enabled=True, webhook="https://example.org/fake")
        with patch.object(notify, "channels", return_value=[channel]), \
                patch.object(notify.feishu, "post", side_effect=[(0, ""), (11246, "拒绝")]) as post, \
                patch.object(notify.feishu.time, "sleep"):
            report = notify.deliver(self.root, issue)
            self.assertEqual(report["status"], "partial")
            self.assertEqual(report["channels"][0]["confirmed"], 1)
            self.assertEqual(notify.deliver(self.root, issue)["status"], "unknown")
            self.assertEqual(post.call_count, 2)

    def test_text_pagination(self):
        issue = self.issue([self.row(i, summary="摘要很长。" * 34) for i in range(45)])
        pages = notify._text_pages(issue, "discord")
        texts = [notify._text(p, "discord", ()) for p in pages]
        self.assertTrue(all(len(t.encode("utf-16-le")) <= 3800 for t in texts))
        self.assertTrue(all(row["url"] in "\n".join(texts) for row in issue["items"]))

    def test_scheduled_issue_and_preview_use_same_unlimited_path(self):
        settings = config.Settings("", schedule_enabled=True, schedule_publish=True)
        self.enterContext(patch.object(service.llm, "load_settings", return_value=settings))
        self.enterContext(patch.object(config, "load_settings", return_value=settings))
        (self.root / "reader.html").write_bytes((digest.ROOT / "reader.html").read_bytes())
        self.enterContext(patch.object(digest, "ROOT", self.root))
        self.enterContext(patch.object(service, "ROOT", self.root))
        sample = dict(entries=[self.row(i, discovery_only=True) for i in range(90)],
                      statuses=[dict(name="更新", ok=True, count=90)])
        with patch.object(feeds, "collect_pool", return_value=sample), \
                patch.object(notify, "deliver", return_value={"status": "sent"}) as send:
            trial = service.preview_now("morning", settings=settings, now=self.slot.end)
            self.assertEqual(len(trial["issue"]["items"]), 90)
            self.assertEqual(db.recent_jobs(), [])
            send.assert_not_called()
            result = service.scheduled_once(self.slot.due)
            self.assertEqual(result["issue"], trial["issue"])
            self.assertIsNone(service.scheduled_once(self.slot.due))
            send.assert_called_once()

    def test_x_text_is_not_given_an_inferred_real_name(self):
        row = self.row(1, handle="levie", source_kind="json_x", source_name="X 合集",
                       source_tier="curated_x", summary="I think agent tooling changes fast.")
        prompt = next(channels._batches([(1, row)]))[0]
        self.assertNotIn("handle", prompt)
        self.assertNotIn("source_name", prompt)
        self.assertEqual(self.issue([row])["items"][0]["source"], "X @levie")

    def test_github_pages_and_long_changelog(self):
        sample = dict(name="v", published_at=self.slot.end.isoformat(), body="a" * 1000+"新增备份")
        releases = [dict(sample, html_url=f"https://github.com/a/b/releases/tag/v{i}") for i in range(101)]
        with patch.object(feeds, "_request_bytes", side_effect=[json.dumps(part).encode()
                          for part in (releases[:100], releases[100:])]) as fetch:
            entries = feeds._github("https://api.github.com/repos/a/b/releases", self.slot.start, self.slot.end,
                                    paginate=True)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(len(entries), 101)
        self.assertIn("新增备份", entries[0]["summary"])
