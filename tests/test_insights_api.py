"""Tests for the Validation Insights API endpoints (T11 / spec #26).

Seams under test:
- GET /api/metrics returns funnel metrics for all ideas
- GET /api/evidence returns evidence list with optional filters
- GET /api/hypotheses returns hypothesis support summary per idea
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


def _seed_idea_with_prospects(conn, *, name="Test Idea", prospect_count=2):
    """Create an idea with org, person, prospects, and evidence."""
    from services import idea_service, identity_service
    from storage.repositories import evidence as evidence_repo

    idea_id = idea_service.create_idea(conn, name=name)
    org = identity_service.add_organization(conn, name=f"{name} Org", domain=f"{name.lower().replace(' ', '')}.com")
    prospect_ids = []
    for i in range(prospect_count):
        person_id, _ = identity_service.add_person(
            conn, name=f"Person {i}", organization_id=org.id,
            linkedin_url=f"https://www.linkedin.com/in/{name.lower().replace(' ', '')}{i}/"
        )
        result = identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_id,
            organization_id=org.id,
            person_id=person_id,
            state="DISCOVERED",
        )
        prospect_ids.append(result["id"])

    conn.commit()
    return idea_id, prospect_ids


def _seed_evidence(conn, *, prospect_id, cls, claim, category="problem",
                   confidence="high", supports_hypothesis=None):
    """Insert an evidence row for a prospect."""
    from storage.repositories import evidence as evidence_repo
    result = evidence_repo.insert_evidence(
        conn,
        prospect_id=prospect_id,
        cls=cls,
        claim=claim,
        source="test",
        confidence=confidence,
        extraction_method="human",
        supports_hypothesis=supports_hypothesis,
        category=category,
    )
    conn.commit()
    return result["id"]


# --- GET /api/metrics ---


def test_get_metrics_empty(client, conn):
    """No ideas returns empty metrics list."""
    response = client.get("/api/metrics")
    assert response.status_code == 200
    body = response.json()
    assert body["ideas"] == []


def test_get_metrics_with_ideas(client, conn):
    """Returns metrics for each active idea."""
    idea_id, _ = _seed_idea_with_prospects(conn)

    response = client.get("/api/metrics")
    assert response.status_code == 200
    body = response.json()
    assert len(body["ideas"]) == 1
    assert body["ideas"][0]["idea_name"] == "Test Idea"
    assert "funnel" in body["ideas"][0]
    assert "rates" in body["ideas"][0]
    assert "evidence" in body["ideas"][0]


def test_get_metrics_funnel_counts(client, conn):
    """Funnel counts reflect seeded prospects."""
    idea_id, prospect_ids = _seed_idea_with_prospects(conn, prospect_count=3)

    response = client.get("/api/metrics")
    body = response.json()
    funnel = body["ideas"][0]["funnel"]
    assert funnel["researched_prospects"] == 3


def test_get_metrics_evidence_summary(client, conn):
    """Evidence summary reflects seeded evidence rows."""
    idea_id, prospect_ids = _seed_idea_with_prospects(conn)
    _seed_evidence(conn, prospect_id=prospect_ids[0], cls="customer_statement",
                   claim="Problem A", category="problem", supports_hypothesis=1)
    _seed_evidence(conn, prospect_id=prospect_ids[0], cls="ai_inference",
                   claim="Inference B", category="existing_solution")

    response = client.get("/api/metrics")
    body = response.json()
    evidence = body["ideas"][0]["evidence"]
    assert evidence["by_class"]["customer_statement"] == 1
    assert evidence["by_class"]["ai_inference"] == 1
    assert evidence["by_category"]["problem"] == 1
    assert evidence["by_category"]["existing_solution"] == 1


# --- GET /api/evidence ---


def test_get_evidence_empty(client, conn):
    """No evidence returns empty list."""
    response = client.get("/api/evidence")
    assert response.status_code == 200
    body = response.json()
    assert body["evidence"] == []
    assert body["total"] == 0


def test_get_evidence_returns_all(client, conn):
    """Returns all evidence rows across ideas."""
    idea_id, prospect_ids = _seed_idea_with_prospects(conn)
    _seed_evidence(conn, prospect_id=prospect_ids[0], cls="customer_statement",
                   claim="Problem A", category="problem")
    _seed_evidence(conn, prospect_id=prospect_ids[1], cls="ai_inference",
                   claim="Inference B", category="existing_solution")

    response = client.get("/api/evidence")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2


def test_get_evidence_filter_by_idea(client, conn):
    """Filter by idea_id returns only that idea's evidence."""
    idea_id1, pids1 = _seed_idea_with_prospects(conn, name="Idea One")
    idea_id2, pids2 = _seed_idea_with_prospects(conn, name="Idea Two")
    _seed_evidence(conn, prospect_id=pids1[0], cls="customer_statement", claim="P1")
    _seed_evidence(conn, prospect_id=pids2[0], cls="customer_statement", claim="P2")

    response = client.get(f"/api/evidence?idea_id={idea_id1}")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["evidence"][0]["claim"] == "P1"


def test_get_evidence_filter_by_class(client, conn):
    """Filter by class returns only matching evidence."""
    idea_id, prospect_ids = _seed_idea_with_prospects(conn)
    _seed_evidence(conn, prospect_id=prospect_ids[0], cls="customer_statement", claim="A")
    _seed_evidence(conn, prospect_id=prospect_ids[0], cls="ai_inference", claim="B")

    response = client.get("/api/evidence?class=customer_statement")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["evidence"][0]["class"] == "customer_statement"


def test_get_evidence_filter_by_category(client, conn):
    """Filter by category returns only matching evidence."""
    idea_id, prospect_ids = _seed_idea_with_prospects(conn)
    _seed_evidence(conn, prospect_id=prospect_ids[0], cls="customer_statement",
                   claim="A", category="problem")
    _seed_evidence(conn, prospect_id=prospect_ids[0], cls="customer_statement",
                   claim="B", category="existing_solution")

    response = client.get("/api/evidence?category=problem")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["evidence"][0]["category"] == "problem"


# --- GET /api/hypotheses ---


def test_get_hypotheses_empty(client, conn):
    """No ideas returns empty hypotheses list."""
    response = client.get("/api/hypotheses")
    assert response.status_code == 200
    body = response.json()
    assert body["hypotheses"] == []


def test_get_hypotheses_with_data(client, conn):
    """Returns hypothesis support summary per idea."""
    idea_id, prospect_ids = _seed_idea_with_prospects(conn)
    _seed_evidence(conn, prospect_id=prospect_ids[0], cls="customer_statement",
                   claim="Supports", supports_hypothesis=1)
    _seed_evidence(conn, prospect_id=prospect_ids[0], cls="customer_statement",
                   claim="Contradicts", supports_hypothesis=0)
    _seed_evidence(conn, prospect_id=prospect_ids[0], cls="ai_inference",
                   claim="Undetermined", supports_hypothesis=None)

    response = client.get("/api/hypotheses")
    assert response.status_code == 200
    body = response.json()
    assert len(body["hypotheses"]) == 1
    h = body["hypotheses"][0]
    assert h["idea_name"] == "Test Idea"
    assert h["support"] == 1
    assert h["contradict"] == 1
    assert h["undetermined"] == 1
    assert h["total"] == 3
