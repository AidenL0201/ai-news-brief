"""Scored selection with a simulated reviewer and editor, no network or publication."""
from datetime import date
import json
import unittest
from unittest.mock import patch

from core import config, digest, screening, service
from core.editions import Schedule


def review(number, *, event=None, impact=3, novelty=2, evidence=3):
    return dict(candidate_id=number, event_id=number if event is None else event, impact=impact,
                novelty=novelty, evidence=evidence, reason="原文列出 API 变化")


def pick(number, title):
    return dict(candidate_id=number, title=title, category=digest.TOPICS[0], summary="事实", impact="影响")


class ScreeningTests(unittest.TestCase):
    def setUp(self):
        self.settings = config.Settings("test", selection_mode="curated")
        self.slot = Schedule(self.settings).slot(date(2026, 1, 2), "morning")
        self.issues = self.enterContext(patch.object(digest, "load_issues", return_value=[]))
        self.chat = self.enterContext(patch.object(service.llm, "chat_json"))
        self.report = {}

    def source(self, name, **attrs):
        row = dict(source_name=name, title=name, summary="增加推理接口", url=f"https://example.org/{name}",
                   source_tier="official", source_kind="rss", published_at=self.slot.end.isoformat())
        return {**row, **attrs}

    def edit(self, entries, status="collected"):
        return service._edit(dict(entries=entries, status=status), self.slot, self.settings, report=self.report)

    def prompt(self, pos):
        return json.loads(self.chat.call_args_list[pos].args[0][1]["content"])

    def test_scoring_before_edit_and_supplement_never_reintroduces_rejected_material(self):
        rows = [self.source(x) for x in "abcdefg"]
        rows += [self.source("hn", source_id="hacker-news-ai", source_tier="analysis"),
                 self.source("lead", source_tier="discovery"), self.source("empty", summary=""),
                 self.source("build", source_kind="github", summary="Release build")]
        self.chat.side_effect = [
            {"reviews": [review(1, impact=2), review(2, event=1, impact=4, novelty=3, evidence=2),
                         review(3, impact=1), review(4, impact=4, novelty=3, evidence=1),
                         review(5, impact=4, novelty=0), review(6, impact=4), review(7, impact=0)]},
            {"items": [pick(2, "先选")]}, {"items": [pick(1, "补选")]},
        ]
        issue, count = self.edit(rows)
        self.assertEqual(self.report["discovery"], 4)
        self.assertEqual(self.report["eligible"], 7)
        self.assertEqual(count, 2)
        self.assertEqual([x["title"] for x in self.prompt(1)["candidates"]], ["f", "a"])
        self.assertEqual([x["title"] for x in self.prompt(2)["candidates"]], ["f"])
        self.assertEqual([x["title"] for x in issue["items"]], ["补选", "先选"])
        self.assertEqual(issue["items"][0]["url"], rows[5]["url"])
        self.assertEqual([r["decision"] for r in self.report["reviews"]],
                         ["送审", "并入 #1", "低于门槛", "证据不足", "无新增事实或实际影响",
                          "送审", "无新增事实或实际影响"])
        self.assertNotIn("reason", json.dumps(issue))
        self.assertNotIn("score", rows[0])

    def test_cross_batch_event_references_and_reordered_results(self):
        rows = [self.source(x) for x in "abcd"]
        self.chat.side_effect = [
            {"reviews": [review(2, evidence=2), review(1)]},
            {"reviews": [review(3, event=2), review(4, event=1)]},
            {"items": [pick(2, "另一个事件"), pick(1, "原事件")]},
        ]
        with patch.object(screening, "BATCH_SIZE", 2):
            issue, count = self.edit(rows)
        self.assertEqual(self.prompt(1)["earlier_events"][0], dict(event_id=1, title="a", source="a"))
        self.assertEqual([r["candidate_id"] for r in self.prompt(1)["candidates"]], [3, 4])
        self.assertEqual(count, 2)
        self.assertEqual([i["source"] for i in issue["items"]], ["a", "c"])

    def test_invalid_reviews_stop_before_drafting(self):
        for reviews in (None, [], [review(1), review(1)], [review(1), review(3)],
                        [review(True), review(2)], [review(1, evidence=4), review(2)],
                        [review(1, novelty=True), review(2)], [review(1, event=2), review(2)],
                        [review(1), review(2, event=0)], [review(1), dict(review(2), reason="")]):
            with self.subTest(reviews=reviews), self.assertRaisesRegex(service.PoolError, "初审"):
                self.chat.return_value = {"reviews": reviews}
                self.edit([self.source("a"), self.source("b")])

    def test_low_score_or_editor_abstention_does_not_trigger_fallback(self):
        release = self.source("sdk", source_kind="github", source_tier="release")
        self.chat.return_value = {"reviews": [review(1, impact=1)]}
        issue, count = self.edit([release])
        self.assertEqual(count, 0)
        self.assertEqual(issue["items"], [])
        self.assertIn("初审", issue["note"])
        self.chat.assert_called_once()
        with self.assertRaisesRegex(service.PoolError, "渠道异常"):
            self.edit([release], status="partial")
        self.chat.side_effect = [{"reviews": [review(1)]}, {"items": []}, {"items": []}]
        issue, count = self.edit([release])
        self.assertEqual(count, 1)
        self.assertEqual(issue["items"], [])
        self.assertTrue(issue["note"])

    def test_recent_context_and_project_scoped_raw_titles(self):
        a = self.source("a", title="v1.0", url="https://github.com/x/a/releases/tag/v1.0")
        b = self.source("b", title="v1.0", url="https://github.com/x/b/releases/tag/v1.0")
        self.issues.return_value = [dict(date="2026-01-01", items=[self.source("old")])]
        self.chat.side_effect = [{"reviews": [review(1), review(2)]},
                                 {"items": [pick(1, "A 发布"), pick(2, "B 发布")]}]
        issue, count = self.edit([a, b, self.source("old")])
        self.assertEqual(count, 2)
        self.assertEqual(self.prompt(0)["recent"], [dict(title="old", summary="增加推理接口")])
        self.assertEqual(len(issue["items"]), 2)

    def test_old_mode_cannot_force_a_repost_into_the_digest(self):
        self.settings = config.Settings("test", selection_min_score=0, selection_mode="curated")
        self.chat.return_value = {"items": [], "note": "证据不足"}
        issue, count = self.edit([self.source("media", source_tier="analysis"),
                                  self.source("build", source_kind="github", prerelease=True)])
        self.assertEqual(count, 2)
        self.assertEqual(issue["items"], [])
        self.assertNotIn("reviews", self.report)

    def test_default_scoring_and_no_invalid_threshold_coercion(self):
        self.assertEqual(config.Settings("").selection_min_score, 7)
        self.assertEqual(config.parse_settings({}).selection_min_score, 7)
        self.assertEqual(config.parse_settings({"selection": {"max_items": 10}}).selection_min_score, 7)
        for value in (0, 7, 10):
            settings = config.parse_settings({"selection": {"min_score": value}})
            self.assertEqual(settings.selection()["min_score"], value)
        for value in (-1, 11, True, 2.5, None, "7"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                config.parse_settings({"selection": {"min_score": value}})
