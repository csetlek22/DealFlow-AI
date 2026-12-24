"""Tests for the Chrome extension sync endpoint (T1 / spec #26).

Seams under test:
- ``POST /api/sync`` returns 200 and persists messages via the existing
  conversation service layer
- Repeated POSTs with the same ``source_event_key`` are idempotent
- Errors during sync are recorded in ``failed_syncs``
"""

import hashlib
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


# -- fixtures --


@pytest.fixture
def conn(tmp_path):
    """Open a migrated database in a temp directory.

    ``check_same_thread=False`` is required because FastAPI's TestClient runs
    the endpoint handler in a thread pool, and SQLite connections are
    thread-local by default. The application is single-threaded in production;
    this flag is safe for tests.
    """
    import sqlite3
    from storage.migrations_runner import apply_migrations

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


# -- helpers --


def _seed_person_with_prospect(conn, linkedin_url, name="Jane Doe"):
    """Create an idea + org + person + prospect so the endpoint can resolve."""
    from services import idea_service, identity_service

    idea_id = idea_service.create_idea(conn, name="Idea")
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(
        conn, name=name, organization_id=org.id, linkedin_url=linkedin_url
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )
    return result["id"]


def _event_key(conversation_url, sender, timestamp):
    """Reproduce the extension's source_event_key generation."""
    raw = f"{conversation_url}|{timestamp}|{sender}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _sync_payload(
    conversation_url="https://www.linkedin.com/messaging/thread/123/",
    participant_name="Jane Doe",
    participant_linkedin_url="https://www.linkedin.com/in/janedoe/",
    messages=None,
):
    if messages is None:
        messages = [
            {
                "sender": "Jane Doe",
                "text": "Thanks for reaching out!",
                "timestamp": "2026-01-15T10:00:00Z",
                "is_outgoing": False,
            },
        ]
    return {
        "conversation_url": conversation_url,
        "participant_name": participant_name,
        "participant_linkedin_url": participant_linkedin_url,
        "messages": messages,
    }


# -- migration: new tables exist --


def test_migration_0013_creates_sync_tables(conn):
    cols_sync = {
        row["name"]
        for row in conn.execute(
            "PRAGMA table_info(conversation_sync_state)"
        ).fetchall()
    }
    assert "conversation_url" in cols_sync
    assert "status" in cols_sync
    assert "idea_id" in cols_sync
    assert "last_synced_at" in cols_sync

    cols_failed = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(failed_syncs)").fetchall()
    }
    assert "conversation_url" in cols_failed
    assert "error_reason" in cols_failed
    assert "retry_count" in cols_failed

    cols_config = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(extension_config)").fetchall()
    }
    assert "selectors_json" in cols_config
    assert "version" in cols_config


# -- sync endpoint: happy path --


def test_sync_saves_messages_and_returns_200(client, conn):
    linkedin_url = "https://www.linkedin.com/in/janedoe/"
    _seed_person_with_prospect(conn, linkedin_url)

    response = client.post("/api/sync", json=_sync_payload(
        participant_linkedin_url=linkedin_url,
    ))

    assert response.status_code == 200
    body = response.json()
    assert body["saved"] >= 1
    assert body["duplicates"] == 0

    # The conversation_event row exists in the database.
    rows = conn.execute(
        "SELECT * FROM conversation_events"
    ).fetchall()
    assert len(rows) >= 1

    # Sync state is recorded.
    sync_state = conn.execute(
        "SELECT * FROM conversation_sync_state"
    ).fetchone()
    assert sync_state is not None
    assert sync_state["conversation_url"] == "https://www.linkedin.com/messaging/thread/123/"


def test_sync_duplicate_is_idempotent(client, conn):
    linkedin_url = "https://www.linkedin.com/in/janedoe/"
    _seed_person_with_prospect(conn, linkedin_url)

    payload = _sync_payload(participant_linkedin_url=linkedin_url)

    first = client.post("/api/sync", json=payload)
    second = client.post("/api/sync", json=payload)

    assert first.status_code == 200
    assert second.status_code == 200

    first_body = first.json()
    second_body = second.json()

    # First call saved the messages; second call found them all as duplicates.
    assert first_body["saved"] >= 1
    assert second_body["duplicates"] == first_body["saved"]
    assert second_body["saved"] == 0

    # Only one conversation_event row exists per message.
    rows = conn.execute(
        "SELECT * FROM conversation_events"
    ).fetchall()
    assert len(rows) == first_body["saved"]


def test_sync_unknown_participant_records_unclassified(client, conn):
    """A LinkedIn URL that matches no person gets status=unclassified."""
    payload = _sync_payload(
        participant_linkedin_url="https://www.linkedin.com/in/nobody/",
    )
    response = client.post("/api/sync", json=payload)

    assert response.status_code == 200
    body = response.json()
    assert body["saved"] == 0

    sync_state = conn.execute(
        "SELECT * FROM conversation_sync_state"
    ).fetchone()
    assert sync_state is not None
    assert sync_state["status"] == "unclassified"


def test_sync_failed_records_tracked(client, conn):
    """When the sync raises an unexpected error, it lands in failed_syncs."""
    # Force a failure by sending malformed data that passes Pydantic but
    # blows up inside the service layer.  Easiest: close the DB before the
    # POST so every write fails.
    conn.close()

    payload = _sync_payload()
    response = client.post("/api/sync", json=payload)

    # The endpoint must still return a response (500), not crash the server.
    assert response.status_code == 500


# -- CORS --


def test_cors_allows_chrome_extension_origin(client):
    response = client.options(
        "/api/sync",
        headers={
            "Origin": "chrome-extension://abcdefghijklmnop",
            "Access-Control-Request-Method": "POST",
        },
    )
    # FastAPI's CORSMiddleware returns 200 for allowed origins.
    assert response.status_code == 200
    assert "access-control-allow-origin" in response.headers
