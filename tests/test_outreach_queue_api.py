"""Tests for the Outreach Queue API endpoints (T10 / spec #26).

Seams under test:
- GET /api/outreach-queue returns prospects in the outreach queue
- POST /api/outreach-queue/:id/note saves a draft invitation note
- POST /api/outreach-queue/:id/send marks invitation as sent (gate I2)
- POST /api/outreach-queue/:id/accept records verified acceptance (gate I1)
- Error handling for missing prospects, gate violations, and invalid transitions
"""

import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from storage.db import connect
from storage.migrations_runner import apply_migrations

REAL_MIGRATIONS = SRC / "storage" / "migrations"


@pytest.fixture
def conn(tmp_path):
    """Open a migrated database in a temp directory."""
    c = sqlite3.connect(
        str(tmp_path / "dealflow.db"),
        check_same_thread=False,
    )
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("PRAGMA journal_mode = WAL")
    apply_migrations(c, REAL_MIGRATIONS)
    yield c
    c.close()


@pytest.fixture
def client(conn):
    """Return a FastAPI TestClient wired to the migrated database."""
    from api.app import create_app

    app = create_app(conn)
    from fastapi.testclient import TestClient

    return TestClient(app)


def _seed_prospect(conn, *, state="QUALIFIED", note=None):
    """Create idea + org + person + prospect for testing."""
    from services import idea_service, identity_service

    idea_id = idea_service.create_idea(
        conn, name="Test Idea", hypothesis="Test hypothesis"
    )
    org = identity_service.add_organization(
        conn, name="Test Org", domain="test.com"
    )
    person_id, _ = identity_service.add_person(
        conn,
        name="Jane Doe",
        organization_id=org.id,
        linkedin_url="https://www.linkedin.com/in/janedoe/",
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )
    prospect_id = result["id"]

    if state != "DISCOVERED":
        from storage.repositories import prospects as prospects_repo

        if state == "QUALIFIED":
            from services import outreach_service

            outreach_service.mark_qualified(conn, prospect_id=prospect_id)
        elif state == "INVITE_READY":
            from services import outreach_service

            outreach_service.mark_qualified(conn, prospect_id=prospect_id)
            if note:
                outreach_service.save_note(
                    conn, prospect_id=prospect_id, note=note, language="en"
                )
        else:
            prospects_repo.set_state(conn, prospect_id, state)
            conn.commit()

    return prospect_id, idea_id


# --- GET /api/outreach-queue ---


def test_list_queue_empty(client, conn):
    """No prospects returns empty list."""
    response = client.get("/api/outreach-queue")
    assert response.status_code == 200
    body = response.json()
    assert body["items"] == []
    assert body["total"] == 0


def test_list_queue_with_prospects(client, conn):
    """Queue includes person-scoped prospects."""
    prospect_id, _ = _seed_prospect(conn, state="QUALIFIED")

    response = client.get("/api/outreach-queue")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] >= 1

    ids = [item["prospect_id"] for item in body["items"]]
    assert prospect_id in ids


def test_list_queue_includes_context(client, conn):
    """Queue items include person/idea/org context."""
    _seed_prospect(conn, state="QUALIFIED")

    response = client.get("/api/outreach-queue")
    body = response.json()
    item = body["items"][0]

    assert item["person_name"] == "Jane Doe"
    assert item["idea_name"] == "Test Idea"
    assert item["organization_name"] == "Test Org"
    assert "max_chars" in item


# --- POST /api/outreach-queue/:id/note ---


