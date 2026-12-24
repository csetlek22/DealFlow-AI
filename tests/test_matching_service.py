"""Tests for the person/prospect matching service (T3 / ticket #29).

Seams under test:
- ``match_or_create_prospect`` looks up an existing person by LinkedIn URL
- When no person exists, creates a new Person + Organization + Prospect
- The one-person-one-Idea rule raises ``ConcurrentOutreachViolation``
- The sync endpoint wires the matching service after classification
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))
REAL_MIGRATIONS = SRC / "storage" / "migrations"

from domain.connection_state import ConcurrentOutreachViolation
from services import idea_service, identity_service, matching_service
from storage.db import connect


@pytest.fixture
def conn(tmp_path):
    """Open a migrated database in a temp directory."""
    import sqlite3
    from storage.migrations_runner import apply_migrations

    c = sqlite3.connect(
        str(tmp_path / "dealflow.db"),
        check_same_thread=False,
    )
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("PRAGMA journal_mode = WAL")
    apply_migrations(c, SRC / "storage" / "migrations")
    yield c
    c.close()


@pytest.fixture
def idea(conn):
    """Create a single active idea for the tests."""
    return idea_service.create_idea(conn, name="Test Idea")


def _seed_org(conn, name="Acme", domain="acme.com"):
    return identity_service.add_organization(conn, name=name, domain=domain)


# -- match_or_create_prospect: match existing person --


def test_match_existing_person_by_linkedin_url(conn, idea):
    """A LinkedIn URL that matches an existing person returns the prospect."""
    linkedin_url = "https://www.linkedin.com/in/janedoe/"
    org = _seed_org(conn)
    person_id, _ = identity_service.add_person(
        conn, name="Jane Doe", organization_id=org.id, linkedin_url=linkedin_url,
    )
    identity_service.attach_person_to_idea(
        conn,
        idea_id=idea,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )

    result = matching_service.match_or_create_prospect(
        conn,
        linkedin_url=linkedin_url,
        name="Jane Doe",
        idea_id=idea,
    )

    assert result["matched"] is True
    assert result["person_id"] == person_id
    assert result["created"] is False


def test_match_existing_person_normalizes_url(conn, idea):
    """URL normalization means trailing slashes and case don't matter."""
    linkedin_url = "https://www.linkedin.com/in/janedoe/"
    org = _seed_org(conn)
    person_id, _ = identity_service.add_person(
        conn, name="Jane Doe", organization_id=org.id, linkedin_url=linkedin_url,
    )
    identity_service.attach_person_to_idea(
        conn,
        idea_id=idea,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )

    # Different casing, no trailing slash -- should still match.
    result = matching_service.match_or_create_prospect(
        conn,
        linkedin_url="https://linkedin.com/in/JaneDoe",
        name="Jane Doe",
        idea_id=idea,
    )

    assert result["matched"] is True
    assert result["person_id"] == person_id


# -- match_or_create_prospect: no match creates new records --


def test_no_match_creates_new_person_and_prospect(conn, idea):
    """A LinkedIn URL that matches nothing creates a new person + prospect."""
    linkedin_url = "https://www.linkedin.com/in/newperson/"

    result = matching_service.match_or_create_prospect(
        conn,
        linkedin_url=linkedin_url,
        name="New Person",
        idea_id=idea,
    )

    assert result["matched"] is False
    assert result["created"] is True
    assert result["person_id"] is not None
    assert result["prospect_id"] is not None

    # Person row exists.
    person = conn.execute(
        "SELECT id, name, linkedin_url FROM people WHERE id = ?",
        (result["person_id"],),
    ).fetchone()
    assert person is not None
    assert person["name"] == "New Person"
    assert person["linkedin_url"] == linkedin_url

    # Prospect row exists.
    prospect = conn.execute(
        "SELECT id, idea_id, person_id, state FROM prospects WHERE id = ?",
        (result["prospect_id"],),
    ).fetchone()
    assert prospect is not None
    assert prospect["idea_id"] == idea
    assert prospect["person_id"] == result["person_id"]
    assert prospect["state"] == "DISCOVERED"


