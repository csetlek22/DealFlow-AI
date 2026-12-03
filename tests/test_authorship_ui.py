"""AI-vs-human authorship must be visible in the Conversations UI (T9).

The recorded ``authored_by`` flag is surfaced for outbound messages ("You" vs
"AI"), inbound messages are attributed to the contact (never "You"), and copilot
output (evidence + draft) is clearly labelled as AI-generated.
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))


def _seed(db_path):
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
        org = identity_service.add_organization(
            conn, name="Acme", domain="acme.com"
        )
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
        outreach_service.record_invitation_sent(
            conn, prospect_id=pid, sent_by="alice"
        )
        connection_service.record_acceptance(
            conn, prospect_id=pid, accepted_by="user", acceptance_method="manual"
        )
        connection_service.mark_message_ready(conn, prospect_id=pid)

        conversation_service.record_message(
            conn,
            prospect_id=pid,
            direction="outbound",
            content="Hi Jane, quick question.",
            authored_by="user",
            source_event_key="out-1",
        )
        conversation_service.record_message(
            conn,
            prospect_id=pid,
            direction="inbound",
            content="Yes, we are evaluating vendors.",
            authored_by="user",
            source="paste",
            source_event_key="in-1",
        )
        conversation_service.record_message(
            conn,
            prospect_id=pid,
            direction="outbound",
            content="Would a short call help?",
            authored_by="ai",
            source="manual-entry",
            source_event_key="out-2",
        )
        return pid
    finally:
        conn.close()


def _run_page(db_path, monkeypatch):
    import storage.db as db_module

    import ui.conversations as page

    monkeypatch.setattr(page, "connect", lambda: db_module.connect(db_path))

    from streamlit.testing.v1 import AppTest

    return AppTest.from_file(str(SRC / "pages" / "4_Conversations.py"))


def test_history_attributes_messages_to_you_ai_and_contact(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    _seed(db_path)

    at = _run_page(db_path, monkeypatch)
    at.run()

    assert not at.exception, [e.value for e in at.exception]
    rendered = "\n".join(m.value for m in at.markdown)

    assert "→ You" in rendered
    assert "→ AI" in rendered
    assert "← Contact" in rendered
    # An inbound message must never be attributed to the founder.
    assert "← You" not in rendered


def test_copilot_output_is_labelled_ai_generated(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    pid = _seed(db_path)

    at = _run_page(db_path, monkeypatch)
    at.run()

    at.session_state[f"copilot_result_{pid}"] = {
        "error": None,
        "stop": False,
        "stop_reason": None,
        "should_escalate": False,
        "escalation": None,
        "evidence": [
            {
                "class": "customer_statement",
                "confidence": "high",
                "claim": "They are evaluating vendors.",
            }
        ],
        "missing_information": [],
        "draft": "When do you plan to decide?",
        "draft_fallback": False,
    }
    at.run()

    assert not at.exception, [e.value for e in at.exception]
    rendered = "\n".join(m.value for m in at.markdown)

    # The draft is explicitly marked as AI-generated.
    assert "AI-generated" in rendered
    # AI-extracted evidence is visibly distinguished from customer statements.
    assert "AI-extracted" in rendered
    assert "customer_statement" in rendered
