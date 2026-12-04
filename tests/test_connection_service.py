"""Service-level tests for the strict connection acceptance gate (T4).

Covers gate scenarios 1–7 and invariants I1–I6: no-invite, pending-invite,
reply-before-acceptance, acceptance-without-invite (→ REVIEW_REQUIRED),
valid-acceptance-unlocks, no-automated-send, opt-out-stops-follow-up, audit
events on every transition, and cross-idea outreach uniqueness.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain.connection_state import (
    ACCEPTED_VERIFIED,
    INVITE_SENT,
    MESSAGE_READY,
    OPTED_OUT,
    REVIEW_REQUIRED,
    ConcurrentOutreachViolation,
    GateViolation,
    InvalidTransition,
    UnresolvedReviewError,
)
from services import connection_service, idea_service, identity_service, outreach_service
from storage.db import connect
from storage.repositories import dedup_reviews as dedup_reviews_repo
from storage.repositories import outreach as outreach_repo
from storage.repositories import prospects as prospects_repo


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _make_prospect(conn, state="INVITE_READY"):
    idea_id = idea_service.create_idea(conn, name="Idea")
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(
        conn, name="Jane Doe", organization_id=org.id
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state=state,
    )
    return result["id"]


def _to_invite_sent(conn, prospect_id):
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hello Jane", language="en"
    )
    outreach_service.record_invitation_sent(
        conn, prospect_id=prospect_id, sent_by="alice"
    )


def _audit_rows(conn, action):
    return conn.execute(
        "SELECT * FROM audit_events WHERE action = ? ORDER BY created_at",
        (action,),
    ).fetchall()


def _state(conn, prospect_id):
    return prospects_repo.get_prospect(conn, prospect_id)["state"]


# --- scenario 4: acceptance without invitation → REVIEW_REQUIRED ---


def test_acceptance_without_invitation_routes_to_review(conn):
    prospect_id = _make_prospect(conn, state="INVITE_READY")

    with pytest.raises(GateViolation):
        connection_service.record_acceptance(
            conn,
            prospect_id=prospect_id,
            accepted_by="user",
            acceptance_method="manual",
        )

    row = prospects_repo.get_prospect(conn, prospect_id)
    assert row["state"] == REVIEW_REQUIRED
    assert row["review_reason"] == "acceptance_without_invitation"
    # No acceptance fields were recorded.
    outreach = outreach_repo.find_by_prospect(conn, prospect_id)
    assert outreach is None or outreach["accepted_at"] is None


# --- scenario 1: no invitation note cannot enter post-acceptance ---


def test_no_note_cannot_enter_messaging(conn):
    prospect_id = _make_prospect(conn, state="QUALIFIED")
    with pytest.raises(InvalidTransition):
        connection_service.mark_message_ready(conn, prospect_id=prospect_id)
    assert _state(conn, prospect_id) == "QUALIFIED"


# --- scenario 2: pending invitation cannot enter messaging until acceptance ---


def test_pending_invitation_cannot_enter_messaging(conn):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)

    with pytest.raises(InvalidTransition):
        connection_service.mark_message_ready(conn, prospect_id=prospect_id)

    assert _state(conn, prospect_id) == INVITE_SENT


# --- scenario 3: reply before acceptance does not advance state ---


def test_reply_before_acceptance_does_not_advance(conn):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)

    connection_service.record_reply(
        conn, prospect_id=prospect_id, content="Thanks for reaching out!"
    )

    assert _state(conn, prospect_id) == INVITE_SENT
    events = conn.execute(
        "SELECT * FROM conversation_events WHERE prospect_id = ?", (prospect_id,)
    ).fetchall()
    assert len(events) == 1
    assert events[0]["direction"] == "inbound"
    assert "acceptance_verified" not in [a["action"] for a in
        conn.execute("SELECT action FROM audit_events").fetchall()]


# --- scenario 5: valid acceptance unlocks MESSAGE_READY ---


def test_valid_acceptance_unlocks_messaging(conn):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)

    result = connection_service.record_acceptance(
        conn,
        prospect_id=prospect_id,
        accepted_by="user",
        acceptance_method="manual",
    )

    assert result["state"] == ACCEPTED_VERIFIED
    assert result["created"] is True
    assert _state(conn, prospect_id) == ACCEPTED_VERIFIED

    outreach = outreach_repo.find_by_prospect(conn, prospect_id)
    assert outreach["accepted_at"] is not None
    assert outreach["accepted_by"] == "user"
    assert outreach["acceptance_method"] == "manual"

    audits = _audit_rows(conn, "acceptance_verified")
    assert len(audits) == 1
    assert audits[0]["entity_id"] == prospect_id
    assert audits[0]["metadata"].find("ACCEPTED_VERIFIED") != -1

    # Then it can advance to MESSAGE_READY.
    connection_service.mark_message_ready(conn, prospect_id=prospect_id)
    assert _state(conn, prospect_id) == MESSAGE_READY


# --- I3: acceptance method / actor required ---


def test_acceptance_requires_method(conn):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)

    with pytest.raises(GateViolation):
        connection_service.record_acceptance(
            conn, prospect_id=prospect_id, accepted_by="user", acceptance_method=""
        )

    assert _state(conn, prospect_id) == INVITE_SENT
    assert outreach_repo.find_by_prospect(conn, prospect_id)["accepted_at"] is None


@pytest.mark.parametrize("method", ["reply-observation", "AI-inferred", "garbage-value"])
def test_acceptance_rejects_non_verification_method(conn, method):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)

    with pytest.raises(GateViolation):
        connection_service.record_acceptance(
            conn, prospect_id=prospect_id, accepted_by="user", acceptance_method=method,
        )

    assert _state(conn, prospect_id) == INVITE_SENT
    assert outreach_repo.find_by_prospect(conn, prospect_id)["accepted_at"] is None


def test_acceptance_requires_accepted_by(conn):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)

    with pytest.raises(GateViolation):
        connection_service.record_acceptance(
            conn, prospect_id=prospect_id, accepted_by="  ", acceptance_method="manual"
        )

    assert _state(conn, prospect_id) == INVITE_SENT


def test_acceptance_is_idempotent(conn):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)

    first = connection_service.record_acceptance(
        conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
    )
    second = connection_service.record_acceptance(
        conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
    )

    assert first["created"] is True
    assert second["created"] is False
    assert len(_audit_rows(conn, "acceptance_verified")) == 1


def test_acceptance_does_not_regress_post_acceptance_state(conn):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)
    connection_service.record_acceptance(
        conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
    )
    connection_service.mark_message_ready(conn, prospect_id=prospect_id)
    assert _state(conn, prospect_id) == MESSAGE_READY

    # Re-recording acceptance after the gate has already been cleared must not
    # regress an accepted contact back to REVIEW_REQUIRED (no such transition).
    with pytest.raises(InvalidTransition):
        connection_service.record_acceptance(
            conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
        )

    assert _state(conn, prospect_id) == MESSAGE_READY


# --- terminal stickiness (scenario 7) ---


def test_opt_out_stops_follow_up(conn):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)

    connection_service.record_opt_out(conn, prospect_id=prospect_id)
    assert _state(conn, prospect_id) == OPTED_OUT

    with pytest.raises(InvalidTransition):
        connection_service.mark_message_ready(conn, prospect_id=prospect_id)
    with pytest.raises(GateViolation):
        connection_service.record_acceptance(
            conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
        )

    # Re-recording opt-out is idempotent.
    connection_service.record_opt_out(conn, prospect_id=prospect_id)
    assert _state(conn, prospect_id) == OPTED_OUT


# --- audit on every transition ---


def test_every_transition_writes_audit(conn):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)
    connection_service.record_acceptance(
        conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
    )
    connection_service.mark_message_ready(conn, prospect_id=prospect_id)
    connection_service.record_opt_out(conn, prospect_id=prospect_id)

    audits = conn.execute(
        "SELECT action FROM audit_events WHERE entity_id = ? ORDER BY created_at",
        (prospect_id,),
    ).fetchall()
    actions = [a["action"] for a in audits]
    assert "acceptance_verified" in actions
    assert "message_ready" in actions
    assert "opted_out" in actions


# --- unresolved dedup review blocks messaging ---


def test_acceptance_blocked_by_pending_review(conn):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)
    org_id = conn.execute(
        "SELECT organization_id FROM prospects WHERE id = ?", (prospect_id,)
    ).fetchone()["organization_id"]
    candidate = identity_service.add_organization(
        conn, name="Acme Duplicate", domain="acmedup.com"
    )
    dedup_reviews_repo.create_review(
        conn, organization_id=org_id, candidate_id=candidate.id, reason="dup"
    )

    with pytest.raises(UnresolvedReviewError):
        connection_service.record_acceptance(
            conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
        )

    assert _state(conn, prospect_id) == INVITE_SENT


def test_acceptance_succeeds_after_dedup_review_resolved(conn):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)
    original = conn.execute(
        "SELECT organization_id, person_id FROM prospects WHERE id = ?",
        (prospect_id,),
    ).fetchone()
    candidate = identity_service.add_organization(
        conn, name="Acme Duplicate", domain="acmedup.com"
    )
    review_id = dedup_reviews_repo.create_review(
        conn,
        organization_id=original["organization_id"],
        candidate_id=candidate.id,
        reason="dup",
    )

    with pytest.raises(UnresolvedReviewError):
        connection_service.record_acceptance(
            conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
        )

    identity_service.resolve_dedup_review(
        conn, review_id, resolution="same", resolved_by="alice"
    )

    # The prospect and its person were merged onto the canonical organization.
    merged = conn.execute(
        "SELECT organization_id, person_id FROM prospects WHERE id = ?",
        (prospect_id,),
    ).fetchone()
    assert merged["organization_id"] == candidate.id
    assert merged["person_id"] == original["person_id"]

    # The review no longer blocks the gate: acceptance succeeds end-to-end.
    result = connection_service.record_acceptance(
        conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
    )
    assert result["state"] == "ACCEPTED_VERIFIED"


# --- archived idea blocks acceptance (gate condition 4) ---


def test_acceptance_blocked_by_archived_idea(conn):
    prospect_id = _make_prospect(conn)
    _to_invite_sent(conn, prospect_id)
    idea_id = conn.execute(
        "SELECT idea_id FROM prospects WHERE id = ?", (prospect_id,)
    ).fetchone()["idea_id"]
    idea_service.archive_idea(conn, idea_id=idea_id)

    with pytest.raises(GateViolation):
        connection_service.record_acceptance(
            conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
        )

    assert _state(conn, prospect_id) == INVITE_SENT


# --- cross-idea uniqueness (I6) ---


def test_single_idea_rule_rejects_second_attachment_across_lifecycle(conn):
    """One person, one Idea (spec #17 US17): no second attach, ever.

    The rule is enforced at attach time regardless of the first prospect's
    state — including after it reaches a terminal state — so a person can never
    hold prospects on two Ideas.
    """
    idea_a = idea_service.create_idea(conn, name="Idea A")
    idea_b = idea_service.create_idea(conn, name="Idea B")
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(
        conn, name="Jane Doe", organization_id=org.id
    )

    a = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_a,
        organization_id=org.id,
        person_id=person_id,
        state="INVITE_READY",
    )
    outreach_service.save_note(
        conn, prospect_id=a["id"], note="Hello", language="en"
    )
    outreach_service.record_invitation_sent(conn, prospect_id=a["id"], sent_by="alice")
    connection_service.record_acceptance(
        conn, prospect_id=a["id"], accepted_by="user", acceptance_method="manual"
    )

    # Active (accepted) outreach in idea A: a second attach in idea B is
    # rejected before any outreach work happens.
    with pytest.raises(ConcurrentOutreachViolation):
        identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_b,
            organization_id=org.id,
            person_id=person_id,
            state="QUALIFIED",
        )

    # Still rejected once idea A's campaign is terminal: the rule is about the
    # person's Idea membership, not the outreach state.
    connection_service.record_disconnect(conn, prospect_id=a["id"])
    with pytest.raises(ConcurrentOutreachViolation):
        identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_b,
            organization_id=org.id,
            person_id=person_id,
            state="QUALIFIED",
        )

    # Nothing was written for either blocked attach.
    count = conn.execute(
        "SELECT COUNT(*) FROM prospects WHERE person_id = ?", (person_id,)
    ).fetchone()[0]
    assert count == 1


# --- no automated send path ---


def test_no_automated_send_path():
    public = [name for name in dir(connection_service) if not name.startswith("_")]
    assert "record_acceptance" in public
    assert "record_reply" in public
    for forbidden in ("send", "send_message", "send_all", "auto_send"):
        assert forbidden not in public