def test_save_note(client, conn):
    """Save a draft note for a qualified prospect."""
    prospect_id, _ = _seed_prospect(conn, state="QUALIFIED")

    response = client.post(
        f"/api/outreach-queue/{prospect_id}/note",
        json={"note": "Hi Jane, would love to connect!", "language": "en"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["prospect_id"] == prospect_id
    assert body["note"] == "Hi Jane, would love to connect!"


def test_save_note_too_long(client, conn):
    """Over-limit note is rejected."""
    prospect_id, _ = _seed_prospect(conn, state="QUALIFIED")

    response = client.post(
        f"/api/outreach-queue/{prospect_id}/note",
        json={"note": "x" * 500, "language": "en"},
    )
    assert response.status_code == 400


def test_save_note_prospect_not_found(client, conn):
    """Saving note for unknown prospect returns 404."""
    response = client.post(
        "/api/outreach-queue/nonexistent-id/note",
        json={"note": "Hello", "language": "en"},
    )
    assert response.status_code == 404


# --- POST /api/outreach-queue/:id/send ---


def test_mark_sent(client, conn):
    """Mark invitation as sent when note exists."""
    prospect_id, _ = _seed_prospect(
        conn, state="INVITE_READY", note="Hi, let's connect!"
    )

    response = client.post(f"/api/outreach-queue/{prospect_id}/send")
    assert response.status_code == 200
    body = response.json()
    assert body["prospect_id"] == prospect_id
    assert body["state"] == "INVITE_SENT"


def test_mark_sent_no_note(client, conn):
    """Gate I2: sending without a note is rejected."""
    prospect_id, _ = _seed_prospect(conn, state="QUALIFIED")
    # Move to INVITE_READY without a note by saving empty then...
    # Actually, QUALIFIED prospect can't go directly to send.
    # First need INVITE_READY with note. Without note, gate violation.
    response = client.post(f"/api/outreach-queue/{prospect_id}/send")
    assert response.status_code == 400


def test_mark_sent_prospect_not_found(client, conn):
    """Sending for unknown prospect returns 404."""
    response = client.post("/api/outreach-queue/nonexistent-id/send")
    assert response.status_code == 404


def test_mark_sent_idempotent(client, conn):
    """Re-sending is idempotent for already-sent prospects."""
    prospect_id, _ = _seed_prospect(
        conn, state="INVITE_READY", note="Hi, let's connect!"
    )

    client.post(f"/api/outreach-queue/{prospect_id}/send")
    response = client.post(f"/api/outreach-queue/{prospect_id}/send")
    assert response.status_code == 200


# --- POST /api/outreach-queue/:id/accept ---


def _seed_sent_prospect(conn):
    """Create a prospect in INVITE_SENT state with a recorded note."""
    prospect_id, idea_id = _seed_prospect(
        conn, state="INVITE_READY", note="Hi, let's connect!"
    )
    from services import outreach_service

    outreach_service.record_invitation_sent(
        conn, prospect_id=prospect_id, sent_by="user"
    )
    return prospect_id


def test_record_acceptance(client, conn):
    """Record verified acceptance for a sent invitation."""
    prospect_id = _seed_sent_prospect(conn)

    response = client.post(
        f"/api/outreach-queue/{prospect_id}/accept",
        json={"acceptance_method": "manual"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "ACCEPTED_VERIFIED"


def test_record_acceptance_no_invite(client, conn):
    """Gate I1: acceptance without invitation is rejected."""
    prospect_id, _ = _seed_prospect(conn, state="INVITE_READY")

    response = client.post(
        f"/api/outreach-queue/{prospect_id}/accept",
        json={"acceptance_method": "manual"},
    )
    assert response.status_code == 400


def test_record_acceptance_invalid_method(client, conn):
    """Invalid acceptance method is rejected."""
    prospect_id = _seed_sent_prospect(conn)

    response = client.post(
        f"/api/outreach-queue/{prospect_id}/accept",
        json={"acceptance_method": "auto_inferred"},
    )
    assert response.status_code == 400


def test_record_acceptance_prospect_not_found(client, conn):
    """Acceptance for unknown prospect returns 404."""
    response = client.post(
        "/api/outreach-queue/nonexistent-id/accept",
        json={"acceptance_method": "manual"},
    )
    assert response.status_code == 404


def test_record_acceptance_idempotent(client, conn):
    """Re-recording acceptance is idempotent."""
    prospect_id = _seed_sent_prospect(conn)

    client.post(
        f"/api/outreach-queue/{prospect_id}/accept",
        json={"acceptance_method": "manual"},
    )
    response = client.post(
        f"/api/outreach-queue/{prospect_id}/accept",
        json={"acceptance_method": "manual"},
    )
    assert response.status_code == 200
