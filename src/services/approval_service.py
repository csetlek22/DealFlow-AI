"""Approval flow service (T21, issue #21): the single human gate.

The operator is the only path from a staged draft to an executable action.
``list_pending`` renders the review queue with full per-person context;
``approve``/``reject``/``expire`` record one visible, append-only operator
decision each (audit via ``write_audit``), re-running the domain rules gate
(DNC, funnel state machine, escalation) immediately before the write so a
person blocked since staging can never be approved. ``edit`` replaces a
pending draft with a new version that stays pending (content is never
rewritten). ``expire_stale`` reverts approvals older than
``APPROVAL_TTL_DAYS`` back to pending; only non-stale approved drafts are
ever ``list_approved`` (the seam the executor of a later ticket consumes).

Nothing here performs an outbound action: approvals survive a restart in
SQLite and execute only when a later manual run starts.
"""

from datetime import datetime, timedelta

from domain import evidence as rules
from domain.connection_state import (
    DoNotContactError,
    InvalidTransition,
    UnresolvedReviewError,
    can_record_outbound,
    is_person_dnc,
)
from logging_config import get_logger
from services import dnc as dnc_guard
from services import guards
from storage.ids import now_iso
from storage.repositories import audit as audit_repo
from storage.repositories import conversation_events as events_repo
from storage.repositories import people as people_repo
from storage.repositories import prospects as prospects_repo
from storage.repositories import reply_drafts as drafts_repo

logger = get_logger(__name__)

STATUS_PROPOSED = "proposed"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_EXPIRED = "expired"
STATUS_ESCALATED = "escalated"
STATUS_REPLACED = "replaced"

DECISIONS = (STATUS_APPROVED, STATUS_REJECTED, STATUS_EXPIRED)

# An approval older than this reverts to pending and can never execute.
APPROVAL_TTL_DAYS = 7

ACTION_BLOCKED = "reply_draft_blocked"
ACTION_APPROVED = "reply_draft_approved"
ACTION_REJECTED = "reply_draft_rejected"
ACTION_EXPIRED = "reply_draft_expired"
ACTION_EDITED = "reply_draft_edited"
ACTION_STALE = "reply_draft_approval_expired"
ACTION_APPROVAL_BLOCKED = "reply_draft_approval_blocked"

BLOCK_DNC = "do-not-contact"
BLOCK_FUNNEL_STATE = "funnel-state"
BLOCK_ESCALATION = "escalation"


class ApprovalBlocked(Exception):
    """A domain rule refused the requested approval decision."""


def list_pending(conn, *, now=None):
    """Return every pending (``proposed``) draft with full review context."""
    rows = conn.execute(
        "SELECT d.id, d.run_id, d.idea_id, d.prospect_id, d.content, d.language, "
        "       d.draft_version, d.escalation_reason, d.created_at, d.updated_at, "
        "       p.state AS prospect_state, pp.name AS person_name, "
        "       i.name AS idea_name "
        "FROM reply_drafts d "
        "JOIN prospects p ON p.id = d.prospect_id "
        "JOIN ideas i ON i.id = d.idea_id "
        "LEFT JOIN people pp ON pp.id = p.person_id "
        "WHERE d.is_latest = 1 AND d.status = ? "
        "ORDER BY d.created_at ASC, d.id ASC",
        (STATUS_PROPOSED,),
    ).fetchall()
    return [dict(row) for row in rows]


def list_approved(conn, *, now=None):
    """Return approved, non-stale drafts: the only executable set (later #22)."""
    cutoff = _cutoff(now)
    rows = conn.execute(
        "SELECT d.id, d.run_id, d.idea_id, d.prospect_id, d.content, "
        "       d.language, d.draft_version, d.approved_at, d.created_at, "
        "       d.updated_at "
        "FROM reply_drafts d "
        "WHERE d.is_latest = 1 AND d.status = ? AND d.approved_at >= ? "
        "ORDER BY d.approved_at ASC, d.id ASC",
        (STATUS_APPROVED, cutoff),
    ).fetchall()
    return [dict(row) for row in rows]


