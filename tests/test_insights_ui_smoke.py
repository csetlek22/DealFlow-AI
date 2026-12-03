"""Streamlit UI smoke test for the Validation Insights page (T7).

Runs the real page via ``AppTest`` against a temporary SQLite database. The page
calls ``connect()`` through ``ui.insights``, so that module attribute is
monkeypatched to open the temp DB. Asserts the page renders without exception
for an empty DB and for a seeded idea with a funnel + evidence.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))


def _seed_idea_with_evidence(db_path):
    import storage.db as db_module

    from domain import evidence as rules
    from services import (
        connection_service,
        conversation_service,
        identity_service,
        idea_service,
        outreach_service,
    )
    from storage.repositories import evidence as evidence_repo

    conn = db_module.connect(db_path)
    try:
        idea_id = idea_service.create_idea(conn, name="RFQ Copilot")
        idea_service.create_playbook(
            conn,
            idea_id=idea_id,
            config={
                "problem_hypothesis": "Manual RFQ processing is slow",
                "discovery_questions": ["Current process"],
            },
        )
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
        outreach_service.save_note(conn, prospect_id=pid, note="Hi Jane", language="en")
        outreach_service.record_invitation_sent(conn, prospect_id=pid, sent_by="alice")
        connection_service.record_acceptance(
            conn, prospect_id=pid, accepted_by="user", acceptance_method="manual"
        )
        connection_service.mark_message_ready(conn, prospect_id=pid)
        conversation_service.record_message(
            conn,
            prospect_id=pid,
            direction="inbound",
            content="RFQs take us hours manually.",
            source_event_key="seed-1",
        )
        evidence_repo.insert_evidence(
            conn,
            prospect_id=pid,
            cls=rules.CUSTOMER_STATEMENT,
            claim="manual RFQ is slow",
            source="seed-evt",
            confidence=rules.HIGH,
            extraction_method=rules.LLM_STRUCTURED,
            supports_hypothesis=1,
            category=rules.PROBLEM,
        )
        conn.commit()
    finally:
        conn.close()


def _run_page(db_path, monkeypatch):
    import storage.db as db_module

    import ui.insights as page

    monkeypatch.setattr(page, "connect", lambda: db_module.connect(db_path))

    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(SRC / "pages" / "5_Validation_Insights.py"))
    at.run(timeout=30)
    return at


def test_insights_page_empty(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    assert any("No active ideas yet" in i.value for i in at.info)


def test_insights_page_renders_idea_and_evidence(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    _seed_idea_with_evidence(db_path)

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    assert any("RFQ Copilot" in s.value for s in at.subheader)
    assert any("Recurring problems" in m.value for m in at.markdown)
    assert any("manual RFQ is slow" in e.label for e in at.expander)
