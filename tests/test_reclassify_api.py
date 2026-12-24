"""Tests for the reclassify conversation endpoint (spec #26).

Seams under test:
- PUT /api/conversations/:id/reclassify updates prospect and sync state
- Error handling for missing prospect or idea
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


def _seed_ideas_and_prospect(conn):
    """Create two ideas and a prospect attached to the first."""
    from services import idea_service, identity_service
    from storage.ids import now_iso

    idea1_id = idea_service.create_idea(conn, name="Idea One")
    idea2_id = idea_service.create_idea(conn, name="Idea Two")

    org = identity_service.add_organization(conn, name="Test Org", domain="test.com")
    person_id, _ = identity_service.add_person(
        conn, name="Jane Doe", organization_id=org.id,
        linkedin_url="https://www.linkedin.com/in/janedoe/"
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea1_id,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )
    prospect_id = result["id"]

    # Seed a sync state row
    ts = now_iso()
    conn.execute(
        "INSERT INTO conversation_sync_state "
        "(id, conversation_url, last_synced_at, idea_id, status, prospect_id, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("sync-1", "https://linkedin.com/msg/123", ts, idea1_id, "active", prospect_id, ts, ts),
    )
    conn.commit()

    return prospect_id, idea1_id, idea2_id


# --- PUT /api/conversations/:id/reclassify ---


def test_reclassify_updates_prospect_and_sync_state(client, conn):
    """Reclassify endpoint updates prospect idea_id and sync state."""
    prospect_id, idea1_id, idea2_id = _seed_ideas_and_prospect(conn)

    response = client.put(
        f"/api/conversations/{prospect_id}/reclassify",
        json={"idea_id": idea2_id},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["prospect_id"] == prospect_id
    assert body["old_idea_id"] == idea1_id
    assert body["new_idea_id"] == idea2_id

    # Verify prospect updated
    row = conn.execute(
        "SELECT idea_id FROM prospects WHERE id = ?", (prospect_id,)
    ).fetchone()
    assert row["idea_id"] == idea2_id

    # Verify sync state updated
    sync_row = conn.execute(
        "SELECT idea_id FROM conversation_sync_state WHERE id = 'sync-1'"
    ).fetchone()
    assert sync_row["idea_id"] == idea2_id


def test_reclassify_prospect_not_found(client, conn):
    """Reclassify returns 404 for unknown prospect."""
    response = client.put(
        "/api/conversations/nonexistent-id/reclassify",
        json={"idea_id": "some-idea-id"},
    )
    assert response.status_code == 404
    assert "not found" in response.json()["error"].lower()


def test_reclassify_idea_not_found(client, conn):
    """Reclassify returns 404 for unknown idea."""
    prospect_id, _, _ = _seed_ideas_and_prospect(conn)

    response = client.put(
        f"/api/conversations/{prospect_id}/reclassify",
        json={"idea_id": "nonexistent-idea-id"},
    )
    assert response.status_code == 404
    assert "not found" in response.json()["error"].lower()


def test_reclassify_missing_idea_id(client, conn):
    """Reclassify returns 400 when idea_id is missing."""
    prospect_id, _, _ = _seed_ideas_and_prospect(conn)

    response = client.put(
        f"/api/conversations/{prospect_id}/reclassify",
        json={},
    )
    assert response.status_code == 400
    assert "idea_id" in response.json()["error"]