def assert_draft_allowed(conn, prospect, *, action="stage a reply draft"):
    """Raise if domain rules refuse an outbound draft/approval for this prospect.

    Reuses the existing single sources of truth: the shared DNC guard, the
    funnel's outbound-transition guard, and the unresolved-review guard.
    """
    dnc_guard.assert_person_not_dnc(conn, prospect["person_id"], action=action)
    if not can_record_outbound(prospect["state"]):
        raise InvalidTransition(
            f"Prospect {prospect['id']} is in state {prospect['state']!r}; "
            f"cannot {action} (the funnel only records outbound from "
            "MESSAGE_READY/DISCOVERY_ACTIVE)."
        )
    guards.assert_no_unresolved_review(conn, prospect)


def block_reason(conn, prospect):
    """Return the rule id blocking ``prospect``, or ``None`` when allowed.

    Used by staging to refuse a draft *before* it becomes an approval, so a
    blocked person is never silently skipped: the caller records the refusal.
    """
    person = (
        people_repo.get_person(conn, prospect["person_id"])
        if prospect["person_id"]
        else None
    )
    if is_person_dnc(person):
        return BLOCK_DNC
    if not can_record_outbound(prospect["state"]):
        return BLOCK_FUNNEL_STATE
    if _has_escalation(conn, prospect["id"]):
        return BLOCK_ESCALATION
    return None


def approve(conn, draft_id, *, actor="user", now=None):
    """Record the operator's approval after re-running the rules gate."""
    return _decide(conn, draft_id, STATUS_APPROVED, actor=actor, now=now)


def bulk_approve(conn, draft_ids, *, actor="user", now=None):
    """Approve several pending drafts in one operator gesture.

    Bulk is allowed, but a draft the rules gate refuses is reported (and
    audited) rather than skipped: the caller sees exactly which decisions
    could not be made and why. Returns
    ``{"approved": [draft_id, ...], "blocked": [{"draft_id", "reason"}, ...]}``.
    """
    approved, blocked = [], []
    for draft_id in draft_ids:
        try:
            approved.append(approve(conn, draft_id, actor=actor, now=now)["id"])
        except (ApprovalBlocked, InvalidTransition) as exc:
            blocked.append({"draft_id": draft_id, "reason": str(exc)})
    return {"approved": approved, "blocked": blocked}


def reject(conn, draft_id, *, actor="user", now=None):
    """Record the operator's rejection (append-only, visible decision)."""
    return _decide(conn, draft_id, STATUS_REJECTED, actor=actor, now=now)


def expire(conn, draft_id, *, actor="user", now=None):
    """Record the operator's manual expiry of a pending (or stale) draft."""
    draft = _get(conn, draft_id)
    if draft["status"] not in (STATUS_PROPOSED, STATUS_APPROVED):
        raise InvalidTransition(
            f"Cannot expire a draft in status {draft['status']!r}."
        )
    return _write_decision(conn, draft, STATUS_EXPIRED, actor=actor, now=now)


def edit(conn, draft_id, *, content, actor="user", now=None):
    """Replace a pending draft with an edited version (still pending)."""
    content = (content or "").strip()
    if not content:
        raise ValueError("Edited draft content must be non-empty.")
    draft = _get(conn, draft_id)
    if draft["status"] != STATUS_PROPOSED:
        raise InvalidTransition(
            f"Cannot edit a draft in status {draft['status']!r}; only pending "
            "drafts are editable."
        )
    ts = now or now_iso()
    prior = drafts_repo.latest(conn, draft["prospect_id"])
    version = (prior["draft_version"] + 1) if prior else 1
    drafts_repo.supersede_and_mark(
        conn, draft["prospect_id"], status=STATUS_REPLACED, now=ts
    )
    new_id = drafts_repo.insert_draft(
        conn,
        run_id=draft["run_id"],
        idea_id=draft["idea_id"],
        prospect_id=draft["prospect_id"],
        content=content,
        language=draft["language"],
        draft_version=version,
        status=STATUS_PROPOSED,
        escalation_reason=None,
        now=ts,
    )
    audit_repo.write_audit(
        conn,
        entity_type="reply_draft",
        entity_id=new_id,
        action=ACTION_EDITED,
        actor=actor,
        metadata={
            "prospect_id": draft["prospect_id"],
            "replaces": draft_id,
            "draft_version": version,
            "at": ts,
        },
    )
    conn.commit()
    return _get(conn, new_id)


