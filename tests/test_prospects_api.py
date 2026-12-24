"""Tests for the Prospects API endpoints (T9 / spec #26).

Seams under test:
- GET /api/prospects returns list of prospects with filters
- GET /api/prospects/:id returns prospect detail with scores and messages
- Filter by idea_id, state, min_fit_score
- Error handling for missing prospects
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


def _seed_prospect(conn, *, state="DISCOVERED", fit_score=None, person_name="John Doe"):
    """Create idea + org + person + prospect for testing."""
    from services import idea_service, identity_service
    from storage.repositories import prospects as prospects_repo

    idea_id = idea_service.create_idea(conn, name="Test Idea")
    org = identity_service.add_organization(conn, name="Test Org", domain="test.com")
    person_id, _ = identity_service.add_person(
        conn, name=person_name, organization_id=org.id,
        linkedin_url=f"https://www.linkedin.com/in/{person_name.lower().replace(' ', '')}/"
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state=state,
    )
    prospect_id = result["id"]

    # Update scores if provided
    if fit_score is not None:
        conn.execute(
            "UPDATE prospects SET fit_score = ?, icp_score = ?, "
            "business_need_score = ?, recency_score = ?, signal_strength_score = ? "
            "WHERE id = ?",
            (fit_score, 2, 3, 1, 2, prospect_id),
        )
        conn.commit()

    return prospect_id, idea_id


# --- GET /api/prospects ---


def test_list_prospects_empty(client, conn):
    """No prospects returns empty list."""
    response = client.get("/api/prospects")
    assert response.status_code == 200
    body = response.json()
    assert body["prospects"] == []
    assert body["total"] == 0


def test_list_prospects_with_data(client, conn):
    """List prospects returns basic info."""
    prospect_id, idea_id = _seed_prospect(conn)

    response = client.get("/api/prospects")
    assert response.status_code == 200
    body = response.json()

    assert body["total"] == 1
    prospect = body["prospects"][0]
    assert prospect["prospect_id"] == prospect_id
    assert prospect["person_name"] == "John Doe"
    assert prospect["idea_name"] == "Test Idea"
    assert prospect["organization_name"] == "Test Org"
    assert prospect["state"] == "DISCOVERED"


def test_list_prospects_includes_scores(client, conn):
    """Score badges are included in the list response."""
    prospect_id, _ = _seed_prospect(conn, fit_score=8)

    response = client.get("/api/prospects")
    assert response.status_code == 200
    prospect = response.json()["prospects"][0]

    assert prospect["fit_score"] == 8
    assert prospect["icp_score"] == 2
    assert prospect["business_need_score"] == 3
    assert prospect["recency_score"] == 1
    assert prospect["signal_strength_score"] == 2


def test_list_prospects_filter_by_idea(client, conn):
    """Filter by idea_id returns only matching prospects."""
    prospect_id1, idea_id1 = _seed_prospect(conn, person_name="Person One")
    prospect_id2, idea_id2 = _seed_prospect(conn, person_name="Person Two")

    response = client.get("/api/prospects", params={"idea_id": idea_id1})
    assert response.status_code == 200
    body = response.json()

    assert body["total"] == 1
    assert body["prospects"][0]["prospect_id"] == prospect_id1


def test_list_prospects_filter_by_state(client, conn):
    """Filter by state returns only matching prospects."""
    prospect_id1, _ = _seed_prospect(conn, state="DISCOVERED", person_name="Person One")
    # Create second prospect in different state
    from services import idea_service, identity_service
    idea_id = idea_service.create_idea(conn, name="Second Idea")
    org = identity_service.add_organization(conn, name="Second Org", domain="second.com")
    person_id, _ = identity_service.add_person(
        conn, name="Person Two", organization_id=org.id,
        linkedin_url="https://www.linkedin.com/in/persontwo/"
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="QUALIFIED",
    )

    response = client.get("/api/prospects", params={"state": "DISCOVERED"})
    assert response.status_code == 200
    body = response.json()

    assert body["total"] == 1
    assert body["prospects"][0]["prospect_id"] == prospect_id1


def test_list_prospects_filter_by_min_fit_score(client, conn):
    """Filter by min_fit_score returns only prospects at or above threshold."""
    prospect_id1, _ = _seed_prospect(conn, fit_score=8, person_name="High Score")
    prospect_id2, _ = _seed_prospect(conn, fit_score=3, person_name="Low Score")

    response = client.get("/api/prospects", params={"min_fit_score": 5})
    assert response.status_code == 200
    body = response.json()

    assert body["total"] == 1
    assert body["prospects"][0]["prospect_id"] == prospect_id1
    assert body["prospects"][0]["fit_score"] == 8


def test_list_prospects_includes_message_count(client, conn):
    """Message count is included in the list response."""
    prospect_id, _ = _seed_prospect(conn)

    # Add conversation events
    from storage.repositories import conversation_events as events_repo
    events_repo.append_event(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="Hello!",
        authored_by="user",
        source="manual-entry",
    )
    conn.commit()

    response = client.get("/api/prospects")
    assert response.status_code == 200
    prospect = response.json()["prospects"][0]

    assert prospect["message_count"] == 1


# --- GET /api/prospects/:id ---


def test_get_prospect_detail(client, conn):
    """Detail endpoint returns full prospect with scores."""
    prospect_id, _ = _seed_prospect(conn, fit_score=7)

    response = client.get(f"/api/prospects/{prospect_id}")
    assert response.status_code == 200
    body = response.json()

    assert body["prospect_id"] == prospect_id
    assert body["person_name"] == "John Doe"
    assert body["idea_name"] == "Test Idea"
    assert body["organization_name"] == "Test Org"
    assert body["state"] == "DISCOVERED"
    assert body["fit_score"] == 7
    assert body["icp_score"] == 2
    assert body["person_linkedin_url"] is not None


def test_get_prospect_not_found(client, conn):
    """Detail endpoint returns 404 for unknown prospect."""
    response = client.get("/api/prospects/nonexistent-id")
    assert response.status_code == 404


def test_get_prospect_includes_messages(client, conn):
    """Detail endpoint includes conversation history."""
    prospect_id, _ = _seed_prospect(conn)

    # Add conversation events
    from storage.repositories import conversation_events as events_repo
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

    response = client.get(f"/api/prospects/{prospect_id}")
    assert response.status_code == 200
    body = response.json()

    assert len(body["messages"]) == 2
    msg = body["messages"][0]
    assert "content" in msg
    assert "direction" in msg
    assert "created_at" in msg


def test_get_prospect_messages_ordered(client, conn):
    """Messages are returned in chronological order."""
    prospect_id, _ = _seed_prospect(conn)

    from storage.repositories import conversation_events as events_repo
    events_repo.append_event(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="First message",
        authored_by="user",
        source="manual-entry",
    )
    events_repo.append_event(
        conn,
        prospect_id=prospect_id,
        direction="outbound",
        content="Second message",
        authored_by="user",
        source="manual-entry",
    )
    conn.commit()

    response = client.get(f"/api/prospects/{prospect_id}")
    messages = response.json()["messages"]

    assert len(messages) == 2
    assert messages[0]["direction"] == "inbound"
    assert messages[1]["direction"] == "outbound"
