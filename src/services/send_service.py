"""Execute-approved-sends service (T22, issue #22): write, then read back.

The run executes the operator-approved drafts (``approval_service.list_approved``
— the only executable set) through the injected ``LinkedInClient`` one at a
time. Delivery is never inferred from the send call: after each send the same
conversation is read back in the same run, and only an observed match marks
the draft ``sent``. A failed send or a mismatched read-back marks it
``uncertain`` — listed for the operator on the Daily Run page and never
retried automatically by any later run.

Split authority: the client side (LinkedIn facts) decides whether the message
exists in the thread; the database side (rules) re-checks the domain gate
immediately before every outbound write. Crash safety comes from a durable
``sending`` marker committed before the client call: a crash at any point
leaves a state that is never re-executed (``recover_in_flight`` turns a
stranded marker into ``uncertain`` on the next run). Each transition is its
own committed transaction with an audit row.
"""

from domain.connection_state import (
    DoNotContactError,
    InvalidTransition,
    UnresolvedReviewError,
)
from domain.dedup import normalize_linkedin_url
from logging_config import get_logger
from services import approval_service
from storage.ids import now_iso
from storage.repositories import audit as audit_repo
from storage.repositories import people as people_repo
from storage.repositories import prospects as prospects_repo
from storage.repositories import reply_drafts as drafts_repo

logger = get_logger(__name__)

STATUS_SENDING = "sending"
STATUS_SENT = "sent"
STATUS_UNCERTAIN = "uncertain"

ACTION_SEND_STARTED = "reply_draft_send_started"
ACTION_SENT = "reply_draft_sent"
ACTION_UNCERTAIN = "reply_draft_send_uncertain"
ACTION_SEND_BLOCKED = "reply_draft_send_blocked"

REASON_INTERRUPTED = "interrupted-before-verification"
REASON_NO_CONVERSATION = "no-conversation"
REASON_SEND_FAILED = "send-failed"
REASON_MISMATCH = "read-back-mismatch"


def recover_in_flight(conn, *, actor="system", now=None):
    """Strand any ``sending`` draft left by a crashed run as ``uncertain``.

    Called at run start (next to the stale-approval sweep): a draft whose
    send never completed verification is never re-executed — the operator
    resolves it. Returns the number of drafts recovered.
    """
    rows = conn.execute(
        "SELECT id, prospect_id, approved_at FROM reply_drafts WHERE status = ?",
        (STATUS_SENDING,),
    ).fetchall()
    for row in rows:
        _resolve(
            conn,
            dict(row),
            STATUS_UNCERTAIN,
            reason=REASON_INTERRUPTED,
            actor=actor,
            now=now,
        )
    if rows:
        conn.commit()
        logger.warning(
            "recovered interrupted send(s)",
            extra={"count": len(rows), "at": now or now_iso()},
        )
    return len(rows)


def list_uncertain(conn):
    """Return uncertain sends with full context (the operator's work list)."""
    rows = conn.execute(
        "SELECT d.id, d.run_id, d.idea_id, d.prospect_id, d.content, "
        "       d.updated_at, p.state AS prospect_state, "
        "       pp.name AS person_name, i.name AS idea_name "
        "FROM reply_drafts d "
        "JOIN prospects p ON p.id = d.prospect_id "
        "JOIN ideas i ON i.id = d.idea_id "
        "LEFT JOIN people pp ON pp.id = p.person_id "
        "WHERE d.is_latest = 1 AND d.status = ? "
        "ORDER BY d.updated_at ASC, d.id ASC",
        (STATUS_UNCERTAIN,),
    ).fetchall()
    return [dict(row) for row in rows]


