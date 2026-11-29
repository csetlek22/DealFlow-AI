"""Streamlit UI smoke test for the Conversations page (T5).

Runs the real page via ``AppTest`` against a temporary SQLite database. The page
calls ``connect()`` through ``ui.conversations``, so that module attribute is
monkeypatched to open the temp DB. Asserts the page renders without exception
for an empty DB, a ``MESSAGE_READY`` contact (record form + no history), and a
contact with an existing outbound message (history renders).
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))


def _seed(db_path, *, with_message=False):
    import storage.db as db_module

    from services import (
        connection_service,
        conversation_service,
        identity_service,
        idea_service,
        outreach_service,
    )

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
        pid = result["id"]
        outreach_service.save_note(
            conn, prospect_id=pid, note="Hello Jane", language="en"
        )
        outreach_service.record_invitation_sent(conn, prospect_id=pid, sent_by="alice")
        connection_service.record_acceptance(
            conn, prospect_id=pid, accepted_by="user", acceptance_method="manual"
        )
        connection_service.mark_message_ready(conn, prospect_id=pid)
        if with_message:
            conversation_service.record_message(
                conn,
                prospect_id=pid,
                direction="outbound",
                content="Hi Jane!",
                source_event_key="ui-1",
            )
    finally:
        conn.close()


def _run_page(db_path, monkeypatch):
    import storage.db as db_module

    import ui.conversations as page

    monkeypatch.setattr(page, "connect", lambda: db_module.connect(db_path))

    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(SRC / "pages" / "4_Conversations.py"))
    at.run()
    return at


def test_conversations_page_empty(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    assert any("No accepted contacts" in i.value for i in at.info)


def test_conversations_page_renders_message_ready_contact(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    _seed(db_path)

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    assert any(s.value == "Jane Doe" for s in at.subheader)
    assert any(b.label == "Record message" for b in at.button)
    assert any("No messages yet" in c.value for c in at.caption)


def test_conversations_page_renders_history(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    _seed(db_path, with_message=True)

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    # The recorded outbound message is rendered with its direction arrow.
    assert any("→" in m.value for m in at.markdown)


def test_conversations_page_renders_copilot(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    _seed(db_path)

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    assert any(b.label == "Run copilot analysis" for b in at.button)