def test_no_match_creates_minimal_organization(conn, idea):
    """A new person without org info gets a minimal 'Unknown' organization."""
    result = matching_service.match_or_create_prospect(
        conn,
        linkedin_url="https://www.linkedin.com/in/nobody/",
        name="Unknown Person",
        idea_id=idea,
    )

    person = conn.execute(
        "SELECT organization_id FROM people WHERE id = ?",
        (result["person_id"],),
    ).fetchone()
    assert person["organization_id"] is not None

    # The organization should exist.
    org = conn.execute(
        "SELECT id, name FROM organizations WHERE id = ?",
        (person["organization_id"],),
    ).fetchone()
    assert org is not None


# -- one-person-one-Idea rule --


def test_person_already_in_different_idea_raises(conn):
    """A person already attached to another idea raises ConcurrentOutreachViolation."""
    idea_a = idea_service.create_idea(conn, name="Idea A")
    idea_b = idea_service.create_idea(conn, name="Idea B")
    linkedin_url = "https://www.linkedin.com/in/conflict/"

    org = _seed_org(conn)
    person_id, _ = identity_service.add_person(
        conn, name="Conflict Person", organization_id=org.id, linkedin_url=linkedin_url,
    )
    identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_a,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )

    with pytest.raises(ConcurrentOutreachViolation):
        matching_service.match_or_create_prospect(
            conn,
            linkedin_url=linkedin_url,
            name="Conflict Person",
            idea_id=idea_b,
        )


def test_person_already_in_same_idea_returns_existing(conn, idea):
    """Re-matching a person already in the same idea is idempotent."""
    linkedin_url = "https://www.linkedin.com/in/idempotent/"
    org = _seed_org(conn)
    person_id, _ = identity_service.add_person(
        conn, name="Idempotent Person", organization_id=org.id, linkedin_url=linkedin_url,
    )
    first = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )

    result = matching_service.match_or_create_prospect(
        conn,
        linkedin_url=linkedin_url,
        name="Idempotent Person",
        idea_id=idea,
    )

    assert result["matched"] is True
    assert result["person_id"] == person_id
    assert result["created"] is False


# -- sync endpoint wires matching service --


def test_sync_endpoint_calls_matching_service(conn):
    """The sync endpoint creates a person+prospect when LinkedIn URL is unknown."""
    from fastapi.testclient import TestClient
    from api.app import create_app

    idea_id = idea_service.create_idea(conn, name="Sync Idea")
    # Set the default idea for auto-matching.
    matching_service.set_default_idea(conn, idea_id)

    app = create_app(conn)
    client = TestClient(app)

    payload = {
        "conversation_url": "https://www.linkedin.com/messaging/thread/999/",
        "participant_name": "Auto Match Person",
        "participant_linkedin_url": "https://www.linkedin.com/in/automatch/",
        "messages": [
            {
                "sender": "Auto Match Person",
                "text": "Hello!",
                "timestamp": "2026-01-15T10:00:00Z",
                "is_outgoing": False,
            },
        ],
    }

    response = client.post("/api/sync", json=payload)

    assert response.status_code == 200
    body = response.json()
    # The person/prospect was auto-created, so messages should be saved.
    assert body["saved"] >= 1

    # Verify the person was created.
    person = conn.execute(
        "SELECT id FROM people WHERE linkedin_url = ?",
        ("https://www.linkedin.com/in/automatch/",),
    ).fetchone()
    assert person is not None

    # Verify sync state is active (not unclassified).
    sync_state = conn.execute(
        "SELECT status, idea_id FROM conversation_sync_state WHERE conversation_url = ?",
        ("https://www.linkedin.com/messaging/thread/999/",),
    ).fetchone()
    assert sync_state is not None
    assert sync_state["status"] == "active"
    assert sync_state["idea_id"] == idea_id
