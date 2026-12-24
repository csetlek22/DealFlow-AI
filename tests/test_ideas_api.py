"""Tests for the Ideas API endpoints (T8 / spec #26).

Seams under test:
- GET /api/ideas returns list of ideas with status and hypothesis
- POST /api/ideas creates a new idea
- PUT /api/ideas/:id updates an idea
- POST /api/ideas/:id/archive archives an idea
- GET /api/ideas/:id/playbook returns playbook config
- Error handling for invalid inputs and missing ideas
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


# --- GET /api/ideas ---


def test_list_ideas_empty(client, conn):
    """No ideas returns empty list."""
    response = client.get("/api/ideas")
    assert response.status_code == 200
    body = response.json()
    assert body["ideas"] == []
    assert body["total"] == 0


def test_list_ideas_with_data(client, conn):
    """List ideas returns ideas with status and hypothesis."""
    from services import idea_service

    idea_id = idea_service.create_idea(
        conn, name="Test Idea", hypothesis="Test hypothesis"
    )

    response = client.get("/api/ideas")
    assert response.status_code == 200
    body = response.json()

    assert body["total"] == 1
    idea = body["ideas"][0]
    assert idea["id"] == idea_id
    assert idea["name"] == "Test Idea"
    assert idea["status"] == "active"
    assert idea["hypothesis"] == "Test hypothesis"


def test_list_ideas_includes_archived(client, conn):
    """List ideas includes archived ideas."""
    from services import idea_service

    idea_id = idea_service.create_idea(conn, name="Active Idea")
    archived_id = idea_service.create_idea(conn, name="Archived Idea")
    idea_service.archive_idea(conn, idea_id=archived_id)

    response = client.get("/api/ideas")
    assert response.status_code == 200
    body = response.json()

    assert body["total"] == 2
    ids = [i["id"] for i in body["ideas"]]
    assert idea_id in ids
    assert archived_id in ids


# --- POST /api/ideas ---


def test_create_idea(client, conn):
    """Create idea returns the new idea."""
    response = client.post(
        "/api/ideas",
        json={"name": "New Idea", "hypothesis": "New hypothesis"},
    )
    assert response.status_code == 200
    body = response.json()

    assert "id" in body
    assert body["idea"]["name"] == "New Idea"
    assert body["idea"]["hypothesis"] == "New hypothesis"
    assert body["idea"]["status"] == "active"


def test_create_idea_empty_name(client, conn):
    """Create idea with empty name returns 400."""
    response = client.post("/api/ideas", json={"name": "", "hypothesis": "test"})
    assert response.status_code == 400
    assert "error" in response.json()


def test_create_idea_missing_name(client, conn):
    """Create idea with missing name returns 400."""
    response = client.post("/api/ideas", json={"hypothesis": "test"})
    assert response.status_code == 422  # Pydantic validation error


# --- PUT /api/ideas/:id ---


def test_update_idea(client, conn):
    """Update idea returns the updated idea."""
    from services import idea_service

    idea_id = idea_service.create_idea(conn, name="Original", hypothesis="Original")

    response = client.put(
        f"/api/ideas/{idea_id}",
        json={"name": "Updated", "hypothesis": "Updated hypothesis"},
    )
    assert response.status_code == 200
    body = response.json()

    assert body["id"] == idea_id
    assert body["idea"]["name"] == "Updated"
    assert body["idea"]["hypothesis"] == "Updated hypothesis"


def test_update_idea_partial(client, conn):
    """Update idea with only name leaves hypothesis unchanged."""
    from services import idea_service

    idea_id = idea_service.create_idea(conn, name="Original", hypothesis="Keep me")

    response = client.put(
        f"/api/ideas/{idea_id}",
        json={"name": "New Name"},
    )
    assert response.status_code == 200
    body = response.json()

    assert body["idea"]["name"] == "New Name"
    assert body["idea"]["hypothesis"] == "Keep me"


def test_update_idea_not_found(client, conn):
    """Update idea returns 400 when idea doesn't exist."""
    response = client.put(
        "/api/ideas/nonexistent-id",
        json={"name": "Updated"},
    )
    assert response.status_code == 400


def test_update_idea_empty_name(client, conn):
    """Update idea with empty name returns 400."""
    from services import idea_service

    idea_id = idea_service.create_idea(conn, name="Original")

    response = client.put(
        f"/api/ideas/{idea_id}",
        json={"name": ""},
    )
    assert response.status_code == 400


# --- POST /api/ideas/:id/archive ---


def test_archive_idea(client, conn):
    """Archive idea sets status to archived."""
    from services import idea_service

    idea_id = idea_service.create_idea(conn, name="To Archive")

    response = client.post(f"/api/ideas/{idea_id}/archive")
    assert response.status_code == 200
    body = response.json()

    assert body["id"] == idea_id
    assert body["idea"]["status"] == "archived"


def test_archive_idea_idempotent(client, conn):
    """Archiving an already archived idea is idempotent."""
    from services import idea_service

    idea_id = idea_service.create_idea(conn, name="To Archive")
    idea_service.archive_idea(conn, idea_id=idea_id)

    response = client.post(f"/api/ideas/{idea_id}/archive")
    assert response.status_code == 200
    body = response.json()

    assert body["idea"]["status"] == "archived"


def test_archive_idea_not_found(client, conn):
    """Archive idea returns 400 when idea doesn't exist."""
    response = client.post("/api/ideas/nonexistent-id/archive")
    assert response.status_code == 400


# --- GET /api/ideas/:id/playbook ---


def test_get_playbook_default(client, conn):
    """Get playbook returns default config when no playbook exists."""
    from services import idea_service

    idea_id = idea_service.create_idea(conn, name="No Playbook")

    response = client.get(f"/api/ideas/{idea_id}/playbook")
    assert response.status_code == 200
    body = response.json()

    assert body["idea_id"] == idea_id
    assert body["version"] is None
    assert "config" in body
    assert "problem_hypothesis" in body["config"]


def test_get_playbook_with_version(client, conn):
    """Get playbook returns saved config when playbook exists."""
    from services import idea_service

    idea_id = idea_service.create_idea(conn, name="With Playbook")
    idea_service.create_playbook(
        conn,
        idea_id=idea_id,
        config={
            "problem_hypothesis": "Test problem",
            "target_industries": ["SaaS"],
            "job_titles": ["CTO"],
        },
    )

    response = client.get(f"/api/ideas/{idea_id}/playbook")
    assert response.status_code == 200
    body = response.json()

    assert body["idea_id"] == idea_id
    assert body["version"] == 1
    assert body["config"]["problem_hypothesis"] == "Test problem"
    assert "SaaS" in body["config"]["target_industries"]
    assert "CTO" in body["config"]["job_titles"]


def test_get_playbook_idea_not_found(client, conn):
    """Get playbook returns default config when idea doesn't exist (no playbook)."""
    response = client.get("/api/ideas/nonexistent-id/playbook")
    # get_playbook_config returns default config when no playbook exists
    assert response.status_code == 200
    body = response.json()
    assert body["version"] is None