def expire_stale(conn, *, now=None, actor="system"):
    """Revert approvals older than the TTL back to pending (they cannot run)."""
    cutoff = _cutoff(now)
    stale = conn.execute(
        "SELECT id, prospect_id, approved_at FROM reply_drafts "
        "WHERE is_latest = 1 AND status = ? AND approved_at < ?",
        (STATUS_APPROVED, cutoff),
    ).fetchall()
    ts = now or now_iso()
    for row in stale:
        _write_decision(
            conn, dict(row, status=STATUS_APPROVED), STATUS_PROPOSED,
            actor=actor, now=ts, action=ACTION_STALE,
        )
    return len(stale)


def _decide(conn, draft_id, status, *, actor, now):
    draft = _get(conn, draft_id)
    if draft["status"] != STATUS_PROPOSED:
        raise InvalidTransition(
            f"Cannot move a draft from {draft['status']!r} to {status!r}; "
            "only pending drafts take an operator decision."
        )
    if status == STATUS_APPROVED:
        _gate(conn, draft, actor=actor, now=now)
    return _write_decision(conn, draft, status, actor=actor, now=now)


def _gate(conn, draft, *, actor, now):
    """Rules gate immediately before the approval write (never silent)."""
    prospect = prospects_repo.get_prospect(conn, draft["prospect_id"])
    reason = None
    try:
        assert_draft_allowed(conn, prospect, action="approve a reply draft")
        if draft["escalation_reason"] or _has_escalation(conn, draft["prospect_id"]):
            raise ApprovalBlocked(
                f"Conversation is escalated ({draft['escalation_reason'] or 'trigger'}); "
                "an operator must handle it, not an approval."
            )
    except (ApprovalBlocked, DoNotContactError, UnresolvedReviewError, InvalidTransition) as exc:
        reason = str(exc)
    if reason is None:
        return
    audit_repo.write_audit(
        conn,
        entity_type="reply_draft",
        entity_id=draft["id"],
        action=ACTION_APPROVAL_BLOCKED,
        actor=actor,
        metadata={"prospect_id": draft["prospect_id"], "reason": reason, "at": now or now_iso()},
    )
    conn.commit()
    raise ApprovalBlocked(reason)


def _write_decision(conn, draft, status, *, actor, now, action=None):
    ts = now or now_iso()
    actions = {
        STATUS_APPROVED: ACTION_APPROVED,
        STATUS_REJECTED: ACTION_REJECTED,
        STATUS_EXPIRED: ACTION_EXPIRED,
        STATUS_PROPOSED: ACTION_STALE,
    }
    approved_at = ts if status == STATUS_APPROVED else None
    try:
        drafts_repo.set_status(
            conn, draft["id"], status=status, now=ts, approved_at=approved_at
        )
        audit_repo.write_audit(
            conn,
            entity_type="reply_draft",
            entity_id=draft["id"],
            action=action or actions[status],
            actor=actor,
            metadata={
                "prospect_id": draft["prospect_id"],
                "status": status,
                "draft_version": dict(draft).get("draft_version"),
                "at": ts,
            },
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return _get(conn, draft["id"])


def _get(conn, draft_id):
    row = drafts_repo.get_draft(conn, draft_id)
    if row is None:
        raise ValueError(f"Reply draft not found: {draft_id}")
    return row


def _cutoff(now):
    ts = datetime.fromisoformat(now or now_iso())
    return (ts - timedelta(days=APPROVAL_TTL_DAYS)).isoformat()


def _has_escalation(conn, prospect_id):
    """True when any stored inbound message carries an escalation trigger."""
    for event in events_repo.list_events(conn, prospect_id):
        if event["direction"] != "inbound":
            continue
        if rules.detect_escalation(event["content"] or ""):
            return True
    return False
