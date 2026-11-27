"""Tests for referential integrity and uniqueness in the SQLite schema.

Covers the approved rules:
- Foreign keys are enforced (a prospect cannot reference a missing idea/org).
- One organization per domain.
- One person per LinkedIn URL.
- One prospect per (idea, person) and (idea, organization-without-person).
- At most one *active-outreach* prospect per person across all ideas.
- A person dedup key is unique.
"""

import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from storage.db import connect
from storage.ids import new_ulid, now_iso


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _ts():
    return now_iso()


def _insert_idea(conn, name="Idea"):
    idea_id = new_ulid()
    ts = _ts()
    conn.execute(
        "INSERT INTO ideas (id, name, status, hypothesis, created_at, updated_at) "
        "VALUES (?, ?, 'active', '', ?, ?)",
        (idea_id, name, ts, ts),
    )
    return idea_id


def _insert_org(conn, name="Acme", domain=None):
    org_id = new_ulid()
    ts = _ts()
    conn.execute(
        "INSERT INTO organizations "
        "(id, name, name_normalized, domain, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (org_id, name, name.lower(), domain, ts, ts),
    )
    return org_id


def _insert_person(conn, org_id=None, name="Jane", linkedin=None, dedup_key=None):
    person_id = new_ulid()
    ts = _ts()
    dedup_key = dedup_key or f"name:{name.lower()}|org:{org_id}"
    conn.execute(
        "INSERT INTO people "
        "(id, organization_id, name, linkedin_url, dedup_key, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (person_id, org_id, name, linkedin, dedup_key, ts, ts),
    )
    return person_id


def _insert_prospect(conn, idea_id, org_id, person_id=None, state="DISCOVERED"):
    prospect_id = new_ulid()
    ts = _ts()
    conn.execute(
        "INSERT INTO prospects "
        "(id, idea_id, organization_id, person_id, state, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (prospect_id, idea_id, org_id, person_id, state, ts, ts),
    )
    return prospect_id


def test_prospect_references_missing_idea_fails(conn):
    org_id = _insert_org(conn)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_prospect(conn, "missing-idea", org_id)


def test_prospect_references_missing_org_fails(conn):
    idea_id = _insert_idea(conn)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_prospect(conn, idea_id, "missing-org")


def test_organization_domain_is_unique(conn):
    _insert_org(conn, name="Acme", domain="acme.com")
    with pytest.raises(sqlite3.IntegrityError):
        _insert_org(conn, name="Acme Two", domain="acme.com")


def test_person_linkedin_normalized_is_unique(conn):
    ts = _ts()
    conn.execute(
        "INSERT INTO people (id, name, linkedin_url_normalized, dedup_key, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (new_ulid(), "Jane", "linkedin.com/in/jane", "k1", ts, ts),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO people (id, name, linkedin_url_normalized, dedup_key, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (new_ulid(), "Jane Doe", "linkedin.com/in/jane", "k2", ts, ts),
        )


def test_person_dedup_key_is_unique(conn):
    org_id = _insert_org(conn)
    _insert_person(conn, org_id=org_id, name="Jane", dedup_key="dup")
    with pytest.raises(sqlite3.IntegrityError):
        _insert_person(conn, org_id=org_id, name="Jane", dedup_key="dup")


def test_one_prospect_per_idea_and_person(conn):
    idea_id = _insert_idea(conn)
    org_id = _insert_org(conn)
    person_id = _insert_person(conn, org_id=org_id)

    _insert_prospect(conn, idea_id, org_id, person_id=person_id)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_prospect(conn, idea_id, org_id, person_id=person_id)


def test_one_prospect_per_idea_and_org_without_person(conn):
    idea_id = _insert_idea(conn)
    org_id = _insert_org(conn)

    _insert_prospect(conn, idea_id, org_id, person_id=None)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_prospect(conn, idea_id, org_id, person_id=None)


def test_one_active_outreach_per_person_across_ideas(conn):
    org_id = _insert_org(conn)
    person_id = _insert_person(conn, org_id=org_id)
    idea_a = _insert_idea(conn, name="Idea A")
    idea_b = _insert_idea(conn, name="Idea B")
    idea_c = _insert_idea(conn, name="Idea C")

    # First active outreach is allowed.
    _insert_prospect(conn, idea_a, org_id, person_id=person_id, state="INVITE_SENT")

    # A second active outreach for the same person in a different idea is blocked.
    with pytest.raises(sqlite3.IntegrityError):
        _insert_prospect(conn, idea_b, org_id, person_id=person_id, state="INVITE_SENT")

    # A non-active prospect for the same person in another idea is allowed.
    _insert_prospect(conn, idea_c, org_id, person_id=person_id, state="DISCOVERED")