def execute_approved(conn, *, client, conversations, run_id, write_budget,
                     actor="user", now=None):
    """Execute every approved draft one at a time; verify each by read-back.

    ``conversations`` is the inbox already read by the run (profile URL →
    conversation), so no extra inbox read is needed to address a send.
    ``write_budget`` is the run's remaining write capacity: each executed
    draft (sent or uncertain) consumes one; when the budget is exhausted with
    approved work remaining, execution stops and ``cap_hit`` is True (the run
    hard-stops). Returns ``{"sent": [...], "uncertain": [...], "cap_hit":
    bool, "reads": n, "writes": n}``.
    """
    approved = approval_service.list_approved(conn, now=now)
    by_url = {}
    for conversation in conversations:
        url = normalize_linkedin_url(conversation.get("profile_url"))
        if url:
            by_url[url] = conversation

    sent, uncertain = [], []
    reads = writes = 0

    for index, draft in enumerate(approved):
        if writes >= write_budget:
            # Approved work still pending and the budget is gone: hard stop.
            return {
                "sent": sent,
                "uncertain": uncertain,
                "cap_hit": True,
                "reads": reads,
                "writes": writes,
            }

        prospect = prospects_repo.get_prospect(conn, draft["prospect_id"])
        # Split authority: the database side re-checks the rules immediately
        # before the outbound write — a person blocked since approval never
        # sends (and is never silently skipped: the refusal is audited).
        try:
            approval_service.assert_draft_allowed(
                conn, prospect, action="execute an approved reply draft"
            )
        except (DoNotContactError, InvalidTransition, UnresolvedReviewError) as exc:
            audit_repo.write_audit(
                conn,
                entity_type="reply_draft",
                entity_id=draft["id"],
                action=ACTION_SEND_BLOCKED,
                actor=actor,
                metadata={
                    "run_id": run_id,
                    "prospect_id": draft["prospect_id"],
                    "reason": str(exc),
                    "at": now or now_iso(),
                },
            )
            conn.commit()
            continue

        conversation = _conversation_for(conn, prospect, by_url)
        if conversation is None:
            # The client side has no thread to write to or read back: nothing
            # was sent, but the draft can never execute — operator resolves.
            _resolve(
                conn,
                draft,
                STATUS_UNCERTAIN,
                reason=REASON_NO_CONVERSATION,
                actor=actor,
                now=now,
                run_id=run_id,
            )
            uncertain.append(draft["id"])
            writes += 1
            continue

        # Durable in-flight marker: committed before the client call, so a
        # crash at any later point leaves a state no run ever re-executes.
        _mark_sending(conn, draft, actor=actor, now=now, run_id=run_id)
        writes += 1

        try:
            client.send_message(conversation["conversation_id"], draft["content"])
        except Exception as exc:  # the client failed: uncertain, never retried
            logger.warning(
                "send failed; marking uncertain",
                extra={
                    "draft_id": draft["id"],
                    "run_id": run_id,
                    "reason": str(exc) or type(exc).__name__,
                    "at": now or now_iso(),
                },
            )
            _resolve(
                conn,
                draft,
                STATUS_UNCERTAIN,
                reason=f"{REASON_SEND_FAILED}: {str(exc) or type(exc).__name__}",
                actor=actor,
                now=now,
                run_id=run_id,
            )
            uncertain.append(draft["id"])
            continue

        # Verification: read the same conversation back in this same run.
        # The message exists only if it is observed here — never inferred
        # from the send call. (Mandatory once sent: this read is not capped.)
        messages = client.read_messages(conversation["conversation_id"])
        reads += len(messages)
        observed = any(
            message.get("direction") == "outbound"
            and message.get("content") == draft["content"]
            for message in messages
        )
        if observed:
            _resolve(
                conn,
                draft,
                STATUS_SENT,
                reason=None,
                actor=actor,
                now=now,
                run_id=run_id,
            )
            sent.append(draft["id"])
        else:
            _resolve(
                conn,
                draft,
                STATUS_UNCERTAIN,
                reason=REASON_MISMATCH,
                actor=actor,
                now=now,
                run_id=run_id,
            )
            uncertain.append(draft["id"])

    return {
        "sent": sent,
        "uncertain": uncertain,
        "cap_hit": False,
        "reads": reads,
        "writes": writes,
    }


def _conversation_for(conn, prospect, by_url):
    """The inbox conversation for this prospect's person, or ``None``."""
    if prospect is None or not prospect["person_id"]:
        return None
    person = people_repo.get_person(conn, prospect["person_id"])
    if person is None:
        return None
    return by_url.get(normalize_linkedin_url(person["linkedin_url"]))


def _mark_sending(conn, draft, *, actor, now, run_id):
    """Commit the in-flight marker + audit (its own transaction)."""
    try:
        drafts_repo.set_status(
            conn, draft["id"], status=STATUS_SENDING, now=now,
            approved_at=draft.get("approved_at"),
        )
        audit_repo.write_audit(
            conn,
            entity_type="reply_draft",
            entity_id=draft["id"],
            action=ACTION_SEND_STARTED,
            actor=actor,
            metadata={
                "run_id": run_id,
                "prospect_id": draft["prospect_id"],
                "at": now or now_iso(),
            },
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _resolve(conn, draft, status, *, reason, actor, now, run_id=None):
    """Commit the terminal state + audit (its own transaction)."""
    action = ACTION_SENT if status == STATUS_SENT else ACTION_UNCERTAIN
    try:
        drafts_repo.set_status(
            conn, draft["id"], status=status, now=now,
            approved_at=draft.get("approved_at"),
        )
        audit_repo.write_audit(
            conn,
            entity_type="reply_draft",
            entity_id=draft["id"],
            action=action,
            actor=actor,
            metadata={
                "run_id": run_id,
                "prospect_id": draft["prospect_id"],
                "status": status,
                "reason": reason,
                "at": now or now_iso(),
            },
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
