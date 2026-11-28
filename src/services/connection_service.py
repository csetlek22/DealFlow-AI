"""Connection state machine mutator and strict acceptance gate (T4).

Owns the gate, acceptance, message-ready, and terminal transitions. The
message-driven transitions — ``MESSAGE_READY``/``DISCOVERY_ACTIVE`` →
``AWAITING_REPLY`` on outbound delivery, and ``AWAITING_REPLY`` →
``DISCOVERY_ACTIVE`` on inbound reply — are owned by
``services/conversation_service.py`` (T5); both validate against
``domain.connection_state``. The acceptance gate (``can_enter_post_acceptance``)
is enforced here, in the service layer, so the UI can never bypass it. Every
state transition writes an ``audit_events`` row in the same transaction as the
mutation.

Nothing here sends to LinkedIn (ADR-001): "acceptance" is the human recording
that they verified the contact accepted the invitation — who, when, and how.
"""

import sqlite3

from domain.connection_state import (
    ACCEPTANCE_METHODS,
    ACCEPTED_VERIFIED,
    MESSAGE_READY,
    INVITE_SENT,
    DISCOVERED,
    QUALIFIED,
    INVITE_READY,
    OPTED_OUT,
    DECLINED,
    DISCONNECTED,
    REVIEW_REQUIRED,
    TERMINAL_STATES,
    DNC_REASON_OPTED_OUT,
    ConcurrentOutreachViolation,
    GateViolation,
    InvalidTransition,
    UnresolvedReviewError,
    assert_transition_allowed,
    can_enter_post_acceptance,
)
from services import dnc as dnc_guard
from storage.ids import now_iso
from storage.repositories import audit as audit_repo
from storage.repositories import conversation_events as conversation_events_repo
from storage.repositories import dedup_reviews as dedup_reviews_repo
from storage.repositories import ideas as ideas_repo
from storage.repositories import outreach as outreach_repo
from storage.repositories import people as people_repo
from storage.repositories import prospects as prospects_repo

# The exact message SQLite emits for the partial unique index that backs I6.
_ACTIVE_OUTREACH_VIOLATION_MSG = "UNIQUE constraint failed: prospects.person_id"

# The review reason recorded when acceptance is attempted without a documented
# personalized invitation (routes the contact to REVIEW_REQUIRED).
_REVIEW_REASON_ACCEPTANCE_WITHOUT_INVITE = "acceptance_without_invitation"


# --- helpers ---

def _get_prospect(conn, prospect_id):
    prospect = prospects_repo.get_prospect(conn, prospect_id)
    if prospect is None:
        raise ValueError(f"Prospect not found: {prospect_id}")
    return prospect


def _assert_no_unresolved_review(conn, prospect):
    """Raise ``UnresolvedReviewError`` if the prospect's org has a pending review."""
    if dedup_reviews_repo.has_pending_review(conn, prospect["organization_id"]):
        raise UnresolvedReviewError(
            f"Organization {prospect['organization_id']} has an unresolved "
            "deduplication review; this action is blocked."
        )


def _idea_archived(conn, idea_id):
    idea = ideas_repo.get_idea(conn, idea_id)
    return idea is not None and idea["status"] == "archived"


def _transition(conn, prospect, to_state, *, actor, action, metadata=None):
    """Apply a validated state transition + audit event in one transaction."""
    old_state = prospect["state"]
    try:
        prospects_repo.set_state(conn, prospect["id"], to_state)
        meta = {"old_state": old_state, "new_state": to_state}
        if metadata:
            meta.update(metadata)
        audit_repo.write_audit(
            conn,
            entity_type="prospect",
            entity_id=prospect["id"],
            action=action,
            actor=actor,
            metadata=meta,
        )
        conn.commit()
        return prospects_repo.get_prospect(conn, prospect["id"])
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        if str(exc).strip() == _ACTIVE_OUTREACH_VIOLATION_MSG:
            raise ConcurrentOutreachViolation(
                f"Person {prospect['person_id']} already has active outreach "
                "in another idea."
            ) from exc
        raise
    except Exception:
        conn.rollback()
        raise


