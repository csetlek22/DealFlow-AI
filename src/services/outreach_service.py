"""Outreach service (T3): invitation-note drafting and manual send recording.

Thin orchestration over the outreach/prospect repositories plus the note
generator. Every state-changing operation writes an ``audit_events`` row in the
same transaction as the mutation (append-only), and the invitation-send gate
(I2) is enforced here — a non-empty note is required before ``sent_at`` /
``sent_by`` can be recorded. Nothing here sends to LinkedIn (ADR-001); the only
"send" is the human recording that they sent the invitation manually.
"""

import sqlite3

from agents import invite_note as invite_note_agent
from domain import invite_note
from domain.connection_state import (
    ConcurrentOutreachViolation,
    GateViolation,
    InvalidTransition,
    UnresolvedReviewError,
    assert_transition_allowed,
)
from schemas import PlaybookConfig
from storage.repositories import audit as audit_repo
from storage.repositories import dedup_reviews as dedup_reviews_repo
from storage.repositories import ideas as ideas_repo
from storage.repositories import organizations as organizations_repo
from storage.repositories import outreach as outreach_repo
from storage.repositories import people as people_repo
from storage.repositories import prospects as prospects_repo
from services import dnc as dnc_guard
from services import idea_service

DISCOVERED = "DISCOVERED"
QUALIFIED = "QUALIFIED"
INVITE_READY = "INVITE_READY"
INVITE_SENT = "INVITE_SENT"

# The exact message SQLite emits for the partial unique index that backs I6.
_ACTIVE_OUTREACH_VIOLATION_MSG = "UNIQUE constraint failed: prospects.person_id"


def _playbook_config(conn, idea_id):
    latest = idea_service.latest_playbook(conn, idea_id)
    if latest is None:
        return PlaybookConfig()
    return PlaybookConfig.model_validate_json(latest["config"])


def _assert_no_conflicting_outreach(conn, prospect):
    """Raise ``ConcurrentOutreachViolation`` if the person has active outreach elsewhere."""
    if prospect["person_id"] is None:
        return
    existing = prospects_repo.find_active_outreach_for_person(
        conn, prospect["person_id"], exclude_idea_id=prospect["idea_id"]
    )
    if existing is not None:
        raise ConcurrentOutreachViolation(
            f"Person {prospect['person_id']} already has active outreach "
            f"in idea {existing['idea_id']}."
        )


def _assert_no_unresolved_review(conn, prospect):
    """Raise ``UnresolvedReviewError`` if the prospect's org has a pending dedup review."""
    if dedup_reviews_repo.has_pending_review(conn, prospect["organization_id"]):
        raise UnresolvedReviewError(
            f"Organization {prospect['organization_id']} has an unresolved "
            "deduplication review; this action is blocked."
        )


def _prospect_context(conn, prospect, cfg):
    person = (
        people_repo.get_person(conn, prospect["person_id"])
        if prospect["person_id"]
        else None
    )
    org = organizations_repo.get_organization(conn, prospect["organization_id"])
    idea = ideas_repo.get_idea(conn, prospect["idea_id"])
    return {
        "person_name": (person["name"] if person else "") or "",
        "person_title": (person["title"] if person else "") or "",
        "organization": (org["name"] if org else "") or "",
        "industry": (org["industry"] if org else "") or "",
        "idea_hypothesis": (idea["hypothesis"] if idea else "") or "",
        "rationale": prospect["rationale"] or "",
        "guidelines": cfg.invitation_guidelines,
        "tone": cfg.tone,
    }


# --- reads ---

def list_queue(conn):
    """Return the outreach queue enriched with each idea's playbook settings."""
    result = []
    for row in outreach_repo.list_queue(conn):
        cfg = _playbook_config(conn, row["idea_id"])
        item = dict(row)
        item["max_chars"] = cfg.invitation_note_max_chars
        item["playbook_language"] = cfg.language
        item["guidelines"] = cfg.invitation_guidelines
        item["tone"] = cfg.tone
        result.append(item)
    return result


def get_outreach(conn, prospect_id):
    """Return the outreach row for a prospect, or ``None``."""
    return outreach_repo.find_by_prospect(conn, prospect_id)


# --- writes ---

def mark_qualified(conn, *, prospect_id, actor="user"):
    """Move a pre-outreach prospect (DISCOVERED or REVIEW_REQUIRED) to QUALIFIED.

    This is the smallest practical T3 qualification action; it does not build the
    full qualification pipeline (T4). Qualification is blocked while the
    prospect's organization has an unresolved dedup review.
    """
    prospect = prospects_repo.get_prospect(conn, prospect_id)
    if prospect is None:
        raise ValueError(f"Prospect not found: {prospect_id}")

    assert_transition_allowed(prospect["state"], QUALIFIED)
    _assert_no_unresolved_review(conn, prospect)

    try:
        prospects_repo.set_state(conn, prospect_id, QUALIFIED)
        audit_repo.write_audit(
            conn,
            entity_type="prospect",
            entity_id=prospect_id,
            action="prospect_qualified",
            actor=actor,
            metadata={"old_state": prospect["state"], "new_state": QUALIFIED},
        )
        conn.commit()
        return prospects_repo.get_prospect(conn, prospect_id)
    except Exception:
        conn.rollback()
        raise


