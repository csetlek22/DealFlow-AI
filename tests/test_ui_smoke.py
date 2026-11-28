"""Streamlit UI smoke test for the Outreach Queue page (T3).

Runs the real page via ``AppTest`` against a temporary SQLite database. The page
calls ``connect()`` through ``ui.outreach_queue``, so that module attribute is
monkeypatched to open the temp DB. Asserts the page renders without exception
for an ``INVITE_READY`` prospect (draft editor) and a ``DISCOVERED`` prospect
(manual qualification action).
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))


def _seed_prospect(db_path, state):
    import storage.db as db_module

    from services import identity_service, idea_service

    conn = db_module.connect(db_path)
    try:
        idea_id = idea_service.create_idea(conn, name="Idea")
        org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
        person_id, _ = identity_service.add_person(
            conn, name="Jane Doe", organization_id=org.id
        )
        identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_id,
            organization_id=org.id,
            person_id=person_id,
            state=state,
        )
    finally:
        conn.close()


def _run_page(db_path, monkeypatch):
    import storage.db as db_module

    import ui.outreach_queue as page

    monkeypatch.setattr(page, "connect", lambda: db_module.connect(db_path))

    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(SRC / "pages" / "3_Outreach_Queue.py"))
    at.run()
    return at


def test_outreach_queue_page_smoke(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    _seed_prospect(db_path, state="INVITE_READY")

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    # The seeded prospect's editor is present.
    assert len(at.subheader) >= 1


def test_outreach_queue_page_discovered_prospect_smoke(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    _seed_prospect(db_path, state="DISCOVERED")

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    # A DISCOVERED prospect renders the manual qualification action only.
    assert any(b.label == "Mark as qualified" for b in at.button)


def _seed_invite_sent(db_path):
    import storage.db as db_module

    from services import identity_service, idea_service, outreach_service

    conn = db_module.connect(db_path)
    try:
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
            state="INVITE_READY",
        )
        outreach_service.save_note(
            conn, prospect_id=result["id"], note="Hello Jane", language="en"
        )
        outreach_service.record_invitation_sent(
            conn, prospect_id=result["id"], sent_by="alice"
        )
    finally:
        conn.close()


def test_outreach_queue_page_invite_sent_acceptance_smoke(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    _seed_invite_sent(db_path)

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    # An INVITE_SENT prospect renders the manual acceptance recording action.
    assert any(b.label == "Record acceptance" for b in at.button)


def _seed_dnc_person(db_path):
    import storage.db as db_module

    from services import identity_service, idea_service

    conn = db_module.connect(db_path)
    try:
        idea_id = idea_service.create_idea(conn, name="Idea")
        org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
        person_id, _ = identity_service.add_person(
            conn, name="Jane Doe", organization_id=org.id
        )
        identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_id,
            organization_id=org.id,
            person_id=person_id,
            state="INVITE_READY",
        )
        identity_service.block_person(conn, person_id=person_id)
    finally:
        conn.close()


def test_outreach_queue_page_dnc_person_smoke(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    _seed_dnc_person(db_path)

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    # A DNC person renders a warning and no outreach action buttons.
    assert any("Do Not Contact" in w.value for w in at.warning)
    assert not any(b.label == "Record acceptance" for b in at.button)
    assert not any(b.label == "Invitation sent" for b in at.button)
