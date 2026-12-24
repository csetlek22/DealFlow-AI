"""Tests for the failed syncs API endpoints (T7 / spec #26).

Seams under test:
- GET /api/failed-syncs returns list of failed conversations with error_reason, retry_count, last_attempted_at
- POST /api/failed-syncs/:id/retry resets retry_count and marks for retry
- Error handling for missing failed syncs
"""

import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from storage.ids import new_ulid, now_iso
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


def _seed_failed_sync(conn, *, conversation_url=None, error_reason="Selector not found", retry_count=0):
    """Create a failed_syncs row for testing."""
    if conversation_url is None:
        conversation_url = "https://www.linkedin.com/messaging/thread/123/"

    failed_id = new_ulid()
    ts = now_iso()
    conn.execute(
        "INSERT INTO failed_syncs "
        "(id, conversation_url, error_reason, retry_count, last_attempted_at, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (failed_id, conversation_url, error_reason, retry_count, ts, ts),
    )
    conn.commit()
    return failed_id


# --- GET /api/failed-syncs ---


def test_list_failed_syncs_empty(client, conn):
    """No failed syncs returns empty list."""
    response = client.get("/api/failed-syncs")
    assert response.status_code == 200
    body = response.json()
    assert body["failed_syncs"] == []
    assert body["total"] == 0


def test_list_failed_syncs_with_data(client, conn):
    """List failed syncs returns error details."""
    failed_id = _seed_failed_sync(
        conn,
        conversation_url="https://www.linkedin.com/messaging/thread/456/",
        error_reason="Timeout while loading messages",
        retry_count=2,
    )

    response = client.get("/api/failed-syncs")
    assert response.status_code == 200
    body = response.json()

    assert body["total"] == 1
    failed = body["failed_syncs"][0]
    assert failed["id"] == failed_id
    assert failed["conversation_url"] == "https://www.linkedin.com/messaging/thread/456/"
    assert failed["error_reason"] == "Timeout while loading messages"
    assert failed["retry_count"] == 2
    assert "last_attempted_at" in failed


def test_list_failed_syncs_multiple(client, conn):
    """Multiple failed syncs are returned."""
    _seed_failed_sync(conn, conversation_url="https://linkedin.com/msg/1/")
    _seed_failed_sync(conn, conversation_url="https://linkedin.com/msg/2/")
    _seed_failed_sync(conn, conversation_url="https://linkedin.com/msg/3/")

    response = client.get("/api/failed-syncs")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3


# --- POST /api/failed-syncs/:id/retry ---


def test_retry_failed_sync_resets_count(client, conn):
    """Retry endpoint resets retry_count and updates last_attempted_at."""
    failed_id = _seed_failed_sync(conn, retry_count=3)

    response = client.post(f"/api/failed-syncs/{failed_id}/retry")
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == failed_id
    assert body["retry_count"] == 0
    assert body["status"] == "pending_retry"

    # Verify database was updated
    row = conn.execute(
        "SELECT retry_count FROM failed_syncs WHERE id = ?", (failed_id,)
    ).fetchone()
    assert row["retry_count"] == 0


def test_retry_failed_sync_not_found(client, conn):
    """Retry endpoint returns 404 for unknown failed sync."""
    response = client.post("/api/failed-syncs/nonexistent-id/retry")
    assert response.status_code == 404


def test_retry_failed_sync_marks_for_retry(client, conn):
    """Retry endpoint marks the sync for retry (status field in response)."""
    failed_id = _seed_failed_sync(conn, error_reason="Network error")

    response = client.post(f"/api/failed-syncs/{failed_id}/retry")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "pending_retry"
    assert body["error_reason"] == "Network error"
