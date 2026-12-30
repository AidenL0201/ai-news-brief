"""Replay the high-volume failure mode without network, credentials or delivery."""
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import channels, config, db, digest, editorial, feeds, feishu, notify
from core.editions import Schedule


class EditorialTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", self.root / "news.db"))
        db.init()
        self.enterContext(patch.object(digest, "ROOT", self.root))
        self.settings = config.Settings("")
        self.slot = Schedule(self.settings).slot(date(2026, 12, 30), "morning")

    def row(self, n, title, **kwargs):
        return dict(dict(title=title, source_name="科技报道", source_kind="rss",
                         source_tier="analysis", summary=f"材料正文 {n}", url=f"https://example.org/{n}",
                         published_at=self.slot.end.isoformat()), **kwargs)

    def compose(self, rows):
        return channels.compose({"entries": rows}, self.slot, self.settings)[0]

    def sample(self):
        return self.compose([
            self.row(1, "年终回顾网页专属", summary="仅网页展示的独家字段"),
            self.row(2, "Google 证实 Gemini 代码失窃"),
            self.row(3, "社区转发 Gemini 代码被盗", source_id="hacker-news-ai",
                     source_tier="discovery", summary="线索内容"),
        ])

    def test_big_edition_promotes_report_after_1757_papers_without_llm(self):
        papers = [self.row(i, f"智能体隐私泄露评测 {i}", url=f"https://arxiv.org/abs/2612.{i:05}",
                           source_name="arXiv cs.AI", paper_type="replace" if i < 812 else "new")
                  for i in range(1757)]
        rows = [*papers, *[self.row(2000+i, "年度回顾") for i in range(77)],
                self.row(3000, "Google Gemini 模型代码失窃"),
                self.row(3001, "Gemini 代码被盗", source_tier="discovery"),
                self.row(3002, "Google confirms stolen Gemini source code", source_tier="official")]
        issue = self.compose(rows)
        bot = editorial.for_delivery(issue)
        self.assertEqual(len(issue["items"]), 1837)
        self.assertEqual(len(bot["items"]), 6)
        self.assertEqual(bot["items"][0]["url"], rows[-1]["url"])
        self.assertEqual(bot["items"][0]["channel"], editorial.TOP)
        self.assertEqual(issue["selection"][0]["related"], [1835, 1836])
        self.assertIn("Gemini", bot["note"])
        self.assertNotIn("年度回顾", str(bot))
        self.assertEqual({r.get("paper_type") for r in bot["items"][1:]}, {"new"})
        self.assertNotIn("selection", bot)
        db.sync_issues([issue])
        copy = db.recent_issues()[0]
        self.assertEqual(copy["selection"], issue["selection"])
        self.assertEqual(copy["items"][0]["paper_type"], "replace")

    def test_all_notification_types_filter_before_formatting_and_skip_disabled(self):
        issue = self.sample()
        self.assertEqual(len(issue["selection"]), 1)
        config_rows = [dict(id=k, type=k, enabled=True, webhook="https://example.org/"+k)
                       for k in ("webhook", "feishu", "slack", "discord", "dingtalk", "wecom")]
        config_rows.append(dict(config_rows[0], id="off", enabled=False, webhook="https://example.org/off"))
        with patch.object(notify, "channels", return_value=config_rows), \
                patch.object(notify, "_post", return_value=(200, "")) as post, \
                patch.object(feishu, "post", return_value=(0, "")) as card:
            result = notify.deliver(self.root, issue)
            self.assertEqual(result["status"], "sent")
            self.assertEqual(result["channels"][-1]["status"], "disabled")
            self.assertFalse((self.root / ".notify" / "off").exists())
            self.assertEqual(notify.deliver(self.root, issue)["status"], "already_sent")
            self.assertEqual(post.call_count, 5)
            self.assertEqual(card.call_count, 1)
            bodies = [c.args[1] for c in post.call_args_list] + [json.loads(card.call_args.args[1])]
            for body in bodies:
                self.assertIn("Gemini", str(body))
                for hidden in ("仅网页", "网页专属", "线索内容", "example.org/1", "example.org/3"):
                    self.assertNotIn(hidden, str(body))
        self.assertEqual(len(issue["items"]), 3)
        self.assertNotIn("网页专属", digest.markdown(issue))
        self.assertEqual(digest.validate(issue), issue)

    def test_legacy_and_test_cards_never_expose_library_including_full_template(self):
        issue = self.sample()
        issue.pop("selection")
        issue["note"] = "不应复用网页专属旧导读"
        for variant in ("headlines", "focus", "full"):
            cfg = dict(enabled=True, template=variant, webhook="https://example.org/fake")
            with patch.object(feishu, "settings", return_value=cfg), \
                    patch.object(feishu, "post", return_value=(0, "")) as post:
                result = feishu.deliver(self.root, issue, test_mode=True)
                self.assertEqual(result["status"], "sent")
                card = post.call_args.args[1].decode()
                self.assertIn("Gemini", card)
                self.assertNotIn("网页专属", card)
                self.assertNotIn("线索内容", card)
        self.assertFalse((self.root / ".feishu").exists())

    def test_explicit_empty_selection_cannot_fall_back_to_archive(self):
        issue = dict(self.sample(), selection=[])
        channel = dict(id="main", type="webhook", webhook="https://example.org/fake", enabled=True)
        with patch.object(notify, "channels", return_value=[channel]), patch.object(notify, "_post") as post:
            self.assertEqual(notify.deliver(self.root, issue)["status"], "empty")
            self.assertEqual(feishu.deliver(self.root, issue)["status"], "empty")
            self.assertFalse((self.root / ".notify").exists())
            post.assert_not_called()
        for invalid in (None, [{"id": True, "section": editorial.NEWS}],
                        [{"id": 0, "section": editorial.NEWS}], [{"id": 4, "section": editorial.TOP}],
                        [{"id": 2, "section": "全量新闻库"}], [{"id": 2, "section": editorial.TOP, "related": [2]}]):
            with self.assertRaises(ValueError):
                digest.validate(dict(issue, selection=invalid))

    def test_explicit_channel_list_disables_all_legacy_send_paths(self):
        (self.root / "config.json").write_text('{"notifications":[]}', encoding="utf-8")
        with patch.object(feishu, "settings", side_effect=AssertionError), patch.object(feishu, "post") as post:
            self.assertEqual(feishu.deliver(self.root, self.sample())["status"], "disabled")
            self.assertEqual(notify.deliver(self.root, self.sample())["status"], "disabled")
            post.assert_not_called()

    def test_reviewer_does_not_promote_a_generic_security_paper_or_duplicate_ids(self):
        issue = self.compose([self.row(1, "数据泄露风险评测", source_name="arXiv cs.AI"),
                              self.row(2, "旧闻回顾"), self.row(3, "本周汇总")])
        response = dict(reviews=[dict(id=2, event=2, impact=4), dict(id=2, event=2, impact=0)])
        with patch.object(editorial.llm, "chat_json", return_value=response):
            picks, report = editorial.select(issue["items"], settings=config.Settings("model"))
        self.assertEqual(report["reviewed"], 0)
        self.assertEqual(picks, [])

    def test_reviewer_can_restore_a_missed_event_but_cannot_bind_urls_or_promote_rumours(self):
        issue = self.compose([self.row(1, "模型 X 技术报告"), self.row(2, "模型 X 介绍"),
                              self.row(3, "传闻某公司收购", source_tier="discovery"),
                              self.row(4, "Gemini 模型代码失窃")])
        answer = {"reviews": [dict(id=1, impact=4, event=1, url="https://bad.example/"),
                              dict(id=2, impact=3, event=1), dict(id=3, impact=4, event=3),
                              dict(id=4, impact=0, event=1), dict(id=99, impact=4, event=1)]}
        with patch.object(editorial.llm, "chat_json", return_value=answer):
            picks, audit = editorial.select(issue["items"], settings=config.Settings("model"))
        self.assertEqual(audit["reviewed"], 4)
        self.assertEqual(picks[0]["id"], 4)
        self.assertEqual(picks[1], dict(id=1, section=editorial.TOP, related=[2]))
        self.assertEqual(picks[2]["section"], editorial.WATCH)
        self.assertNotIn("bad.example", str(picks))
        with patch.object(editorial.llm, "chat_json", side_effect=RuntimeError("unavailable")):
            picks, audit = editorial.select(issue["items"], settings=config.Settings("model"))
        self.assertEqual(picks[0]["id"], 4)
        self.assertEqual(audit["reviewed"], 0)

    def test_prior_publication_requires_new_information(self):
        issue = self.sample()
        items = [issue["items"][1]]
        picks, _ = editorial.select(items, history=[dict(items[0])])
        self.assertFalse(picks)
        picks, _ = editorial.select(items, history=[dict(items[0], title="此前正在核实")])
        self.assertEqual(len(picks), 1)

    def test_arxiv_announcement_and_history_metadata_are_preserved(self):
        url = "https://arxiv.org/abs/2612.11111"
        xml = f"""<rss><channel><item><title>Agent benchmark</title><link>{url}</link>
          <pubDate>Tue, 29 Dec 2026 05:00:00 +0000</pubDate>
          <description>Announce Type: replace-cross Abstract: research</description></item></channel></rss>"""
        with patch.object(feeds, "_request_bytes", return_value=xml.encode()):
            rows, _ = feeds._fetch_xml_entries("https://rss.arxiv.org/rss/cs.AI", self.slot.start, self.slot.end)
        self.assertEqual(rows[0]["paper_type"], "replace-cross")
        issue = self.compose(rows)
        self.assertEqual(issue["selection"], [])
        self.assertIn("修订", issue["items"][0]["label"])
        db.save_source_pool(self.slot, rows, [dict(ok=True)])
        issue.pop("selection")
        issue["items"][0].pop("paper_type")
        issue["items"][0]["label"] = "媒体报道"
        view = editorial.with_selection(issue)
        self.assertEqual(view["items"][0]["paper_type"], "replace-cross")
        self.assertNotIn("paper_type", issue["items"][0])

    def test_security_source_enrichment_requires_matching_timestamp_and_canonical(self):
        url = "https://blog.google/innovation-and-ai/technology/safety-security/incident/"
        page = ('<link rel="canonical" href="'+url+'"><meta name="description" content="Gemini code disclosure">'
                '{"datePublished":"'+self.slot.end.isoformat()+'"}')
        with patch.object(feeds, "_request_bytes", return_value=page.encode()) as request:
            self.assertIn("Gemini", feeds._google_security_summary(url, self.slot.end, "short"))
            self.assertEqual(feeds._google_security_summary(url, self.slot.start, "short"), "short")
            self.assertEqual(feeds._google_security_summary("https://example.org/", self.slot.end, "short"), "short")
            self.assertEqual(request.call_count, 2)

    def test_no_model_cannot_promote_a_lone_community_alert_to_confirmed_news(self):
        issue = self.compose([self.row(1, "Google Gemini 代码失窃", source_tier="discovery", summary="")])
        self.assertEqual(issue["selection"][0]["section"], editorial.WATCH)
        self.assertNotIn("失窃", issue["note"])
