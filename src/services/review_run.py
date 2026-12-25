"""Prepare review-only drafts from stored history. No LinkedIn client or send path."""
import asyncio
import hashlib
import json
import os
from contextlib import asynccontextmanager, closing, suppress
from datetime import datetime
import logging
from threading import Lock

from agents import conversation_copilot
from config import ConfigError
from services import approval_service, reply_draft_service, classification_service
from storage.db import open_connection
from storage.repositories import daily_runs, ideas, dedup_reviews

_lock = Lock()
logger = logging.getLogger(__name__)


class Busy(RuntimeError):
    pass


def _eligible(conn):
    # Preserve decisions on unchanged transcripts, including rejections.
    rows = conn.execute("""
        SELECT p.id, p.state, p.person_id, p.organization_id, e.id AS event_id, d.id AS draft_id
        FROM prospects p
        JOIN ideas i ON i.id=p.idea_id AND i.status='active'
        JOIN people pe ON pe.id=p.person_id AND pe.do_not_contact=0
        JOIN conversation_events e ON e.prospect_id=p.id
        LEFT JOIN reply_drafts d ON d.prospect_id=p.id AND d.is_latest=1
        WHERE e.direction='inbound'
          AND e.seq=(SELECT MAX(seq) FROM conversation_events WHERE prospect_id=p.id)
          AND NOT EXISTS (SELECT 1 FROM conversation_events WHERE prospect_id=p.id
                          AND source_event_key LIKE 'repair:%')
          AND (d.id IS NULL OR (d.status NOT IN ('approved','sending','uncertain')
                                AND e.created_at>d.created_at))
    """)
    eligible = {}
    for row in rows:
        if dedup_reviews.has_pending_review(conn, row["organization_id"]):
            continue
        if approval_service.block_reason(conn, row) in (None, approval_service.BLOCK_ESCALATION):
            eligible[row["id"]] = (row["event_id"], row["draft_id"])
    return eligible


def prepare(conn, *, model=None, scheduled=False):
    if not _lock.acquire(blocking=False):
        raise Busy("Draft preparation already running")
    try:
        phase = "scheduled-review" if scheduled else "manual-review"
        if scheduled and conn.execute(
            "SELECT 1 FROM daily_runs WHERE phase=? AND date(started_at,'localtime')=date('now','localtime')",
            (phase,),
        ).fetchone():
            return None
        run = daily_runs.create(conn, phase=phase)
        conn.commit()
        count = 0
        eligible = {}
        reason = None
        try:
            approval_service.expire_stale(conn)
            eligible = _eligible(conn)
            if eligible:
                model = conversation_copilot.resolve_model(model)
                for idea in ideas.list_ideas(conn):
                    result = reply_draft_service.stage_idea_replies(
                        conn, run_id=run["id"], idea_id=idea["id"], eligible=eligible,
                        actor="system" if scheduled else "user", model=model,
                    )
                    count += len(result["drafts"])
                    if result["error"]:
                        reason = result["error"]
        except ConfigError:
            reason = "missing-credentials"
        except Exception:
            conn.rollback()
            logger.exception("Draft preparation failed for run %s", run["id"])
            reason = "draft-error"
        result = daily_runs.finish(
            conn, run["id"], status="failed" if reason else "completed",
            phase=phase, stop_reason=reason, read_count=len(eligible), write_count=count,
        )
        conn.commit()
        return dict(result)
    finally:
        _lock.release()


def model_enabled():
    return os.getenv("DEALFLOW_CLASSIFY_INBOX") == "1"


def classify_inbox(conn):
    """Cache suggestions only. Ignore groups, linked threads and manual labels."""
    if not model_enabled():
        return 0
    active = {row["id"]: row["name"] for row in ideas.list_ideas(conn)}
    if not active:
        return 0
    rows = conn.execute("""
        SELECT id,messages_json,classified_key FROM linkedin_inbox b
        WHERE is_group=0 AND idea_id IS NULL AND NOT EXISTS (
            SELECT 1 FROM conversation_sync_state s WHERE s.prospect_id IS NOT NULL
            AND rtrim(s.conversation_url,'/')=b.conversation_url
        )
    """).fetchall()
    count = 0
    for row in rows:
        messages = [{"text":m["content"], "sender":m["direction"],
                     "is_outgoing":m["direction"]=="outbound"}
                    for m in json.loads(row["messages_json"])[:5]]
        key = hashlib.sha256(json.dumps([active, messages], sort_keys=True).encode()).hexdigest()
        if not messages or key == row["classified_key"]:
            continue
        match = classification_service.classify_conversation(conn=conn, messages=messages)
        with conn:
            count += conn.execute("""
                UPDATE linkedin_inbox SET suggested_id=?, classified_key=?
                WHERE id=? AND idea_id IS NULL AND messages_json=? AND is_group=0
            """, (match if match in active else None, key, row["id"], row["messages_json"])).rowcount
    return count


def _process(scheduled):
    with closing(open_connection()) as conn:
        run = prepare(conn, scheduled=scheduled)
        if not run:
            return None
        result = {"drafts":run["write_count"], "error":run["stop_reason"]}
        try:
            result["classified"] = classify_inbox(conn)
        except (classification_service.ClassificationError, ConfigError):
            result["error"] = "classification-unavailable"
        return result


async def _clock(app):
    # The isolated inbox should not submit old history on launch.
    # The first import wakes the worker. Resume daily checks tomorrow.
    isolated = os.getenv("DEALFLOW_FRESH_INBOX") == "1"
    launch_date = datetime.now().date()
    startup = not isolated
    while True:
        pending = app.state.imported
        now = datetime.now()
        daily_due = now.hour >= 9 and (not isolated or now.date() > launch_date)
        if startup or pending.is_set() or daily_due:
            requested = startup or pending.is_set()
            startup = False
            pending.clear()
            try:
                app.state.processing = True
                result = await asyncio.to_thread(_process, not requested)
                if result:
                    app.state.last_review = result
            except Busy:
                startup = requested
            except Exception:
                app.state.last_review = {"error":"review-unavailable"}
                logger.exception("Inbox review unavailable")
            finally:
                app.state.processing = False
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(pending.wait(), timeout=60)


@asynccontextmanager
async def lifespan(app):
    app.state.imported = asyncio.Event()
    task = asyncio.create_task(_clock(app))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
