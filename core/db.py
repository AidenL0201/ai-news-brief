"""SQLite persistence for web-service runs and generated drafts."""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
from contextlib import contextmanager

from .editions import issue_key
ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "ainews.db"
_LOCK = threading.Lock()


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()
    finally:
        conn.close()


def init() -> None:
    with _LOCK, connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          issue_date TEXT NOT NULL,
          status TEXT NOT NULL,
          created_at TEXT NOT NULL,
          finished_at TEXT,
          error TEXT,
          item_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS drafts (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
          issue_date TEXT NOT NULL,
          payload TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_drafts_issue ON drafts(issue_date, created_at DESC);
        CREATE TABLE IF NOT EXISTS digest_issues (
          issue_date TEXT PRIMARY KEY,
          note TEXT NOT NULL DEFAULT '',
          item_count INTEGER NOT NULL,
          synced_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS digest_items (
          issue_date TEXT NOT NULL REFERENCES digest_issues(issue_date) ON DELETE CASCADE,
          position INTEGER NOT NULL,
          title TEXT NOT NULL,
          category TEXT NOT NULL,
          summary TEXT NOT NULL,
          impact TEXT NOT NULL,
          source TEXT NOT NULL,
          url TEXT NOT NULL,
          published_at TEXT NOT NULL,
          evidence TEXT,
          PRIMARY KEY(issue_date, position)
        );
        CREATE INDEX IF NOT EXISTS idx_digest_items_published ON digest_items(published_at DESC);
        CREATE TABLE IF NOT EXISTS schedule_runs (
          issue_date TEXT PRIMARY KEY,
          status TEXT NOT NULL,
          started_at TEXT NOT NULL,
          finished_at TEXT,
          error TEXT
        );
        CREATE TABLE IF NOT EXISTS source_pool_batches (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          issue_key TEXT NOT NULL,
          after_time TEXT NOT NULL,
          through_time TEXT NOT NULL,
          collected_at TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'collected',
          entry_count INTEGER NOT NULL DEFAULT 0,
          source_count INTEGER NOT NULL DEFAULT 0,
          entries TEXT NOT NULL,
          statuses TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_pool_batches_issue ON source_pool_batches(issue_key, id DESC);
        CREATE TABLE IF NOT EXISTS trending_boards (
          url TEXT PRIMARY KEY,
          attempted_at TEXT NOT NULL,
          snapshot TEXT,
          error TEXT
        );
        CREATE TABLE IF NOT EXISTS job_pools (
          job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
          batch_id INTEGER NOT NULL REFERENCES source_pool_batches(id)
        );
        """)
        # Preserve source attribution when synchronizing channel editions into an older DB.
        if not any(r["name"] == "channel_data" for r in db.execute("PRAGMA table_info(digest_items)")):
            db.execute("ALTER TABLE digest_items ADD COLUMN channel_data TEXT")
        if not any(r["name"] == "selection" for r in db.execute("PRAGMA table_info(digest_issues)")):
            db.execute("ALTER TABLE digest_issues ADD COLUMN selection TEXT")


def _store_boards(db, statuses):
    # Several subscriptions may point at the same board URL.
    # Among successful snapshots in this batch retain the most complete one.
    best = {}
    for status in statuses:
        url = status.get("board_url")
        if not url:
            continue
        previous = best.get(url, {}).get("trending")
        current = status.get("trending")
        if previous and (not current or len(previous["items"]) >= len(current["items"])):
            continue
        best[url] = status
    for status in best.values():
        board = status.get("trending")
        # A failed refresh must not erase the last good board. A slower collection
        # can finish after a newer manual refresh while waiting on Releases.
        db.execute("""
            INSERT INTO trending_boards(url,attempted_at,snapshot,error) VALUES(?,?,?,?)
            ON CONFLICT(url) DO UPDATE SET attempted_at=excluded.attempted_at,
                snapshot=COALESCE(excluded.snapshot,trending_boards.snapshot), error=excluded.error
            WHERE excluded.attempted_at >= trending_boards.attempted_at""",
            (status["board_url"], status["attempted_at"],
             json.dumps(board, ensure_ascii=False) if board else None, status.get("error")))


def save_trending(statuses):
    with _LOCK, connect() as db:
        _store_boards(db, statuses)


def trending_boards(urls):
    if not DB_PATH.exists():
        return {}
    with connect() as db:
        # A static rebuild may run before the service has migrated an old database.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='trending_boards'").fetchone():
            return {}
        result = {}
        for url in urls:
            row = db.execute("SELECT snapshot,error FROM trending_boards WHERE url=?", (url,)).fetchone()
            if row:
                result[url] = dict(json.loads(row["snapshot"] or "{}"), failed=bool(row["error"]), error=row["error"])
        return result


def source_pool_status(statuses: list[dict]) -> str:
    failures = sum(not s["ok"] for s in statuses)
    if failures or any(s.get("warning") or s.get("upstream_errors") or s.get("upstream_error") for s in statuses):
        return "failed" if failures == len(statuses) else "partial"
    return "collected"


def save_source_pool(slot, entries: list[dict], statuses: list[dict]) -> int:
    """Append an immutable snapshot. The entries and source health become visible together."""
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    status = source_pool_status(statuses)
    with _LOCK, connect() as db:
        _store_boards(db, statuses)
        cur = db.execute("""
            INSERT INTO source_pool_batches(issue_key,after_time,through_time,collected_at,status,
                                            entry_count,source_count,entries,statuses)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            (slot.key, slot.start.isoformat(), slot.end.isoformat(), stamp, status, len(entries),
             len(statuses), json.dumps(entries, ensure_ascii=False), json.dumps(statuses, ensure_ascii=False)))
        return int(cur.lastrowid)


def source_pool(batch_id: int) -> dict:
    with connect() as db:
        row = db.execute("SELECT * FROM source_pool_batches WHERE id=?", (batch_id,)).fetchone()
    if not row:
        raise ValueError("未找到指定采集批次")
    result = dict(row)
    for key in ("entries", "statuses"):
        result[key] = json.loads(result[key])
    return result


def recent_source_pools(limit: int = 30) -> list[dict]:
    with connect() as db:
        return [dict(row) for row in db.execute("""
            SELECT id,issue_key,after_time,through_time,collected_at,status,entry_count,source_count
            FROM source_pool_batches ORDER BY id DESC LIMIT ?""", (limit,))]


def saved_summaries(key, count):
    """Best-effort metadata for old editions. Reading a file archive requires no database."""
    if not DB_PATH.is_file():
        return {}
    try:
        with connect() as db:
            row = db.execute("SELECT entries FROM source_pool_batches WHERE issue_key=? AND entry_count=? "
                             "ORDER BY id DESC LIMIT 1", (key, count)).fetchone()
        return {r["url"]: r.get("summary") or "" for r in json.loads(row["entries"])} if row else {}
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        return {}


def pool_decisions(batch_id):
    """Only administrators see the latest editorial decisions for this specific collection."""
    with connect() as db:
        row = db.execute("SELECT payload FROM drafts JOIN job_pools USING(job_id) "
                         "WHERE batch_id=? ORDER BY drafts.id DESC LIMIT 1", (batch_id,)).fetchone()
    if not row:
        return {}
    draft = json.loads(row["payload"])
    return {item["url"]: {"number": i, "reason": reason}
            for i, (item, reason) in enumerate(zip(draft["items"], draft.get("_decisions", [])), 1)}


def link_pool(job_id: int, batch_id: int):
    with _LOCK, connect() as db:
        db.execute("INSERT INTO job_pools(job_id,batch_id) VALUES(?,?)", (job_id, batch_id))


def create_job(issue_date: str) -> int:
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _LOCK, connect() as db:
        cur = db.execute("INSERT INTO jobs(issue_date,status,created_at) VALUES(?,?,?)", (issue_date, "running", stamp))
        return int(cur.lastrowid)


def save_draft(job_id: int, issue_date: str, payload: dict) -> int:
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _LOCK, connect() as db:
        cur = db.execute("INSERT INTO drafts(job_id,issue_date,payload,created_at) VALUES(?,?,?,?)",
                         (job_id, issue_date, json.dumps(payload, ensure_ascii=False), stamp))
        return int(cur.lastrowid)


def finish_job(job_id: int, status: str, count: int = 0, error: str = "") -> None:
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _LOCK, connect() as db:
        db.execute("UPDATE jobs SET status=?, finished_at=?, item_count=?, error=? WHERE id=?",
                   (status, stamp, count, error[:2000], job_id))


def recent_jobs(limit: int = 20) -> list[dict]:
    with connect() as db:
        return [dict(row) for row in db.execute(
            "SELECT id,issue_date,status,created_at,finished_at,error,item_count,batch_id FROM jobs LEFT JOIN job_pools ON job_id=id ORDER BY id DESC LIMIT ?", (limit,)
        )]


def latest_draft(issue_date: str) -> dict | None:
    with connect() as db:
        row = db.execute("SELECT id,job_id,issue_date,payload,created_at FROM drafts WHERE issue_date=? ORDER BY id DESC LIMIT 1", (issue_date,)).fetchone()
    if not row:
        return None
    result = dict(row)
    result["payload"] = json.loads(result["payload"])
    return result


def claim_schedule(issue_date: str, retry_after: int = 600) -> bool:
    """Claim one issue for the scheduler, retrying old failures safely."""
    from datetime import date, datetime, timezone
    now = datetime.now(timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    with _LOCK, connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT status, started_at FROM schedule_runs WHERE issue_date=?", (issue_date,)).fetchone()
        if row is None:
            db.execute("INSERT INTO schedule_runs(issue_date,status,started_at) VALUES(?,?,?)", (issue_date, "running", stamp))
            return True
        if row["status"] == "success":
            return False
        try:
            started = datetime.fromisoformat(row["started_at"])
        except ValueError:
            started = now
        if (now - started).total_seconds() < retry_after:
            return False
        db.execute("UPDATE schedule_runs SET status='running', started_at=?, finished_at=NULL, error='' WHERE issue_date=?", (stamp, issue_date))
        return True


def finish_schedule(issue_date: str, status: str, error: str = "") -> None:
    from datetime import date, datetime, timezone
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _LOCK, connect() as db:
        db.execute("UPDATE schedule_runs SET status=?, finished_at=?, error=? WHERE issue_date=?", (status, stamp, error[:2000], issue_date))


def sync_issues(issues: list[dict], limit: int = 2, before: date | str | None = None) -> list[str]:
    """Synchronize the previous archived issues and their rows into SQLite."""
    selected = sorted(issues, key=issue_key, reverse=True)
    if before is not None:
        boundary = str(before)
        selected = [row for row in selected if issue_key(row) < boundary]
    selected = selected[:limit]
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _LOCK, connect() as db:
        if selected:
            placeholders = ",".join("?" for _ in selected)
            db.execute(f"DELETE FROM digest_issues WHERE issue_date NOT IN ({placeholders})", [issue_key(row) for row in selected])
        for issue in selected:
            day = issue_key(issue)
            db.execute("INSERT INTO digest_issues(issue_date,note,item_count,synced_at,selection) VALUES(?,?,?,?,?) "
                       "ON CONFLICT(issue_date) DO UPDATE SET note=excluded.note,item_count=excluded.item_count,"
                       "synced_at=excluded.synced_at,selection=excluded.selection",
                       (day, issue.get("note", ""), len(issue["items"]), stamp,
                        json.dumps(issue["selection"], ensure_ascii=False) if "selection" in issue else None))
            db.execute("DELETE FROM digest_items WHERE issue_date=?", (day,))
            for position, item in enumerate(issue["items"], 1):
                extra = {k: item[k] for k in ("channel", "label", "also", "original", "paper_type") if k in item}
                db.execute("""INSERT INTO digest_items(issue_date,position,title,category,summary,impact,source,url,published_at,evidence,channel_data)
                             VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                           (day, position, item["title"], item["category"], item["summary"], item["impact"],
                            item["source"], item["url"], item["published_at"], item.get("evidence"),
                            json.dumps(extra, ensure_ascii=False) if extra else None))
    return [issue_key(row) for row in selected]


def recent_issues(limit: int = 2) -> list[dict]:
    with connect() as db:
        rows = db.execute("SELECT issue_date,note,item_count,synced_at,selection FROM digest_issues ORDER BY issue_date DESC LIMIT ?", (limit,)).fetchall()
        result = []
        for row in rows:
            items = []
            for record in db.execute("SELECT position,title,category,summary,impact,source,url,published_at,evidence,channel_data FROM digest_items WHERE issue_date=? ORDER BY position", (row["issue_date"],)):
                item = dict(record)
                item.update(json.loads(item.pop("channel_data") or "{}"))
                items.append(item)
            result.append({"date": row["issue_date"][:10], "edition": "evening" if row["issue_date"].endswith("-evening") else "morning", "note": row["note"], "item_count": row["item_count"], "synced_at": row["synced_at"], "items": items})
            if row["selection"] is not None:
                result[-1]["selection"] = json.loads(row["selection"])
            if row["selection"] is not None or (items and items[0].get("channel")):
                result[-1]["layout"] = "channels"
        return result
