"""Application use-cases: collect, generate, validate, publish and schedule."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import json
from pathlib import Path

from .editions import DAY, LABELS, Schedule, Slot
from . import channels, db, feeds, llm, trending
from . import digest as news

ROOT = Path(__file__).resolve().parents[1]


class PoolError(ValueError):
    """A public, actionable message without provider error details."""


def _check_sources(settings):
    if not settings.source_pool_enabled:
        raise PoolError("新闻池已停用，请先在后台启用")
    sources = settings.active_sources()
    if not sources:
        raise PoolError("没有启用的新闻源，请先在后台启用至少一个来源")
    return sources


def refresh_trending(*, settings=None):
    """Update only GitHub board snapshots, independently of editions or LLM credentials."""
    settings = settings or llm.load_settings()
    _check_sources(settings)
    boards = trending.configured(settings)
    if not boards:
        raise PoolError("请先在新闻池中启用 GitHub 热榜")
    with ThreadPoolExecutor(max_workers=3) as pool:
        reports = list(pool.map(feeds.fetch_board, boards.values()))
    db.save_trending(reports)
    return {"boards": trending.public_boards(settings),
            "errors": [dict(name=r["name"], error=r["error"]) for r in reports if not r["ok"]]}


def _collect_entries(slot, settings):
    sources = _check_sources(settings)
    return feeds.collect_pool(sources, slot.start, slot.end)


def collect(*, slot=None, settings=None, now=None) -> dict:
    settings = settings or llm.load_settings()
    now = now or datetime.now(news.CN)
    slot = slot or Schedule(settings).latest(now)
    if slot is None:
        raise PoolError("当前还没有到可采集的截稿窗口")
    if slot.end > now:
        raise PoolError("该期尚未到截稿时间")
    data = _collect_entries(slot, settings)
    batch_id = db.save_source_pool(slot, data["entries"], data["statuses"])
    return db.source_pool(batch_id)


def _check_window(batch, slot):
    if (batch["issue_key"], batch["after_time"], batch["through_time"]) != (
            slot.key, slot.start.isoformat(), slot.end.isoformat()):
        raise PoolError("此批次与当前期号或截稿窗口不符，请重新采集")


def _edit(batch, slot, settings, *, report=None):
    if batch["status"] == "failed":
        raise PoolError("所有渠道采集失败，请核对渠道状态后重试")
    if not batch["entries"] and batch["status"] != "collected":
        raise PoolError("部分渠道异常且没有新内容，已停止生成，请核对采集状态")
    earlier = [i for i in news.load_issues() if news.issue_key(i) < slot.key]
    history = list(news.recent(slot.day, earlier, slot.edition))
    # Give previous featured stories precedence over high-volume feeds in the review prompt.
    featured = {i["items"][p["id"]-1]["url"] for i in earlier for p in i.get("selection", [])}
    history.sort(key=lambda r: (r["url"] not in featured, "arxiv.org/" in r["url"]))
    return channels.compose(batch, slot, settings, history=history, report=report)


def preview_now(edition="auto", *, settings=None, now=None):
    """Run the editorial pipeline for a rolling window without saving or publishing."""
    if edition not in ("auto", *LABELS):
        raise PoolError("请选择自动、早报或晚报")
    settings = settings or llm.load_settings()
    now = (now or datetime.now(news.CN)).astimezone(news.CN).replace(microsecond=0)
    plan = Schedule(settings)
    day = now.astimezone(plan.zone).date()
    if edition == "auto":
        edition = plan.latest(now).edition
    duration = DAY
    if edition in plan.times:
        regular = plan.slot(day, edition)
        duration = regular.end - regular.start
    slot = Slot(day, edition, now, now - duration, now)
    batch = _collect_entries(slot, settings)
    statuses = batch["statuses"]
    batch["status"] = db.source_pool_status(statuses)
    result = {"window": slot.metadata(), "collected": len(batch["entries"]),
              "sources": [{key: row[key] for key in ("name", "ok", "count", "error", "warning", "upstream_errors", "upstream_error", "fallback")
                           if key in row} for row in statuses]}
    try:
        review = {}
        issue, editing = _edit(batch, slot, settings, report=review)
    except PoolError as exc:
        return {**result, "error": str(exc)}
    except (OSError, RuntimeError):
        return {**result, "error": "测试生成失败，请检查模型连接和服务配置"}
    except ValueError:
        return {**result, "error": "测试稿未通过校验，请检查原文和模型输出"}
    return {**result, "issue": issue, "editing": editing, "review": review,
            "trending": trending.public_boards(settings)}


def _batch_slot(batch):
    key = batch["issue_key"]
    edition = "evening" if key.endswith("-evening") else "morning"
    return Slot(date.fromisoformat(key[:10]), edition,
                datetime.fromisoformat(batch["through_time"]),
                datetime.fromisoformat(batch["after_time"]),
                datetime.fromisoformat(batch["through_time"]))


def compose_batch(batch_id: int, *, settings=None, now=None):
    """Compose a draft from a stored batch without fetching or publishing."""
    settings = settings or llm.load_settings()
    try:
        batch = db.source_pool(batch_id)
        slot = _batch_slot(batch)
    except (ValueError, KeyError, TypeError) as exc:
        raise PoolError("找不到该批次") from exc
    return generate(slot=slot, settings=settings, now=now, batch_id=batch_id)


def generate(publish: bool = False, *, slot=None, settings=None, now=None, batch_id=None) -> dict:
    settings = settings or llm.load_settings()
    now = now or datetime.now(news.CN)
    slot = slot or Schedule(settings).latest(now)
    if slot is None:
        raise PoolError("当前还没有可生成的期号")
    job_id = db.create_job(slot.key)
    try:
        if batch_id is None:
            batch = collect(slot=slot, settings=settings, now=now)
        else:
            _check_sources(settings)
            batch = db.source_pool(batch_id)
            _check_window(batch, slot)
        db.link_pool(job_id, batch["id"])
        review = {}
        issue, editing = _edit(batch, slot, settings, report=review)
        db.save_draft(job_id, slot.key, dict(issue, _decisions=review["decisions"]))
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
        return {"job_id": job_id, "issue": issue, "published": published, "editing": editing, "review": review,
                "batch_id": batch["id"], "source_status": batch["statuses"],
                "trending": trending.public_boards(settings)}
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
