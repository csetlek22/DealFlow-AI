"""Service-level tests for invitation notes and the manual send gate (T3).

Covers:
- Draft persistence, length/language validation, and the pre-outreach →
  INVITE_READY transition.
- The I2 gate: a non-empty note is required before ``sent_at``/``sent_by``.
- Idempotent send recording (no duplicate invitation) and frozen drafts.
- Transactional rollback when the audit write fails.
- Generation via a fake model (English and Turkish), with no bulk-send path.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain.connection_state import (
    ConcurrentOutreachViolation,
    GateViolation,
    InvalidTransition,
    UnresolvedReviewError,
)
from domain.invite_note import InviteNoteTooLong
from schemas import InviteNote
from services import idea_service, identity_service, outreach_service
from storage.db import connect
from storage.repositories import dedup_reviews as dedup_reviews_repo
from storage.repositories import outreach as outreach_repo
from storage.repositories import prospects as prospects_repo


class FakeChain:
    def __init__(self, note):
        self.note = note
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return InviteNote(note=self.note)


class FakeModel:
    def __init__(self, note):
        self.chain = FakeChain(note)

    def with_structured_output(self, schema):
        return self.chain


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


def _audit_rows(conn, action):
    return conn.execute(
        "SELECT * FROM audit_events WHERE action = ? ORDER BY created_at",
        (action,),
    ).fetchall()


def _set_playbook(conn, idea_id, **fields):
    idea_service.create_playbook(conn, idea_id=idea_id, config=fields)


# --- save_note ---


def test_save_note_persists_and_audits(conn):
    prospect_id = _make_prospect(conn)

    row = outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hello Jane", language="en"
    )

    assert row["note"] == "Hello Jane"
    assert row["language"] == "en"
    assert row["char_count"] == len("Hello Jane")
    assert len(_audit_rows(conn, "invite_note_saved")) == 1


def test_save_note_moves_qualified_to_invite_ready(conn):
    prospect_id = _make_prospect(conn, state="QUALIFIED")

    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hi", language="en"
    )

    from storage.repositories import prospects as prospects_repo

    assert prospects_repo.get_prospect(conn, prospect_id)["state"] == "INVITE_READY"


def test_save_note_rejects_from_discovered(conn):
    prospect_id = _make_prospect(conn, state="DISCOVERED")

    with pytest.raises(InvalidTransition):
        outreach_service.save_note(
            conn, prospect_id=prospect_id, note="Hi", language="en"
        )


def test_save_note_rejects_from_discovered_creates_no_outreach_row(conn):
    prospect_id = _make_prospect(conn, state="DISCOVERED")

    with pytest.raises(InvalidTransition):
        outreach_service.save_note(
            conn, prospect_id=prospect_id, note="Hi", language="en"
        )

    assert outreach_repo.find_by_prospect(conn, prospect_id) is None


def test_save_note_rejects_from_review_required(conn):
    prospect_id = _make_prospect(conn, state="REVIEW_REQUIRED")

    with pytest.raises(InvalidTransition):
        outreach_service.save_note(
            conn, prospect_id=prospect_id, note="Hi", language="en"
        )


def test_save_note_rejects_overlength(conn):
    prospect_id = _make_prospect(conn)
    with pytest.raises(InviteNoteTooLong):
        outreach_service.save_note(
            conn, prospect_id=prospect_id, note="x" * 201, language="en"
        )


def test_save_note_respects_playbook_max_chars(conn):
    prospect_id = _make_prospect(conn)
    idea_id = conn.execute(
        "SELECT idea_id FROM prospects WHERE id = ?", (prospect_id,)
    ).fetchone()["idea_id"]
    _set_playbook(conn, idea_id, invitation_note_max_chars=100)

    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="x" * 100, language="en"
    )
    with pytest.raises(InviteNoteTooLong):
        outreach_service.save_note(
            conn, prospect_id=prospect_id, note="x" * 101, language="en"
        )


def test_save_note_rejects_unsupported_language(conn):
    prospect_id = _make_prospect(conn)
    with pytest.raises(ValueError):
        outreach_service.save_note(
            conn, prospect_id=prospect_id, note="Hi", language="fr"
        )


def test_save_note_keeps_text_when_language_changes(conn):
    prospect_id = _make_prospect(conn)
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hi Jane", language="en"
    )
    # Changing the language only updates language; it never regenerates text.
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hi Jane", language="tr"
    )

    row = outreach_service.get_outreach(conn, prospect_id)
    assert row["note"] == "Hi Jane"
    assert row["language"] == "tr"


# --- mark_qualified ---


def test_mark_qualified_moves_discovered_to_qualified(conn):
    prospect_id = _make_prospect(conn, state="DISCOVERED")

    row = outreach_service.mark_qualified(conn, prospect_id=prospect_id)

    assert row["state"] == "QUALIFIED"
    assert len(_audit_rows(conn, "prospect_qualified")) == 1


def test_mark_qualified_rejects_wrong_state(conn):
    prospect_id = _make_prospect(conn, state="INVITE_READY")

    with pytest.raises(InvalidTransition):
        outreach_service.mark_qualified(conn, prospect_id=prospect_id)


def test_mark_qualified_allows_review_required_to_qualified(conn):
    prospect_id = _make_prospect(conn, state="REVIEW_REQUIRED")

    row = outreach_service.mark_qualified(conn, prospect_id=prospect_id)

    assert row["state"] == "QUALIFIED"


def test_mark_qualified_rolls_back_on_audit_failure(conn, monkeypatch):
    prospect_id = _make_prospect(conn, state="DISCOVERED")

    def boom(*args, **kwargs):
        raise RuntimeError("audit failed")

    monkeypatch.setattr("storage.repositories.audit.write_audit", boom)

    with pytest.raises(RuntimeError):
        outreach_service.mark_qualified(conn, prospect_id=prospect_id)

    from storage.repositories import prospects as prospects_repo

    assert prospects_repo.get_prospect(conn, prospect_id)["state"] == "DISCOVERED"


# --- unresolved dedup review gate ---


def test_save_note_blocks_on_pending_dedup_review(conn):
    prospect_id = _make_prospect(conn, state="QUALIFIED")
    org_id = conn.execute(
        "SELECT organization_id FROM prospects WHERE id = ?", (prospect_id,)
    ).fetchone()["organization_id"]
    candidate = identity_service.add_organization(
        conn, name="Acme Duplicate", domain="acmedup.com"
    )
    dedup_reviews_repo.create_review(
        conn,
        organization_id=org_id,
        candidate_id=candidate.id,
        reason="possible duplicate",
    )

    with pytest.raises(UnresolvedReviewError):
        outreach_service.save_note(
            conn, prospect_id=prospect_id, note="Hello", language="en"
        )


def test_save_note_blocks_resave_when_review_created_after_draft(conn):
    prospect_id = _make_prospect(conn, state="QUALIFIED")
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hello", language="en"
    )

    org_id = conn.execute(
        "SELECT organization_id FROM prospects WHERE id = ?", (prospect_id,)
    ).fetchone()["organization_id"]
    candidate = identity_service.add_organization(
        conn, name="Acme Duplicate", domain="acmedup.com"
    )
    dedup_reviews_repo.create_review(
        conn,
        organization_id=org_id,
        candidate_id=candidate.id,
        reason="possible duplicate",
    )

    with pytest.raises(UnresolvedReviewError):
        outreach_service.save_note(
            conn, prospect_id=prospect_id, note="Edited", language="en"
        )


def test_record_invitation_sent_blocks_on_pending_dedup_review(conn):
    prospect_id = _make_prospect(conn, state="QUALIFIED")
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hello", language="en"
    )

    org_id = conn.execute(
        "SELECT organization_id FROM prospects WHERE id = ?", (prospect_id,)
    ).fetchone()["organization_id"]
    candidate = identity_service.add_organization(
        conn, name="Acme Duplicate", domain="acmedup.com"
    )
    dedup_reviews_repo.create_review(
        conn,
        organization_id=org_id,
        candidate_id=candidate.id,
        reason="possible duplicate",
    )

    with pytest.raises(UnresolvedReviewError):
        outreach_service.record_invitation_sent(
            conn, prospect_id=prospect_id, sent_by="user"
        )


def test_mark_qualified_blocks_on_pending_dedup_review_review_required(conn):
    prospect_id = _make_prospect(conn, state="REVIEW_REQUIRED")
    org_id = conn.execute(
        "SELECT organization_id FROM prospects WHERE id = ?", (prospect_id,)
    ).fetchone()["organization_id"]
    candidate = identity_service.add_organization(
        conn, name="Acme Duplicate", domain="acmedup.com"
    )
    dedup_reviews_repo.create_review(
        conn,
        organization_id=org_id,
        candidate_id=candidate.id,
        reason="possible duplicate",
    )

    with pytest.raises(UnresolvedReviewError):
        outreach_service.mark_qualified(conn, prospect_id=prospect_id)


def test_mark_qualified_blocks_on_pending_dedup_review_discovered(conn):
    prospect_id = _make_prospect(conn, state="DISCOVERED")
    org_id = conn.execute(
        "SELECT organization_id FROM prospects WHERE id = ?", (prospect_id,)
    ).fetchone()["organization_id"]
    candidate = identity_service.add_organization(
        conn, name="Acme Duplicate", domain="acmedup.com"
    )
    dedup_reviews_repo.create_review(
        conn,
        organization_id=org_id,
        candidate_id=candidate.id,
        reason="possible duplicate",
    )

    with pytest.raises(UnresolvedReviewError):
        outreach_service.mark_qualified(conn, prospect_id=prospect_id)


# --- send gate ---


def test_record_invitation_sent_requires_nonempty_note(conn):
    prospect_id = _make_prospect(conn)  # INVITE_READY, no note yet
    with pytest.raises(GateViolation):
        outreach_service.record_invitation_sent(
            conn, prospect_id=prospect_id, sent_by="user"
        )


def test_record_invitation_sent_records_and_audits(conn):
    prospect_id = _make_prospect(conn)
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hello Jane", language="en"
    )

    result = outreach_service.record_invitation_sent(
        conn, prospect_id=prospect_id, sent_by="alice"
    )

    assert result["state"] == "INVITE_SENT"
    assert result["created"] is True

    from storage.repositories import prospects as prospects_repo

    assert prospects_repo.get_prospect(conn, prospect_id)["state"] == "INVITE_SENT"

    row = outreach_repo.find_by_prospect(conn, prospect_id)
    assert row["sent_at"] is not None
    assert row["sent_by"] == "alice"

    audits = _audit_rows(conn, "invitation_sent")
    assert len(audits) == 1
    assert audits[0]["entity_id"] == prospect_id


def test_record_invitation_sent_is_idempotent(conn):
    prospect_id = _make_prospect(conn)
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hello Jane", language="en"
    )

    first = outreach_service.record_invitation_sent(
        conn, prospect_id=prospect_id, sent_by="alice"
    )
    second = outreach_service.record_invitation_sent(
        conn, prospect_id=prospect_id, sent_by="bob"
    )

    assert first["created"] is True
    assert second["created"] is False

    row = outreach_repo.find_by_prospect(conn, prospect_id)
    assert row["sent_by"] == "alice"  # original recording preserved
    assert len(_audit_rows(conn, "invitation_sent")) == 1


def test_record_invitation_sent_rejects_wrong_state(conn):
    prospect_id = _make_prospect(conn, state="DISCOVERED")
    # Give it a non-empty note without the service's state transition, so the
    # prospect is still in DISCOVERED when the send is attempted.
    outreach_repo.get_or_create(conn, prospect_id)
    outreach_repo.set_note(conn, prospect_id, "Hello", "en")

    with pytest.raises(InvalidTransition):
        outreach_service.record_invitation_sent(
            conn, prospect_id=prospect_id, sent_by="user"
        )


def test_save_note_frozen_after_sent(conn):
    prospect_id = _make_prospect(conn)
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hello Jane", language="en"
    )
    outreach_service.record_invitation_sent(
        conn, prospect_id=prospect_id, sent_by="user"
    )

    with pytest.raises(GateViolation):
        outreach_service.save_note(
            conn, prospect_id=prospect_id, note="Changed", language="en"
        )

    assert outreach_repo.find_by_prospect(conn, prospect_id)["note"] == "Hello Jane"


def test_record_invitation_sent_rolls_back_on_audit_failure(conn, monkeypatch):
    prospect_id = _make_prospect(conn)
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hello Jane", language="en"
    )

    def boom(*args, **kwargs):
        raise RuntimeError("audit failed")

    monkeypatch.setattr("storage.repositories.audit.write_audit", boom)

    with pytest.raises(RuntimeError):
        outreach_service.record_invitation_sent(
            conn, prospect_id=prospect_id, sent_by="user"
        )

    from storage.repositories import prospects as prospects_repo

    assert prospects_repo.get_prospect(conn, prospect_id)["state"] == "INVITE_READY"
    assert outreach_repo.find_by_prospect(conn, prospect_id)["sent_at"] is None


# --- generation ---


def test_generate_note_persists_fake_model_output(conn):
    prospect_id = _make_prospect(conn)
    model = FakeModel("Hello Jane, your ops team caught my eye.")

    note = outreach_service.generate_note(
        conn, prospect_id=prospect_id, model=model
    )

    assert note == "Hello Jane, your ops team caught my eye."
    row = outreach_service.get_outreach(conn, prospect_id)
    assert row["note"] == note
    assert row["language"] == "en"  # playbook default


def test_generate_note_uses_playbook_language(conn):
    prospect_id = _make_prospect(conn)
    idea_id = conn.execute(
        "SELECT idea_id FROM prospects WHERE id = ?", (prospect_id,)
    ).fetchone()["idea_id"]
    _set_playbook(conn, idea_id, language="tr")

    model = FakeModel("Merhaba Jane")
    note = outreach_service.generate_note(
        conn, prospect_id=prospect_id, model=model
    )

    assert note == "Merhaba Jane"
    assert outreach_service.get_outreach(conn, prospect_id)["language"] == "tr"
    assert "Turkish" in model.chain.prompts[0]


# --- cross-idea + no bulk send ---


def test_save_note_blocks_conflicting_active_outreach(conn):
    idea_a = idea_service.create_idea(conn, name="Idea A")
    idea_b = idea_service.create_idea(conn, name="Idea B")
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(
        conn, name="Jane Doe", organization_id=org.id
    )

    # Person has active outreach in idea A.
    identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_a,
        organization_id=org.id,
        person_id=person_id,
        state="INVITE_READY",
    )
    # Legacy multi-attached person: the service-level one-person-one-Idea rule
    # (spec #17) rejects this shape today, so the row is inserted directly to
    # exercise the outreach-layer backstop guard on pre-rule data.
    second_id = prospects_repo.insert_prospect(
        conn,
        idea_id=idea_b,
        organization_id=org.id,
        person_id=person_id,
        state="QUALIFIED",
    )

    with pytest.raises(ConcurrentOutreachViolation):
        outreach_service.save_note(
            conn, prospect_id=second_id, note="Hello", language="en"
        )


def test_no_bulk_send_path():
    public = [name for name in dir(outreach_service) if not name.startswith("_")]
    assert "record_invitation_sent" in public
    for forbidden in ("send_all", "bulk_send", "send_invitations"):
        assert forbidden not in public
