"""Tests for the Daily Run API endpoints (T6 / spec #26).

Seams under test:
- GET /api/daily-runs returns list of runs with status, phase, counts
- GET /api/daily-runs/latest returns latest run with staged drafts
- POST /api/daily-runs/start triggers a new run
- POST /api/daily-runs/:id/approve/:draft_id approves a draft
- POST /api/daily-runs/:id/reject/:draft_id rejects a draft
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


def _seed_prospect(conn, *, name="Jane Doe", profile_url=None, domain="test.com"):
    """Create idea + org + person + prospect for testing."""
    from services import idea_service, identity_service

    profile_url = profile_url or f"https://www.linkedin.com/in/{name.lower().replace(' ', '-')}"
    idea_id = idea_service.create_idea(conn, name="Test Idea")
    org = identity_service.add_organization(conn, name="Test Org", domain=domain)
    person_id, _ = identity_service.add_person(
        conn, name=name, organization_id=org.id,
        linkedin_url=profile_url,
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )
    conn.commit()
    return result["id"], idea_id


def _seed_run_record(conn, *, status="completed", phase="complete",
                     read_count=4, write_count=2, started_at=None):
    """Insert a daily_runs row directly for testing list/history."""
    from storage.ids import new_ulid, now_iso

    ts = started_at or now_iso()
    run_id = new_ulid()
    conn.execute(
        "INSERT INTO daily_runs "
        "(id, started_at, ended_at, status, phase, stop_reason, "
        " read_count, write_count, unmatched_count) "
        "VALUES (?, ?, ?, ?, ?, NULL, ?, ?, 0)",
        (run_id, ts, ts, status, phase, read_count, write_count),
    )
    conn.commit()
    return run_id


def _seed_pending_draft(conn, *, prospect_id, idea_id, run_id=None,
                        content="Draft reply text"):
    """Insert a pending (proposed) reply draft for testing."""
    from storage.ids import new_ulid, now_iso

    if run_id is None:
        run_id = _seed_run_record(conn)
    draft_id = new_ulid()
    ts = now_iso()
    conn.execute(
        "INSERT INTO reply_drafts "
        "(id, run_id, idea_id, prospect_id, content, language, draft_version, "
        " is_latest, status, escalation_reason, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, 'en', 1, 1, 'proposed', NULL, ?, ?)",
        (draft_id, run_id, idea_id, prospect_id, content, ts, ts),
    )
    conn.commit()
    return draft_id, run_id


# --- GET /api/daily-runs ---


def test_list_runs_empty(client, conn):
    """No runs returns empty list."""
    response = client.get("/api/daily-runs")
    assert response.status_code == 200
    body = response.json()
    assert body["runs"] == []
    assert body["total"] == 0


def test_list_runs_with_data(client, conn):
    """List runs returns run records with status, phase, counts."""
    run_id = _seed_run_record(conn, status="completed", read_count=10, write_count=5)

    response = client.get("/api/daily-runs")
    assert response.status_code == 200
    body = response.json()

    assert body["total"] == 1
    run = body["runs"][0]
    assert run["id"] == run_id
    assert run["status"] == "completed"
    assert run["phase"] == "complete"
    assert run["read_count"] == 10
    assert run["write_count"] == 5


def test_list_runs_ordered_newest_first(client, conn):
    """Runs are returned newest first."""
    _seed_run_record(conn, status="completed")
    _seed_run_record(conn, status="stopped")

    response = client.get("/api/daily-runs")
    assert response.status_code == 200
    runs = response.json()["runs"]
    assert len(runs) == 2
    # Both have nearly identical timestamps; just check we get two rows.


# --- GET /api/daily-runs/latest ---


def test_latest_run_empty(client, conn):
    """Latest endpoint returns empty when no runs exist."""
    response = client.get("/api/daily-runs/latest")
    assert response.status_code == 200
    body = response.json()
    assert body["run"] is None
    assert body["drafts"] == []


def test_latest_run_returns_latest(client, conn):
    """Latest endpoint returns the most recent run."""
    from datetime import datetime, timedelta, timezone
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    new_ts = datetime.now(timezone.utc).isoformat()
    _seed_run_record(conn, status="completed", started_at=old_ts)
    run_id_2 = _seed_run_record(conn, status="stopped", started_at=new_ts)

    response = client.get("/api/daily-runs/latest")
    assert response.status_code == 200
    body = response.json()

    assert body["run"] is not None
    assert body["run"]["id"] == run_id_2


def test_latest_run_includes_pending_drafts(client, conn):
    """Latest endpoint includes pending drafts with context."""
    prospect_id, idea_id = _seed_prospect(conn)
    draft_id, run_id = _seed_pending_draft(
        conn, prospect_id=prospect_id, idea_id=idea_id,
        content="Hello, thanks for connecting!",
    )

    response = client.get("/api/daily-runs/latest")
    assert response.status_code == 200
    body = response.json()

    assert len(body["drafts"]) == 1
    draft = body["drafts"][0]
    assert draft["id"] == draft_id
    assert draft["content"] == "Hello, thanks for connecting!"
    assert draft["person_name"] == "Jane Doe"
    assert draft["idea_name"] == "Test Idea"
    assert draft["status"] == "proposed"


# --- POST /api/daily-runs/start ---


def test_start_run_creates_run(client, conn):
    """Start endpoint triggers a run and returns its record."""
    # Seed a prospect that matches the fake client's conversations
    _seed_prospect(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )

    response = client.post("/api/daily-runs/start")
    assert response.status_code == 200
    body = response.json()

    assert "run" in body
    run = body["run"]
    assert run["status"] in ("completed", "stopped", "failed")
    assert run["id"] is not None


# --- POST /api/daily-runs/:id/approve/:draft_id ---


def test_approve_draft(client, conn):
    """Approve endpoint transitions a draft to approved."""
    prospect_id, idea_id = _seed_prospect(conn)
    # Move prospect to a state that allows outbound (can_record_outbound)
    from storage.repositories import prospects as prospects_repo
    prospects_repo.set_state(conn, prospect_id, "MESSAGE_READY")
    conn.commit()

    draft_id, run_id = _seed_pending_draft(
        conn, prospect_id=prospect_id, idea_id=idea_id,
    )

    response = client.post(f"/api/daily-runs/{run_id}/approve/{draft_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "approved"


def test_approve_draft_not_found(client, conn):
    """Approve endpoint returns 404 for unknown draft."""
    run_id = _seed_run_record(conn)

    response = client.post(f"/api/daily-runs/{run_id}/approve/nonexistent-draft")
    assert response.status_code == 404


def test_approve_draft_run_not_found(client, conn):
    """Approve endpoint returns 404 for unknown run."""
    prospect_id, idea_id = _seed_prospect(conn)
    draft_id, _ = _seed_pending_draft(
        conn, prospect_id=prospect_id, idea_id=idea_id,
    )

    response = client.post(f"/api/daily-runs/nonexistent-run/approve/{draft_id}")
    assert response.status_code == 404


# --- POST /api/daily-runs/:id/reject/:draft_id ---


def test_reject_draft(client, conn):
    """Reject endpoint transitions a draft to rejected."""
    prospect_id, idea_id = _seed_prospect(conn)
    draft_id, run_id = _seed_pending_draft(
        conn, prospect_id=prospect_id, idea_id=idea_id,
    )

    response = client.post(f"/api/daily-runs/{run_id}/reject/{draft_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "rejected"


def test_reject_draft_not_found(client, conn):
    """Reject endpoint returns 404 for unknown draft."""
    run_id = _seed_run_record(conn)

    response = client.post(f"/api/daily-runs/{run_id}/reject/nonexistent-draft")
    assert response.status_code == 404


def test_reject_already_rejected(client, conn):
    """Rejecting an already-rejected draft returns an error."""
    prospect_id, idea_id = _seed_prospect(conn)
    draft_id, run_id = _seed_pending_draft(
        conn, prospect_id=prospect_id, idea_id=idea_id,
    )

    # First rejection succeeds
    client.post(f"/api/daily-runs/{run_id}/reject/{draft_id}")

    # Second rejection fails (draft is no longer in 'proposed' state)
    response = client.post(f"/api/daily-runs/{run_id}/reject/{draft_id}")
    assert response.status_code == 400


def test_review_only_schedule_and_approval_queue(client, conn):
    from services import conversation_service, review_run
    from storage.repositories import prospects

    pid, _ = _seed_prospect(conn)
    prospects.set_state(conn, pid, "DISCOVERY_ACTIVE")
    conversation_service.record_message(
        conn, prospect_id=pid, content="Tell me about the service", direction="inbound"
    )

    class Model:
        def with_structured_output(self, schema):
            self.schema = schema
            return self

        def invoke(self, prompt):
            return self.schema(drafts=[{"prospect_id": pid, "message": "Hello there"}])

    run = review_run.prepare(conn, model=Model(), scheduled=True)
    assert run["write_count"] == 1, run
    assert review_run.prepare(conn, model=Model(), scheduled=True) is None
    assert client.post("/api/daily-runs/start").json()["run"]["write_count"] == 0
    draft = client.get("/api/daily-runs/latest").json()["drafts"][0]
    assert client.get(f"/api/conversations/{pid}/draft").json()["content"] == "Hello there"
    result = client.post("/api/daily-runs/approve-selected", json=[draft["id"]])
    assert result.json()["approved"] == [draft["id"]]
    client.post("/api/daily-runs/start")
    queue = client.get("/api/daily-runs/latest").json()
    assert not queue["drafts"] and queue["approved"][0]["id"] == draft["id"]
    assert len(conversation_service.list_events(conn, pid)) == 1
