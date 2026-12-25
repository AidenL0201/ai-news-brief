"""Application use-cases: collect, generate, validate, publish and schedule."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

from .editions import Schedule
from . import db, feeds, llm
from . import digest as news

ROOT = Path(__file__).resolve().parents[1]
SYSTEM_PROMPT = """你是严谨的 AI 新闻编辑。只使用提供的候选和原始链接，不要编造事件、数字、时间或链接。
请根据候选内容筛选 window.after（不含）至 window.through（含）首次公开的 AI 重要事件。
排除 recent_titles 已报道的事件，除非有实质进展。合并同一事件，优先保留官方原始来源。每条必须有中文 title、category、summary、impact、source、url、published_at。
category 只能从给定 topics 选择。summary 只写已被来源支持的事实，impact 写具体受影响对象。
候选不足时返回空 items，并在 note 说明原因。最终只返回 JSON 对象，不要 Markdown。"""


def unique_rows(rows, history):
    titles = {news.title_key(row["title"]) for row in history}
    urls = {news.url_key(row["url"]) for row in history}
    for row in rows:
        title, url = news.title_key(row["title"]), news.url_key(row["url"])
        if title in titles or url in urls:
            continue
        titles.add(title)
        urls.add(url)
        yield row


def generate(publish: bool = False, *, slot=None, settings=None, now=None) -> dict:
    settings = settings or llm.load_settings()
    now = now or datetime.now(news.CN)
    slot = slot or Schedule(settings).latest(now)
    issue_date = slot.day
    job_id = db.create_job(slot.key)
    try:
        history = list(news.recent(issue_date, news.load_issues(), slot.edition))
        since, until = slot.start, slot.end
        configured_sources = list(settings.news_sources)
        if settings.sources_explicit and not configured_sources:
            raise ValueError("没有启用的新闻源，请先在后台启用至少一个来源")
        source_urls = [source["url"] for source in configured_sources] or list(settings.rss_urls) or list(feeds.DEFAULT_RSS_URLS)
        candidates = feeds.fetch_entries(source_urls, since.astimezone(), until.astimezone())
        candidates = list(unique_rows(candidates, history))
        prompt = {"date": str(issue_date), "topics": news.TOPICS,
                  "recent_titles": [row["title"] for row in history],
                  "window": {"after": since.isoformat(), "through": until.isoformat()},
                  "sources": configured_sources, "candidates": candidates}
        result = llm.chat_json([{"role": "system", "content": SYSTEM_PROMPT},
                                {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)}], settings)
        result.update(slot.metadata())
        if isinstance(result.get("items"), list) and result["items"]:
            result["items"] = list(unique_rows(result["items"], history))
            if not result["items"]:
                result["note"] = "本期候选事件均已报道。"
        issue = news.validate(result)
        db.save_draft(job_id, slot.key, issue)
        draft = ROOT / "drafts" / f"{slot.key}.json"
        news.write_file(draft, json.dumps(issue, ensure_ascii=False, indent=2) + "\n")
        published = None
        job_status = "drafted"
        if publish:
            try:
                published = news.publish(draft, now)
                job_status = "published"
            except ValueError as exc:
                # A second publish can legitimately regenerate a different draft
                # for an already archived issue. Keep the original archive and
                # report a successful, non-destructive skip to the caller.
                if str(exc) != "该期已发布且稿件不同，保留原稿。请先核对差异":
                    raise
                published = {"status": "skipped", "already_published": True,
                             "reason": "archive_conflict", "message": str(exc)}
                job_status = "skipped"
        db.finish_job(job_id, job_status, len(issue["items"]))
        return {"job_id": job_id, "issue": issue, "published": published, "candidates": len(candidates)}
    except Exception as exc:
        db.finish_job(job_id, "failed", error=str(exc))
        raise


def scheduled_once(now=None) -> dict | None:
    settings = llm.load_settings()
    if not settings.schedule_enabled:
        return None
    now = now or datetime.now(news.CN)
    slot = Schedule(settings).latest(now, scheduled=True)
    if not slot or news.issue_path(slot.day, "archive", slot.edition).exists():
        return None
    issue = slot.key
    if not db.claim_schedule(issue):
        return None
    try:
        result = generate(publish=settings.schedule_publish, slot=slot, settings=settings, now=now)
        db.finish_schedule(issue, "success")
        return result
    except Exception as exc:
        db.finish_schedule(issue, "failed", str(exc))
        return {"issue_date": issue, "error": str(exc)}
