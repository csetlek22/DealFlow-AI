"""Tests for proactive routing of already-connected people (T8).

An imported/added person who is already connected on LinkedIn must not be
queued a fresh invitation. The prospect is routed to ``REVIEW_REQUIRED`` with a
reason, from both the LinkedIn export import and the manual attach entry point.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from services import idea_service, identity_service, import_service
from storage.db import connect

LINKEDIN_EXPORT = (
    "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
    "John,Doe,https://linkedin.com/in/john,,Acme Corp,CTO,01 Jan 2024\n"
    "Ada,Lovelace,https://linkedin.com/in/ada,,Beta LLC,Engineer,02 Feb 2024\n"
)


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _setup(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(
        conn, name="Jane", organization_id=org.id
    )
    return idea_id, org.id, person_id


def _prospect(conn, idea_id, person_id):
    return conn.execute(
        "SELECT state, review_reason FROM prospects "
        "WHERE idea_id = ? AND person_id = ?",
        (idea_id, person_id),
    ).fetchone()


def test_attach_existing_connection_routes_to_review(conn):
    idea_id, org_id, person_id = _setup(conn)

    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org_id,
        person_id=person_id,
        state="DISCOVERED",
        existing_connection=True,
    )

    assert result["review_required"] is True
    row = _prospect(conn, idea_id, person_id)
    assert row["state"] == "REVIEW_REQUIRED"
    assert row["review_reason"] == "existing_connection"

    audits = conn.execute(
        "SELECT * FROM audit_events WHERE action = 'prospect_review_routed'"
    ).fetchall()
    assert len(audits) == 1
    assert audits[0]["entity_id"] == result["id"]


def test_existing_connection_never_queues_invitation(conn):
    idea_id, org_id, person_id = _setup(conn)

    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org_id,
        person_id=person_id,
        state="INVITE_READY",
        existing_connection=True,
    )

    assert result["review_required"] is True
    row = _prospect(conn, idea_id, person_id)
    assert row["state"] == "REVIEW_REQUIRED"


def test_attach_without_flag_keeps_requested_state(conn):
    idea_id, org_id, person_id = _setup(conn)

    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org_id,
        person_id=person_id,
        state="DISCOVERED",
    )

    assert result["review_required"] is False
    row = _prospect(conn, idea_id, person_id)
    assert row["state"] == "DISCOVERED"
    assert row["review_reason"] is None


def test_linkedin_import_routes_every_contact_to_review(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")

    report = import_service.import_linkedin_connections(
        conn, LINKEDIN_EXPORT, idea_id=idea_id
    )

    assert report["created"] == 2
    assert all(row["review_required"] for row in report["rows"])

    rows = conn.execute(
        "SELECT state, review_reason FROM prospects"
    ).fetchall()
    assert len(rows) == 2
    assert {r["state"] for r in rows} == {"REVIEW_REQUIRED"}
    assert {r["review_reason"] for r in rows} == {"existing_connection"}


def test_csv_can_mark_existing_connections(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")
    csv_text = (
        "Company,Person,Domain,Connected\n"
        "Acme Corp,Jane Doe,acme.com,true\n"
    )

    report = import_service.import_csv(conn, csv_text, idea_id=idea_id)

    assert report["rows"][0]["review_required"] is True
    row = conn.execute("SELECT state, review_reason FROM prospects").fetchone()
    assert row["state"] == "REVIEW_REQUIRED"
    assert row["review_reason"] == "existing_connection"