def _route_to_review(conn, prospect, *, reason, actor):
    """Route a prospect to ``REVIEW_REQUIRED`` (exceptional, not a table edge)."""
    if prospect["state"] == REVIEW_REQUIRED:
        return
    old_state = prospect["state"]
    try:
        prospects_repo.route_to_review(conn, prospect["id"], reason)
        audit_repo.write_audit(
            conn,
            entity_type="prospect",
            entity_id=prospect["id"],
            action="state_transition",
            actor=actor,
            metadata={
                "old_state": old_state,
                "new_state": REVIEW_REQUIRED,
                "reason": reason,
            },
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _reject_acceptance_without_invite(conn, prospect, actor):
    """Route to ``REVIEW_REQUIRED`` and raise the acceptance gate violation."""
    _route_to_review(
        conn,
        prospect,
        reason=_REVIEW_REASON_ACCEPTANCE_WITHOUT_INVITE,
        actor=actor,
    )
    raise GateViolation(
        "Acceptance requires a recorded, non-empty invitation note. "
        "Prospect routed to REVIEW_REQUIRED."
    )


# --- acceptance gate ---

def record_acceptance(conn, *, prospect_id, accepted_by, acceptance_method, actor="user"):
    """Verify acceptance and advance ``INVITE_SENT`` → ``ACCEPTED_VERIFIED``.

    Requires a non-empty, recorded invitation note and both ``accepted_by`` and
    ``acceptance_method``. Idempotent if already accepted. A prospect that has
    no recorded invitation is routed to ``REVIEW_REQUIRED`` and the call raises
    ``GateViolation``. Terminal states are sticky: acceptance cannot be recorded
    once opted-out/declined/disconnected/closed.
    """
    prospect = _get_prospect(conn, prospect_id)

    if prospect["state"] == ACCEPTED_VERIFIED:
        return {"prospect_id": prospect_id, "state": ACCEPTED_VERIFIED, "created": False}

    if prospect["state"] in TERMINAL_STATES:
        raise GateViolation(
            f"Prospect is in terminal state {prospect['state']}; "
            "acceptance cannot be recorded."
        )

    dnc_guard.assert_person_not_dnc(conn, prospect["person_id"], action="record acceptance")

    accepted_by = (accepted_by or "").strip()
    acceptance_method = (acceptance_method or "").strip()

    # Acceptance without a documented invitation → REVIEW_REQUIRED (issue #10).
    # Only pre-invitation states are routed to review; a prospect already past
    # acceptance must not be regressed (no MESSAGE_READY→REVIEW_REQUIRED edge).
    if prospect["state"] in (DISCOVERED, QUALIFIED, INVITE_READY):
        _reject_acceptance_without_invite(conn, prospect, actor)
    elif prospect["state"] == REVIEW_REQUIRED:
        raise GateViolation(
            "Prospect is already in REVIEW_REQUIRED; acceptance cannot be "
            "recorded without a documented invitation."
        )
    elif prospect["state"] != INVITE_SENT:
        raise InvalidTransition(
            f"Cannot record acceptance from {prospect['state']}; acceptance "
            "has already been recorded."
        )

    if not accepted_by:
        raise GateViolation("accepted_by is required to verify acceptance.")
    if acceptance_method not in ACCEPTANCE_METHODS:
        raise GateViolation(
            f"acceptance_method must be one of {ACCEPTANCE_METHODS}; got "
            f"{acceptance_method!r}. Acceptance requires explicit human "
            "verification, never a reply or AI inference (ADR-001)."
        )

    _assert_no_unresolved_review(conn, prospect)

    outreach_row = outreach_repo.find_by_prospect(conn, prospect_id)
    accepted_at = now_iso()
    candidate = {
        "note": outreach_row["note"] if outreach_row is not None else "",
        "accepted_at": accepted_at,
        "accepted_by": accepted_by,
        "acceptance_method": acceptance_method,
    }
    blocked = _idea_archived(conn, prospect["idea_id"])

    if not can_enter_post_acceptance(prospect["state"], candidate, blocked=blocked):
        if blocked:
            raise GateViolation(
                "The idea is archived; acceptance cannot be recorded."
            )
        # Only remaining failure: no non-empty invitation note (acceptance
        # without a valid invitation). Route the contact to REVIEW_REQUIRED.
        _reject_acceptance_without_invite(conn, prospect, actor)

    try:
        outreach_repo.mark_accepted(
            conn, prospect_id, accepted_by, acceptance_method, now=accepted_at
        )
        prospects_repo.set_state(conn, prospect_id, ACCEPTED_VERIFIED)
        audit_repo.write_audit(
            conn,
            entity_type="prospect",
            entity_id=prospect_id,
            action="acceptance_verified",
            actor=actor,
            metadata={
                "old_state": prospect["state"],
                "new_state": ACCEPTED_VERIFIED,
                "accepted_by": accepted_by,
                "acceptance_method": acceptance_method,
            },
        )
        conn.commit()
        return {"prospect_id": prospect_id, "state": ACCEPTED_VERIFIED, "created": True}
    except Exception:
        conn.rollback()
        raise


def mark_message_ready(conn, *, prospect_id, actor="user"):
    """Advance ``ACCEPTED_VERIFIED`` → ``MESSAGE_READY``.

    Only reachable after ``record_acceptance`` (invariant I1). Blocked while the
    organization has an unresolved dedup review.
    """
    prospect = _get_prospect(conn, prospect_id)
    assert_transition_allowed(prospect["state"], MESSAGE_READY)
    dnc_guard.assert_person_not_dnc(conn, prospect["person_id"], action="prepare messaging")
    _assert_no_unresolved_review(conn, prospect)
    return _transition(conn, prospect, MESSAGE_READY, actor=actor, action="message_ready")


# --- replies (a reply is never acceptance) ---

def record_reply(
    conn,
    *,
    prospect_id,
    content,
    direction="inbound",
    source="manual-entry",
    authored_by="user",
    actor="user",
):
    """Record a conversation event without treating it as acceptance.

    While ``INVITE_SENT`` an inbound reply is recorded but does **not** advance
    state (scenario 3): a reply is never evidence of acceptance. State
    advancement on a reply is T5, so this is record-only.
    """
    prospect = _get_prospect(conn, prospect_id)

    try:
        conversation_events_repo.append_event(
            conn,
            prospect_id=prospect_id,
            direction=direction,
            content=content,
            authored_by=authored_by,
            source=source,
        )
        audit_repo.write_audit(
            conn,
            entity_type="prospect",
            entity_id=prospect_id,
            action="reply_recorded",
            actor=actor,
            metadata={"state": prospect["state"], "direction": direction},
        )
        conn.commit()
        return prospects_repo.get_prospect(conn, prospect_id)
    except Exception:
        conn.rollback()
        raise


# --- terminal transitions (sticky) ---

def _record_terminal(conn, *, prospect_id, to_state, action, actor):
    prospect = _get_prospect(conn, prospect_id)
    if prospect["state"] == to_state:
        return prospect  # idempotent
    assert_transition_allowed(prospect["state"], to_state)
    return _transition(conn, prospect, to_state, actor=actor, action=action)


def record_opt_out(conn, *, prospect_id, actor="user"):
    """Mark the contact as opted-out (terminal) and set the person's global DNC.

    Opt-out is a person-level "stop contacting me", so it both transitions the
    prospect to the sticky ``OPTED_OUT`` terminal state and turns on the shared
    ``people.do_not_contact`` flag (reason ``opted_out``). Both writes, plus both
    audit events, commit in a single transaction.
    """
    prospect = _get_prospect(conn, prospect_id)
    if prospect["state"] == OPTED_OUT:
        return prospect  # idempotent
    assert_transition_allowed(prospect["state"], OPTED_OUT)
    person_id = prospect["person_id"]
    try:
        prospects_repo.set_state(conn, prospect["id"], OPTED_OUT)
        if person_id is not None:
            people_repo.set_dnc(
                conn, person_id, reason=DNC_REASON_OPTED_OUT, actor=actor
            )
        audit_repo.write_audit(
            conn,
            entity_type="prospect",
            entity_id=prospect["id"],
            action="opted_out",
            actor=actor,
            metadata={"old_state": prospect["state"], "new_state": OPTED_OUT},
        )
        if person_id is not None:
            audit_repo.write_audit(
                conn,
                entity_type="person",
                entity_id=person_id,
                action="dnc_set",
                actor=actor,
                metadata={"reason": DNC_REASON_OPTED_OUT, "prospect_id": prospect["id"]},
            )
        conn.commit()
        return prospects_repo.get_prospect(conn, prospect["id"])
    except Exception:
        conn.rollback()
        raise


def record_decline(conn, *, prospect_id, actor="user"):
    """Mark the invitation/request as declined (terminal)."""
    return _record_terminal(
        conn, prospect_id=prospect_id, to_state=DECLINED, action="declined", actor=actor
    )


def record_disconnect(conn, *, prospect_id, actor="user"):
    """Mark the connection as removed (terminal)."""
    return _record_terminal(
        conn,
        prospect_id=prospect_id,
        to_state=DISCONNECTED,
        action="disconnected",
        actor=actor,
    )
