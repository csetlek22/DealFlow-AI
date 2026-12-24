"""Tests for the Conversations API endpoints (T5 / spec #26).

Seams under test:
- GET /api/conversations returns list of conversations with metadata
- GET /api/conversations/:id returns conversation detail with messages
- GET /api/conversations/:id/draft returns latest draft for a conversation
- Error handling for missing conversations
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


def _seed_full_conversation(conn, *, prospect_state="AWAITING_REPLY"):
    """Create idea + org + person + prospect + messages for testing."""
    from services import idea_service, identity_service
    from storage.repositories import conversation_events as events_repo

    idea_id = idea_service.create_idea(conn, name="Test Idea")
    org = identity_service.add_organization(conn, name="Test Org", domain="test.com")
    person_id, _ = identity_service.add_person(
        conn, name="John Doe", organization_id=org.id,
        linkedin_url="https://www.linkedin.com/in/johndoe/"
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )
    prospect_id = result["id"]

    # Advance state to post-acceptance
    from storage.repositories import prospects as prospects_repo
    prospects_repo.set_state(conn, prospect_id, prospect_state)

    # Add conversation events
    events_repo.append_event(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="Hello, thanks for reaching out!",
        authored_by="user",
        source="manual-entry",
    )
    events_repo.append_event(
        conn,
        prospect_id=prospect_id,
        direction="outbound",
        content="Great to connect with you!",
        authored_by="user",
        source="manual-entry",
    )

    conn.commit()
    return prospect_id, idea_id


def _seed_draft(conn, prospect_id):
    """Add a message draft for the prospect."""
    from storage.repositories import message_drafts as drafts_repo

    draft_id = drafts_repo.insert_draft(
        conn,
        prospect_id=prospect_id,
        content="Would love to schedule a call next week.",
    )
    conn.commit()
    return draft_id


# --- GET /api/conversations ---


def test_list_conversations_empty(client, conn):
    """No conversations returns empty list."""
    response = client.get("/api/conversations")
    assert response.status_code == 200
    body = response.json()
    assert body["conversations"] == []
    assert body["total"] == 0


def test_list_conversations_with_data(client, conn):
    """List conversations returns metadata for post-acceptance contacts."""
    prospect_id, idea_id = _seed_full_conversation(conn)

    response = client.get("/api/conversations")
    assert response.status_code == 200
    body = response.json()

    assert body["total"] == 1
    conv = body["conversations"][0]
    assert conv["prospect_id"] == prospect_id
    assert conv["person_name"] == "John Doe"
    assert conv["idea_name"] == "Test Idea"
    assert conv["organization_name"] == "Test Org"
    assert conv["state"] == "AWAITING_REPLY"


def test_list_conversations_includes_last_message(client, conn):
    """Last message preview is included in the list response."""
    prospect_id, _ = _seed_full_conversation(conn)

    response = client.get("/api/conversations")
    assert response.status_code == 200
    conv = response.json()["conversations"][0]

    assert conv["last_message_preview"] is not None
    assert "Great to connect" in conv["last_message_preview"]


def test_list_conversations_includes_message_count(client, conn):
    """Message count is included in the list response."""
    prospect_id, _ = _seed_full_conversation(conn)

    response = client.get("/api/conversations")
    assert response.status_code == 200
    conv = response.json()["conversations"][0]

    assert conv["message_count"] == 2


# --- GET /api/conversations/:id ---


def test_get_conversation_detail(client, conn):
    """Detail endpoint returns full conversation with messages."""
    prospect_id, _ = _seed_full_conversation(conn)

    response = client.get(f"/api/conversations/{prospect_id}")
    assert response.status_code == 200
    body = response.json()

    assert body["prospect_id"] == prospect_id
    assert body["person_name"] == "John Doe"
    assert body["idea_name"] == "Test Idea"
    assert len(body["messages"]) == 2

    msg = body["messages"][0]
    assert "content" in msg
    assert "direction" in msg
    assert "created_at" in msg


def test_get_conversation_not_found(client, conn):
    """Detail endpoint returns 404 for unknown prospect."""
    response = client.get("/api/conversations/nonexistent-id")
    assert response.status_code == 404


def test_get_conversation_messages_ordered(client, conn):
    """Messages are returned in chronological order."""
    prospect_id, _ = _seed_full_conversation(conn)

    response = client.get(f"/api/conversations/{prospect_id}")
    messages = response.json()["messages"]

    assert len(messages) == 2
    assert messages[0]["direction"] == "inbound"
    assert messages[1]["direction"] == "outbound"


# --- GET /api/conversations/:id/draft ---


def test_get_draft_exists(client, conn):
    """Draft endpoint returns the latest draft when one exists."""
    prospect_id, _ = _seed_full_conversation(conn)
    _seed_draft(conn, prospect_id)

    response = client.get(f"/api/conversations/{prospect_id}/draft")
    assert response.status_code == 200
    body = response.json()

    assert body["prospect_id"] == prospect_id
    assert "Would love to schedule" in body["content"]


def test_get_draft_not_found(client, conn):
    """Draft endpoint returns 404 when no draft exists."""
    prospect_id, _ = _seed_full_conversation(conn)

    response = client.get(f"/api/conversations/{prospect_id}/draft")
    assert response.status_code == 404


def test_get_draft_prospect_not_found(client, conn):
    """Draft endpoint returns 404 when prospect doesn't exist."""
    response = client.get("/api/conversations/nonexistent-id/draft")
    assert response.status_code == 404


# --- Sync status ---


def test_get_sync_status(client, conn):
    """Sync status endpoint returns last sync info."""
    # Seed a sync state
    from storage.ids import new_ulid, now_iso

    ts = now_iso()
    conn.execute(
        "INSERT INTO conversation_sync_state "
        "(id, conversation_url, last_synced_at, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (new_ulid(), "https://linkedin.com/msg/123", ts, "active", ts, ts),
    )
    conn.commit()

    response = client.get("/api/sync/status")
    assert response.status_code == 200
    body = response.json()

    assert "last_synced_at" in body
    assert "conversation_count" in body
    assert body["conversation_count"] == 1
