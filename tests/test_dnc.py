"""Tests for the global Do Not Contact (DNC) guard (T4, decision D3).

Covers: migration 0003 columns, ``block_person``, opt-out -> global DNC,
DECLINED/DISCONNECTED staying idea-scoped, guard enforcement across the
identity/outreach/connection services, cross-idea and reimport non-bypass, and
transactional audit + rollback.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain.connection_state import (
    DNC_REASONS,
    DoNotContactError,
    is_person_dnc,
)
from services import (
    connection_service,
    idea_service,
    identity_service,
    outreach_service,
)
from storage.db import connect
from storage.repositories import people as people_repo
from storage.repositories import prospects as prospects_repo


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _make_person_and_prospect(conn, state="INVITE_READY"):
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
    return person_id, result["id"]


def _to_invite_sent(conn, prospect_id):
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hello Jane", language="en"
    )
    outreach_service.record_invitation_sent(
        conn, prospect_id=prospect_id, sent_by="alice"
    )


def _person_dnc(conn, person_id):
    return people_repo.get_person(conn, person_id)["do_not_contact"]


# --- domain predicate ---


def test_is_person_dnc():
    assert is_person_dnc(None) is False
    assert is_person_dnc({"do_not_contact": 0}) is False
    assert is_person_dnc({"do_not_contact": 1}) is True
    assert is_person_dnc({"other": 1}) is False


def test_dnc_reasons():
    assert set(DNC_REASONS) == {"opted_out", "blocked"}


# --- migration 0003 ---


def test_migration_0003_adds_dnc_columns(conn):
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(people)")}
    for col in ("do_not_contact", "dnc_reason", "dnc_at", "dnc_actor"):
        assert col in cols


def test_people_default_dnc_off(conn):
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(conn, name="Jane", organization_id=org.id)
    person = people_repo.get_person(conn, person_id)
    assert person["do_not_contact"] == 0
    assert person["dnc_reason"] is None


# --- block_person ---


def test_block_person_sets_dnc_and_audit(conn):
    person_id, _ = _make_person_and_prospect(conn)
    identity_service.block_person(conn, person_id=person_id, actor="alice")

    person = people_repo.get_person(conn, person_id)
    assert person["do_not_contact"] == 1
    assert person["dnc_reason"] == "blocked"
    assert person["dnc_at"] is not None
    assert person["dnc_actor"] == "alice"

    audits = conn.execute(
        "SELECT * FROM audit_events WHERE entity_type = 'person' AND action = 'dnc_set'"
    ).fetchall()
    assert len(audits) == 1
    assert audits[0]["entity_id"] == person_id


def test_block_person_unknown_raises(conn):
    with pytest.raises(ValueError):
        identity_service.block_person(conn, person_id="missing")


# --- opt-out / decline / disconnect semantics ---


def test_opt_out_sets_global_dnc(conn):
    person_id, prospect_id = _make_person_and_prospect(conn)
    _to_invite_sent(conn, prospect_id)

    connection_service.record_opt_out(conn, prospect_id=prospect_id)

    person = people_repo.get_person(conn, person_id)
    assert person["do_not_contact"] == 1
    assert person["dnc_reason"] == "opted_out"

    audits = conn.execute(
        "SELECT action FROM audit_events WHERE entity_type = 'person' AND entity_id = ?",
        (person_id,),
    ).fetchall()
    assert "dnc_set" in [a["action"] for a in audits]


def test_decline_does_not_set_dnc(conn):
    person_id, prospect_id = _make_person_and_prospect(conn)
    _to_invite_sent(conn, prospect_id)

    connection_service.record_decline(conn, prospect_id=prospect_id)

    assert _person_dnc(conn, person_id) == 0


def test_disconnect_does_not_set_dnc(conn):
    person_id, prospect_id = _make_person_and_prospect(conn)
    _to_invite_sent(conn, prospect_id)

    connection_service.record_disconnect(conn, prospect_id=prospect_id)

    assert _person_dnc(conn, person_id) == 0


# --- guard enforcement ---


def test_dnc_blocks_attach_in_active_state(conn):
    person_id, _ = _make_person_and_prospect(conn, state="QUALIFIED")
    identity_service.block_person(conn, person_id=person_id)
    org_id = people_repo.get_person(conn, person_id)["organization_id"]
    idea_b = idea_service.create_idea(conn, name="Idea B")

    with pytest.raises(DoNotContactError):
        identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_b,
            organization_id=org_id,
            person_id=person_id,
            state="INVITE_READY",
        )


def test_dnc_allows_attach_in_pre_outreach_state(conn):
    """DNC gates active-state attaches only; a first pre-outreach attach passes.

    Uses a person with no existing prospect: the one-person-one-Idea rule
    (spec #17) rejects any *second* attach regardless of DNC, so the DNC-only
    behavior is observed on the person's first Idea.
    """
    idea_id = idea_service.create_idea(conn, name="Idea")
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(
        conn, name="Jane Doe", organization_id=org.id
    )
    identity_service.block_person(conn, person_id=person_id)

    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )
    assert result["state"] == "DISCOVERED"


def test_dnc_blocks_save_note(conn):
    person_id, prospect_id = _make_person_and_prospect(conn, state="QUALIFIED")
    identity_service.block_person(conn, person_id=person_id)

    with pytest.raises(DoNotContactError):
        outreach_service.save_note(
            conn, prospect_id=prospect_id, note="Hi", language="en"
        )

    assert prospects_repo.get_prospect(conn, prospect_id)["state"] == "QUALIFIED"


def test_dnc_blocks_record_invitation_sent(conn):
    person_id, prospect_id = _make_person_and_prospect(conn, state="INVITE_READY")
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hi", language="en"
    )
    identity_service.block_person(conn, person_id=person_id)

    with pytest.raises(DoNotContactError):
        outreach_service.record_invitation_sent(
            conn, prospect_id=prospect_id, sent_by="alice"
        )


def test_dnc_blocks_record_acceptance(conn):
    person_id, prospect_id = _make_person_and_prospect(conn)
    _to_invite_sent(conn, prospect_id)
    identity_service.block_person(conn, person_id=person_id)

    with pytest.raises(DoNotContactError):
        connection_service.record_acceptance(
            conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
        )


def test_dnc_blocks_mark_message_ready(conn):
    person_id, prospect_id = _make_person_and_prospect(conn)
    _to_invite_sent(conn, prospect_id)
    connection_service.record_acceptance(
        conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
    )
    identity_service.block_person(conn, person_id=person_id)

    with pytest.raises(DoNotContactError):
        connection_service.mark_message_ready(conn, prospect_id=prospect_id)


def test_dnc_does_not_block_qualification(conn):
    # Qualification is pre-outreach research, not outreach: DNC does not block it.
    person_id, prospect_id = _make_person_and_prospect(conn, state="DISCOVERED")
    identity_service.block_person(conn, person_id=person_id)

    outreach_service.mark_qualified(conn, prospect_id=prospect_id)

    assert prospects_repo.get_prospect(conn, prospect_id)["state"] == "QUALIFIED"


# --- cross-idea / reimport non-bypass ---


def test_opt_out_blocks_new_campaign_in_other_idea(conn):
    person_id, prospect_id = _make_person_and_prospect(conn)
    _to_invite_sent(conn, prospect_id)
    connection_service.record_opt_out(conn, prospect_id=prospect_id)

    org_id = people_repo.get_person(conn, person_id)["organization_id"]
    idea_b = idea_service.create_idea(conn, name="Idea B")

    with pytest.raises(DoNotContactError):
        identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_b,
            organization_id=org_id,
            person_id=person_id,
            state="INVITE_READY",
        )


def test_reimport_same_key_reuses_dnc_person(conn):
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(
        conn,
        name="Jane Doe",
        organization_id=org.id,
        linkedin_url="https://www.linkedin.com/in/janedoe",
    )
    identity_service.block_person(conn, person_id=person_id)

    same_id, created = identity_service.add_person(
        conn,
        name="Jane Doe",
        organization_id=org.id,
        linkedin_url="https://www.linkedin.com/in/janedoe",
    )

    assert created is False
    assert same_id == person_id
    assert _person_dnc(conn, person_id) == 1


# --- transactional rollback ---


def test_opt_out_dnc_is_transactional(conn, monkeypatch):
    person_id, prospect_id = _make_person_and_prospect(conn)
    _to_invite_sent(conn, prospect_id)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(people_repo, "set_dnc", boom)

    with pytest.raises(RuntimeError):
        connection_service.record_opt_out(conn, prospect_id=prospect_id)

    # The prospect state change must have rolled back with the failed DNC write.
    assert prospects_repo.get_prospect(conn, prospect_id)["state"] == "INVITE_SENT"
    assert _person_dnc(conn, person_id) == 0
