"""Conversation history and manual message recording service (T5).

Thin orchestration over the conversation-event repository plus the strict
acceptance gate and DNC rules from T4. Every state-changing message record
writes an ``audit_events`` row in the same transaction as the append. Nothing
here sends to LinkedIn (ADR-001): an outbound message is recorded only as a
manual "delivered" confirmation, and an inbound reply never implies acceptance.

State wiring follows the approved ``CONNECTION_STATE_MACHINE.md`` transitions:

- outbound delivery: ``MESSAGE_READY → AWAITING_REPLY`` and
  ``DISCOVERY_ACTIVE → AWAITING_REPLY`` (follow-up),
- inbound reply: ``AWAITING_REPLY → DISCOVERY_ACTIVE`` (never ``MESSAGE_READY``).
"""

import sqlite3

from domain.connection_state import (
    AWAITING_REPLY,
    DISCOVERY_ACTIVE,
    UnresolvedReviewError,
    assert_transition_allowed,
)
from services import dnc as dnc_guard
from storage.repositories import audit as audit_repo
from storage.repositories import conversation_events as conversation_events_repo
from storage.repositories import dedup_reviews as dedup_reviews_repo
from storage.repositories import prospects as prospects_repo

DIRECTION_INBOUND = "inbound"
DIRECTION_OUTBOUND = "outbound"
DIRECTIONS = (DIRECTION_INBOUND, DIRECTION_OUTBOUND)

SOURCES = ("manual-entry", "linkedin-export", "paste")
AUTHORED_BY = ("user", "ai")


def _get_prospect(conn, prospect_id):
    prospect = prospects_repo.get_prospect(conn, prospect_id)
    if prospect is None:
        raise ValueError(f"Prospect not found: {prospect_id}")
    return prospect


def _assert_no_unresolved_review(conn, prospect):
    if dedup_reviews_repo.has_pending_review(conn, prospect["organization_id"]):
        raise UnresolvedReviewError(
            f"Organization {prospect['organization_id']} has an unresolved "
            "deduplication review; this action is blocked."
        )


# --- reads ---

def list_events(conn, prospect_id):
    """Return a prospect's conversation events in chronological order."""
    return conversation_events_repo.list_events(conn, prospect_id)


def list_conversations(conn):
    """Return accepted contacts (post-acceptance states) with their context."""
    return conversation_events_repo.list_conversations(conn)


# --- writes ---

def record_message(
    conn,
    *,
    prospect_id,
    direction,
    content,
    authored_by="user",
    source="manual-entry",
    source_event_key=None,
    actor="user",
):
    """Record an inbound or outbound message; return the event + new state.

    ``source_event_key`` provides source-aware idempotency: re-recording the
    same submission (same prospect + source + key) returns the existing event
    with no side effects. Content is never used to dedupe.
    """
    if direction not in DIRECTIONS:
        raise ValueError(f"direction must be one of {DIRECTIONS}; got {direction!r}")
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}; got {source!r}")
    if authored_by not in AUTHORED_BY:
        raise ValueError(f"authored_by must be one of {AUTHORED_BY}; got {authored_by!r}")
    content = (content or "").strip()
    if not content:
        raise ValueError("Message content is required.")

    prospect = _get_prospect(conn, prospect_id)

    # Source-aware idempotency: a repeated submission of the same (prospect,
    # source, key) returns the existing event without re-running any gate
    # checks (the first submission already advanced state and wrote the audit).
    if source_event_key:
        existing = conversation_events_repo.find_by_source_key(
            conn, prospect["id"], source, source_event_key
        )
        if existing is not None:
            return {
                "prospect_id": prospect["id"],
                "state": prospect["state"],
                "event_id": existing["id"],
                "created": False,
            }

    if direction == DIRECTION_OUTBOUND:
        return _record_outbound(
            conn,
            prospect,
            content=content,
            authored_by=authored_by,
            source=source,
            source_event_key=source_event_key,
            actor=actor,
        )
    return _record_inbound(
        conn,
        prospect,
        content=content,
        authored_by=authored_by,
        source=source,
        source_event_key=source_event_key,
        actor=actor,
    )


def _record_outbound(conn, prospect, *, content, authored_by, source, source_event_key, actor):
    """Record a manually-confirmed outbound delivery (never auto-sent).

    Only ``MESSAGE_READY`` and ``DISCOVERY_ACTIVE`` transition to
    ``AWAITING_REPLY`` in the approved table, so outbound is gated to those
    states. DNC and an unresolved dedup review block it.
    """
    assert_transition_allowed(prospect["state"], AWAITING_REPLY)
    dnc_guard.assert_person_not_dnc(
        conn, prospect["person_id"], action="record an outbound message"
    )
    _assert_no_unresolved_review(conn, prospect)
    return _append_event(
        conn,
        prospect,
        direction=DIRECTION_OUTBOUND,
        content=content,
        authored_by=authored_by,
        source=source,
        source_event_key=source_event_key,
        target=AWAITING_REPLY,
        action="outbound_message_delivered",
        actor=actor,
    )


def _record_inbound(conn, prospect, *, content, authored_by, source, source_event_key, actor):
    """Record an inbound message (pasted/imported). Never implies acceptance.

    Inbound is evidence, not outreach, so DNC and the dedup-review gate do not
    block it. It advances ``AWAITING_REPLY → DISCOVERY_ACTIVE`` (the only
    approved reply transition); otherwise it is record-only.
    """
    target = DISCOVERY_ACTIVE if prospect["state"] == AWAITING_REPLY else None
    return _append_event(
        conn,
        prospect,
        direction=DIRECTION_INBOUND,
        content=content,
        authored_by=authored_by,
        source=source,
        source_event_key=source_event_key,
        target=target,
        action="inbound_message_recorded",
        actor=actor,
    )


def _append_event(
    conn,
    prospect,
    *,
    direction,
    content,
    authored_by,
    source,
    source_event_key,
    target,
    action,
    actor,
):
    """Append an event (+ audit, + optional transition) in one transaction.

    Idempotent when ``source_event_key`` is set: an existing
    ``(prospect, source, key)`` is returned with no further side effects. A
    concurrent duplicate insert is also caught via the partial UNIQUE index and
    resolved to the existing event.
    """
    try:
        event = conversation_events_repo.append_event(
            conn,
            prospect_id=prospect["id"],
            direction=direction,
            content=content,
            authored_by=authored_by,
            source=source,
            source_event_key=source_event_key,
        )
        new_state = target if target is not None else prospect["state"]
        audit_repo.write_audit(
            conn,
            entity_type="prospect",
            entity_id=prospect["id"],
            action=action,
            actor=actor,
            metadata={
                "direction": direction,
                "source": source,
                "event_id": event["id"],
                "old_state": prospect["state"],
                "new_state": new_state,
            },
        )
        if target is not None and target != prospect["state"]:
            prospects_repo.set_state(conn, prospect["id"], target)
        conn.commit()
        return {
            "prospect_id": prospect["id"],
            "state": new_state,
            "event_id": event["id"],
            "created": True,
        }
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        if source_event_key:
            existing = conversation_events_repo.find_by_source_key(
                conn, prospect["id"], source, source_event_key
            )
            if existing is not None:
                return {
                    "prospect_id": prospect["id"],
                    "state": prospect["state"],
                    "event_id": existing["id"],
                    "created": False,
                }
        raise
    except Exception:
        conn.rollback()
        raise
