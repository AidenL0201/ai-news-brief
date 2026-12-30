"""Coverage, immutable attribution, and delivery contracts for channel editions."""
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import channels, config, db, digest, editorial, feeds, feishu_card, notify, service
from core.editions import Schedule
from test_notify import BOARD


class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.settings = config.Settings("test")
        self.slot = Schedule(self.settings).slot(date(2026, 12, 29), "morning")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", self.root / "news.db"))
        db.init()
        self.enterContext(patch.object(channels.llm, "chat_json", side_effect=RuntimeError("unavailable")))

    def row(self, i, **attrs):
        return dict(dict(title="相同标题", source_name="更新", source_id="example", source_kind="release",
                         source_tier="release", summary="仅一处更改", published_at=self.slot.end.isoformat(),
                         url=f"https://github.com/x/y/releases/tag/b{i}", prerelease=True), **attrs)

    def issue(self, entries):
        issue, editing = service._edit(dict(entries=entries, status="collected"), self.slot, self.settings)
        self.assertEqual(len(issue["items"]), editing["included"])
        return issue

    def test_keeps_every_distinct_link_including_title_only_posts(self):
        with patch.object(feeds, "_fetch_source", return_value=([self.row(i) for i in range(125)], {})):
            result = feeds.collect_pool([dict(url="https://example.org/rss")],
                                        self.slot.start, self.slot.end)
        self.assertEqual(len(result["entries"]), 125)
        with patch.object(feeds, "collect_pool") as collect:
            service._collect_entries(self.slot, self.settings)
        collect.assert_called_once_with(self.settings.active_sources(), self.slot.start, self.slot.end)
        lead = self.row(130, title="只有标题", summary="", source_tier="discovery", source_name="媒体")
        issue = self.issue([*result["entries"], lead, dict(lead, url=lead["url"]+"?utm_medium=feed")])
        self.assertEqual(len(issue["items"]), 126)
        self.assertEqual(issue["selection"], [])
        self.assertEqual(sum("原文摘录" in row["label"] for row in issue["items"]), 125)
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
        self.assertEqual(chat.call_count, 2)
        self.assertEqual(chat.call_args.args[0][0]["content"], channels.LEAD_INSTRUCTIONS)
        self.assertEqual(len(issue["items"]), 4)
        head = issue["items"][0]
        self.assertEqual(head["channel"], "Tibo · @thsottiaux")
        self.assertEqual(head["url"], post["url"])
        self.assertEqual(head["original"], post["summary"])
        self.assertEqual(head["also"], "另一个源")
        self.assertIn("重置观察", head["label"])
        self.assertEqual(head["title"], "保留")
        self.assertNotIn("bad.example", str(issue))
        self.assertEqual(sum("原文摘录" in r["label"] for r in issue["items"]), 3)
        self.assertNotIn("3 条未能", issue["note"])

    def test_lead_uses_this_issue_and_rejects_bad_copy_without_losing_stories(self):
        lead = "桌面端支持离线归档，推理工具也加入了适用于移动设备的低功耗模式。"
        entries = [self.row(i, source_kind="rss", source_name=name, title=title, prerelease=False,
                            source_tier="official", url=f"https://example.org/{i}")
                   for i, (name, title) in enumerate([("桌面", "桌面端支持离线归档"), ("推理", "推理工具加入低功耗模式")])]
        edits = {"items": [dict(id=i, title=row["title"], summary="移动设备的新功能")
                           for i, row in enumerate(entries, 1)]}
        with patch.object(channels.llm, "chat_json", side_effect=[edits, {}, {"lead": lead}]) as chat:
            issue = self.issue(entries)
        self.assertEqual(issue["note"], lead)
        self.assertIn("推理工具加入低功耗模式", chat.call_args.args[0][1]["content"])
        for bad in (None, {}, {"lead": "<at id=all>" + lead}, {"lead": lead + "提升 300 倍。"},
                    {"lead": "【测试】" + lead}, {"lead": lead * 10}, RuntimeError()):
            with patch.object(channels.llm, "chat_json", side_effect=[edits, {}, bad]):
                fallback = self.issue(entries)
            self.assertEqual(fallback["note"], "桌面端支持离线归档。推理工具加入低功耗模式。")
            self.assertEqual(fallback["items"], issue["items"])

    def test_lead_cannot_turn_an_ambiguous_post_into_a_confirmed_reset(self):
        post = self.row(1, handle="thsottiaux", summary="Something was pressed.",
                        source_kind="json_x", title="Tibo 分享新动态")
        issue = self.issue([post])
        for wording in ("确认额度已经重置", "未确认额度重置"):
            lead = f"Tibo 称有人按下了某个东西，{wording}，具体细节仍有待说明。"
            with patch.object(channels.llm, "chat_json", return_value={"lead": lead}):
                result = channels._lead(issue["items"], self.settings)
            self.assertEqual(result == lead, wording.startswith("未"))

    def test_default_delivery_opens_first_three_selected_sections(self):
        issue = self.issue([self.row(i, source_name=f"栏目{i//2}") for i in range(10)])
        issue["selection"] = [dict(id=i+1, section=list(editorial.LIMITS)[1+i//2]) for i in range(10)]
        channel = dict(id="test", type="feishu", enabled=True, webhook="https://example.org/fake")
        with patch.object(notify, "channels", return_value=[channel]), \
                patch.object(notify.feishu, "post", return_value=(0, "")) as post:
            result = notify.deliver(self.root, issue)["channels"][0]
        self.assertEqual(result["template"], "headlines")
        self.assertFalse(result["test_mode"])
        card = json.loads(post.call_args.args[1])["card"]
        self.assertEqual(card["header"]["subtitle"]["content"], issue["date"])
        self.assertNotIn("【测试】", str(card))
        lead, *panels = card["body"]["elements"]
        self.assertIn(issue["note"], lead["content"])
        self.assertEqual([x["expanded"] for x in panels], [True, True, True, False, False])
        self.assertNotIn("仅一处更改", str(panels))
        self.assertTrue(all(len(p["elements"]) == 2 for p in panels))

    def test_operator_revision_keeps_original_claim_and_cannot_repeat(self):
        (self.root / "reader.html").write_bytes((digest.ROOT / "reader.html").read_bytes())
        self.enterContext(patch.object(digest, "ROOT", self.root))
        self.enterContext(patch.object(config, "load_settings", return_value=self.settings))
        self.enterContext(patch.object(digest.trending, "public_boards", return_value=[]))
        issue = self.issue([self.row(1, prerelease=False)])
        draft = self.root / "draft.json"
        digest.write_file(draft, json.dumps(dict(issue, _revised=True)))
        channel = dict(id="test", type="feishu", enabled=True, webhook="https://example.org/fake")
        original = self.root / ".notify" / "test" / f"{self.slot.key}.state"
        original.parent.mkdir(parents=True)
        original.write_bytes(b"pending")
        with patch.object(notify, "channels", return_value=[channel]), \
                patch.object(notify.feishu, "post", return_value=(0, "")) as post:
            self.assertEqual(notify.deliver(self.root, dict(issue, _revised=True))["status"], "unknown")
            original.write_bytes(b"sent")
            self.assertNotIn("_revised", digest.validate(digest.read_json(draft)))
            result = digest.publish(draft, self.slot.due, revised=True)["notifications"]
            self.assertEqual(result["status"], "sent")
            self.assertFalse(result["channels"][0]["test_mode"])
            self.assertEqual(digest.publish(draft, self.slot.due, revised=True)["notifications"]["status"], "skipped")
            self.assertEqual(notify.deliver(self.root, dict(issue, _revised=True))["status"], "already_sent")
            self.assertEqual(notify.deliver(self.root, issue)["status"], "already_sent")
            post.assert_called_once()
            self.assertNotIn("【测试】", post.call_args.args[1].decode())
        self.assertEqual(original.read_bytes(), b"sent")
        self.assertEqual(original.with_name(f"{self.slot.key}-revised.state").read_bytes(), b"sent")

    def test_explicit_reissue_once_for_existing_and_new_bots(self):
        self.enterContext(patch.object(digest, "ROOT", self.root))
        self.enterContext(patch.object(config, "load_settings", return_value=self.settings))
        issue = self.issue([self.row(1, prerelease=False)])
        draft = self.root / "draft.json"
        digest.write_file(draft, json.dumps(dict(issue, _reissue="untrusted")))
        self.assertNotIn("_reissue", digest.validate(digest.read_json(draft)))
        archive = digest.issue_path(self.slot.day, "archive")
        digest.write_file(archive, json.dumps(issue))
        before = archive.read_bytes()
        bots = [dict(id=name, type="feishu", enabled=True, webhook=f"https://example.org/{name}")
                for name in ("main", "new1", "new2")]
        markers = self.root / ".notify"
        (markers / "main").mkdir(parents=True)
        for suffix in ("", "-revised"):
            (markers / "main" / f"{self.slot.key}{suffix}.state").write_bytes(b"sent")
        with patch.object(notify, "channels", return_value=bots), \
                patch.object(notify.feishu, "post", return_value=(0, "")) as post:
            result = digest.publish(draft, self.slot.due, reissue="reader")["notifications"]
            self.assertEqual([x["status"] for x in result["channels"]], ["sent"] * 3)
            self.assertEqual([c.args[0] for c in post.call_args_list], [c["webhook"] for c in bots])
            self.assertTrue(all("【测试】" not in c.args[1].decode() for c in post.call_args_list))
            with self.assertRaisesRegex(ValueError, "已登记"):
                digest.publish(draft, self.slot.due, reissue="reader")
            self.assertEqual(notify.deliver(self.root, issue)["status"], "already_sent")
            self.assertEqual(post.call_count, 3)
        self.assertEqual(archive.read_bytes(), before)
        receipt = markers / ".reissues" / f"{self.slot.key}-reissue-reader.json"
        self.assertEqual(digest.read_json(receipt)["channels"], result["channels"])
        self.assertNotIn("example.org", receipt.read_text(encoding="utf-8"))
        for suffix in ("", "-revised", "-reissue-reader"):
            self.assertEqual((markers / "main" / f"{self.slot.key}{suffix}.state").read_bytes(), b"sent")

    def test_reissue_requires_unchanged_archive_and_never_retries_a_failed_request(self):
        self.enterContext(patch.object(digest, "ROOT", self.root))
        self.enterContext(patch.object(config, "load_settings", return_value=self.settings))
        issue = self.issue([self.row(1)])
        archive = digest.issue_path(self.slot.day, "archive")
        draft = self.root / "draft.json"
        digest.write_file(draft, json.dumps(issue))
        deliver = self.enterContext(patch.object(notify, "deliver", return_value={"status": "unknown"}))
        with self.assertRaisesRegex(ValueError, "当期"):
            digest.publish(draft, self.slot.due, reissue="reader")
        self.assertFalse(archive.exists())
        digest.write_file(archive, json.dumps(issue))
        with self.assertRaisesRegex(ValueError, "批次"):
            digest.publish(draft, self.slot.due, reissue="../reader")
        digest.write_file(draft, json.dumps(dict(issue, note="另一份导读")))
        with self.assertRaisesRegex(ValueError, "归档不同"):
            digest.publish(draft, self.slot.due, reissue="reader")
        deliver.assert_not_called()
        digest.write_file(draft, json.dumps(issue))
        self.assertEqual(digest.publish(draft, self.slot.due, reissue="reader")["notifications"]["status"], "unknown")
        with self.assertRaisesRegex(ValueError, "已登记"):
            digest.publish(draft, self.slot.due, reissue="reader")
        deliver.assert_called_once()

    def test_compact_headlines_preserve_every_link_and_shared_label(self):
        issue = self.issue([self.row(i, source_name=f"栏目{i//10}") for i in range(40)])
        full = feishu_card.build(issue, "headlines")
        full["card"]["body"]["elements"].append(feishu_card._board_panel(BOARD))
        with patch.object(feishu_card, "MAX_BYTES", len(feishu_card.encode(full))):
            pages, _ = feishu_card.prepare_pages(issue, "headlines", boards=[BOARD])
            self.assertEqual(len(pages), 1)
            self.assertLessEqual(len(feishu_card.encode(pages[0])) + feishu_card.SIGNATURE_BYTES,
                                 feishu_card.MAX_BYTES)
        lead, *panels, board = pages[0]["card"]["body"]["elements"]
        self.assertEqual([p["expanded"] for p in panels], [True, True, True, False])
        self.assertIn(issue["items"][0]["label"], panels[0]["header"]["title"]["content"])
        self.assertIn("GitHub 日榜", str(board))
        for item in issue["items"]:
            self.assertEqual(str(panels).count(item["url"] + ")"), 1)

    def test_paginated_headlines_preserve_channel_order_and_single_lead(self):
        issue = self.issue([self.row(i, source_name=f"栏目{i//5}") for i in range(30)])
        issue["note"] = "这里是本期唯一的导读。"
        with patch.object(feishu_card, "MAX_BYTES", 1550):
            pages, _ = feishu_card.prepare_pages(issue, "headlines", boards=[BOARD],
                                                 reader_url="https://news.example/reader")
        self.assertGreater(len(pages), 6)
        self.assertEqual(str(pages).count("阅读本期网页版"), 1)
        self.assertIn("https://news.example/reader?issue=2026-12-29)", str(pages[0]))
        self.assertNotIn("news.example", str(pages[1:]))
        self.assertEqual(str(pages).count(issue["note"]), 1)
        self.assertIn(issue["note"], pages[0]["card"]["body"]["elements"][0]["content"])
        for page in pages:
            for block in page["card"]["body"]["elements"]:
                if block["tag"] == "collapsible_panel":
                    label = block["header"]["title"]["content"].split(" · ")[0]
                    self.assertEqual(block["expanded"], label in ("栏目0", "栏目1", "栏目2"))
        for row in issue["items"]:
            self.assertEqual(str(pages).count(row["url"] + ")"), 1)

    def test_trending_stays_together_unless_the_board_itself_exceeds_one_card(self):
        issue = self.issue([self.row(i) for i in range(5)])
        board = dict(BOARD, items=[dict(rank=i, repo=f"org/tool-{i:02}") for i in range(1, 12)])
        for limit in (2500, 1700):
            with self.subTest(limit=limit), patch.object(feishu_card, "MAX_BYTES", limit):
                pages, _ = feishu_card.prepare_pages(issue, "headlines", boards=[board])
                with_ranking = [p for p in pages if "GitHub 日榜" in str(p)]
                self.assertEqual(len(with_ranking) == 1, limit == 2500)
                self.assertNotIn("GitHub 日榜", str(pages[0]))
                self.assertTrue(all(len(feishu_card.encode(p)) + feishu_card.SIGNATURE_BYTES <= limit
                                    for p in pages))
                for item in board["items"]:
                    self.assertEqual(str(pages).count("https://github.com/" + item["repo"] + ")"), 1)

    def test_publish_archive_markdown_reader_sync_and_idempotence(self):
        (self.root / "reader.html").write_bytes((digest.ROOT / "reader.html").read_bytes())
        self.enterContext(patch.object(digest, "ROOT", self.root))
        self.enterContext(patch.object(config, "load_settings", return_value=self.settings))
        self.enterContext(patch.object(digest.trending, "public_boards", return_value=[]))
        issue = self.issue([self.row(i, title="同名", prerelease=False, summary="</script><img src=x>") for i in range(32)])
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
        self.assertEqual(text.count("### "), 1)
        self.assertIn("## 开源更新", text)
        self.assertIn(issue["items"][-1]["url"], Path(result["index"]).read_text(encoding="utf-8"))
        self.assertNotIn(issue["items"][-1]["url"] + ">", text)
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
        # Exercise a genuinely multi-page selection. The remaining links stay in the library.
        issue["selection"] = [dict(id=i+1, section=editorial.NEWS) for i in range(15)]
        for row in issue["items"][:15]:
            row["summary"] = "重要进展。" * 110
        channel = dict(id="test", type="feishu", enabled=True, template="focus", webhook="https://example.org/fake")
        with patch.object(notify, "channels", return_value=[channel]), \
                patch.object(notify.feishu, "post", side_effect=[(0, ""), (11246, "拒绝")]) as post, \
                patch.object(notify.feishu.time, "sleep"):
            report = notify.deliver(self.root, issue)
            self.assertEqual(report["status"], "partial")
            self.assertEqual(report["channels"][0]["confirmed"], 1)
            self.assertEqual(notify.deliver(self.root, issue)["status"], "unknown")
            self.assertEqual(post.call_count, 2)
            self.assertNotIn(issue["items"][-1]["url"], str(post.call_args_list))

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
            self.assertEqual(trial["editing"], dict(included=90, channels=1, edited=0, fallback=90))
            self.assertEqual(db.recent_jobs(), [])
            send.assert_not_called()
            result = service.scheduled_once(self.slot.due)
            self.assertEqual(result["issue"], trial["issue"])
            self.assertEqual(result["editing"], trial["editing"])
            self.assertIsNone(service.scheduled_once(self.slot.due))
            send.assert_called_once()

    def test_x_text_is_not_given_an_inferred_real_name(self):
        row = self.row(1, handle="levie", source_kind="json_x", source_name="X 合集",
                       source_tier="aggregated_x", summary="I think agent tooling changes fast.")
        prompt = next(channels._batches([(1, row)]))[0]
        self.assertNotIn("handle", prompt)
        self.assertNotIn("source_name", prompt)
        self.assertEqual(self.issue([row])["items"][0]["source"], "X @levie")

    def test_github_pages_and_long_changelog(self):
        sample = dict(name="v", published_at=self.slot.end.isoformat(), body="a" * 1000+"新增备份")
        releases = [dict(sample, html_url=f"https://github.com/a/b/releases/tag/v{i}") for i in range(101)]
        with patch.object(feeds, "_request_bytes", side_effect=[json.dumps(part).encode()
                          for part in (releases[:100], releases[100:])]) as fetch:
            entries = feeds._github("https://api.github.com/repos/a/b/releases", self.slot.start, self.slot.end)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(len(entries), 101)
        self.assertIn("新增备份", entries[0]["summary"])