def save_note(conn, *, prospect_id, note, language, actor="user"):
    """Persist an edited draft note (validating length/language; never truncating).

    Drafting a note for a QUALIFIED prospect moves it to ``INVITE_READY`` (the
    only drafting transition). A sent campaign is frozen: attempting to edit it
    raises ``GateViolation``. A prospect whose organization has an unresolved
    dedup review is always blocked, whether drafting or re-drafting.
    """
    language = invite_note.normalize_language(language)
    prospect = prospects_repo.get_prospect(conn, prospect_id)
    if prospect is None:
        raise ValueError(f"Prospect not found: {prospect_id}")

    dnc_guard.assert_person_not_dnc(conn, prospect["person_id"], action="prepare an invitation")

    cfg = _playbook_config(conn, prospect["idea_id"])
    invite_note.assert_within_limit(note, cfg.invitation_note_max_chars)

    existing = outreach_repo.find_by_prospect(conn, prospect_id)
    if existing is not None and existing["sent_at"] is not None:
        raise GateViolation("Invitation already sent; the note is frozen.")

    _assert_no_unresolved_review(conn, prospect)

    new_state = prospect["state"]
    if prospect["state"] != INVITE_READY:
        # QUALIFIED -> INVITE_READY is the only drafting transition. It also
        # enforces the cross-idea rule (I6).
        assert_transition_allowed(prospect["state"], INVITE_READY)
        _assert_no_conflicting_outreach(conn, prospect)
        new_state = INVITE_READY

    try:
        outreach_repo.get_or_create(conn, prospect_id)
        changed = outreach_repo.set_note(conn, prospect_id, note, language)
        if changed == 0:
            raise GateViolation("Invitation already sent; the note is frozen.")
        if new_state != prospect["state"]:
            prospects_repo.set_state(conn, prospect_id, new_state)
        audit_repo.write_audit(
            conn,
            entity_type="prospect",
            entity_id=prospect_id,
            action="invite_note_saved",
            actor=actor,
            metadata={
                "old_state": prospect["state"],
                "new_state": new_state,
                "language": language,
            },
        )
        conn.commit()
        return outreach_repo.find_by_prospect(conn, prospect_id)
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


def generate_note(conn, *, prospect_id, language=None, actor="user", model=None):
    """Generate a note for a prospect and persist it as the draft.

    ``language`` defaults to the idea's playbook language. One controlled
    regeneration happens on over-length output; a still-too-long note raises
    ``InviteNoteTooLong`` rather than being silently truncated.
    """
    prospect = prospects_repo.get_prospect(conn, prospect_id)
    if prospect is None:
        raise ValueError(f"Prospect not found: {prospect_id}")

    cfg = _playbook_config(conn, prospect["idea_id"])
    lang = invite_note.normalize_language(language or cfg.language)
    context = _prospect_context(conn, prospect, cfg)
    note = invite_note_agent.generate_invite_note(
        context=context,
        max_chars=cfg.invitation_note_max_chars,
        language=lang,
        model=model,
    )
    save_note(conn, prospect_id=prospect_id, note=note, language=lang, actor=actor)
    return note


def record_invitation_sent(conn, *, prospect_id, sent_by, actor="user"):
    """Record that the invitation was sent manually (gate invariant I2).

    Requires a non-empty note (``GateViolation`` otherwise), an unresolved-free
    organization (``UnresolvedReviewError`` otherwise), and transitions
    ``INVITE_READY`` → ``INVITE_SENT``, setting ``sent_at``/``sent_by``. Recording
    an already-sent invitation is idempotent (does not overwrite the original).
    """
    prospect = prospects_repo.get_prospect(conn, prospect_id)
    if prospect is None:
        raise ValueError(f"Prospect not found: {prospect_id}")

    dnc_guard.assert_person_not_dnc(conn, prospect["person_id"], action="record an invitation as sent")

    outreach_row = outreach_repo.find_by_prospect(conn, prospect_id)
    if outreach_row is None or not invite_note.is_non_empty(outreach_row["note"]):
        raise GateViolation(
            "A non-empty invitation note is required before sending."
        )

    if prospect["state"] == INVITE_SENT:
        return {"prospect_id": prospect_id, "state": INVITE_SENT, "created": False}
    assert_transition_allowed(prospect["state"], INVITE_SENT)
    _assert_no_unresolved_review(conn, prospect)

    try:
        outreach_repo.mark_sent(conn, prospect_id, sent_by)
        prospects_repo.set_state(conn, prospect_id, INVITE_SENT)
        audit_repo.write_audit(
            conn,
            entity_type="prospect",
            entity_id=prospect_id,
            action="invitation_sent",
            actor=actor,
            metadata={
                "old_state": INVITE_READY,
                "new_state": INVITE_SENT,
                "sent_by": sent_by,
            },
        )
        conn.commit()
        return {"prospect_id": prospect_id, "state": INVITE_SENT, "created": True}
    except Exception:
        conn.rollback()
        raise
