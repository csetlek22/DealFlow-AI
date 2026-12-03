"""Tests for user-initiated data export and deletion (T8).

Deletion must honor the schema's FK rules (CASCADE / SET NULL / RESTRICT),
write an audit event, and report a *blocked* deletion instead of silently
violating a constraint. Export is user-initiated and auditable.
"""

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from services import data_service, idea_service, identity_service
from storage.db import connect


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _make_prospect(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(
        conn, name="Jane", organization_id=org.id
    )
    result = identity_service.attach_person_to_idea(
        conn, idea_id=idea_id, organization_id=org.id, person_id=person_id
    )
    return idea_id, org.id, person_id, result["id"]


def _add_children(conn, prospect_id):
    conn.execute(
        "INSERT INTO outreach (id, prospect_id, created_at, updated_at) "
        "VALUES ('o1', ?, 't', 't')",
        (prospect_id,),
    )
    conn.execute(
        "INSERT INTO message_drafts (id, prospect_id, content, created_at, updated_at) "
        "VALUES ('d1', ?, 'hi', 't', 't')",
        (prospect_id,),
    )
    conn.execute(
        "INSERT INTO tasks (id, prospect_id, type, created_at) "
        "VALUES ('t1', ?, 'follow_up', 't')",
        (prospect_id,),
    )
    conn.commit()


def _count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_export_json_contains_all_tables_and_is_audited(conn):
    _make_prospect(conn)

    payload = data_service.export_data(conn, fmt="json")

    data = json.loads(payload)
    assert data["exported_at"]
    assert [row["name"] for row in data["tables"]["organizations"]] == ["Acme"]
    assert len(data["tables"]["prospects"]) == 1
    assert "audit_events" in data["tables"]

    audits = conn.execute(
        "SELECT action FROM audit_events WHERE action = 'data_exported'"
    ).fetchall()
    assert len(audits) == 1


def test_export_csv_returns_per_table_csv(conn):
    _make_prospect(conn)

    tables = data_service.export_data(conn, fmt="csv")

    assert "organizations" in tables
    header = tables["organizations"].splitlines()[0]
    assert "id" in header and "name" in header and "domain" in header


def test_delete_prospect_cascades_children_and_audits(conn):
    _, _, _, prospect_id = _make_prospect(conn)
    _add_children(conn, prospect_id)

    result = data_service.delete_entity(conn, "prospect", prospect_id)

    assert result["deleted"] is True
    assert _count(conn, "prospects") == 0
    assert _count(conn, "outreach") == 0
    assert _count(conn, "message_drafts") == 0
    assert _count(conn, "tasks") == 0
    audits = conn.execute(
        "SELECT * FROM audit_events WHERE action = 'prospect_deleted'"
    ).fetchall()
    assert len(audits) == 1
    assert audits[0]["entity_id"] == prospect_id


def test_delete_organization_referenced_by_prospect_is_blocked(conn):
    _, org_id, _, _ = _make_prospect(conn)

    result = data_service.delete_entity(conn, "organization", org_id)

    assert result["deleted"] is False
    assert "referenced" in result["blocked_reason"].lower()
    assert _count(conn, "organizations") == 1
    assert _count(conn, "prospects") == 1
    assert _count(conn, "audit_events") >= 0
    deleted_audits = conn.execute(
        "SELECT * FROM audit_events WHERE action = 'organization_deleted'"
    ).fetchall()
    assert deleted_audits == []


def test_delete_person_sets_prospect_person_null(conn):
    _, _, person_id, prospect_id = _make_prospect(conn)

    result = data_service.delete_entity(conn, "person", person_id)

    assert result["deleted"] is True
    assert _count(conn, "people") == 0
    row = conn.execute(
        "SELECT person_id FROM prospects WHERE id = ?", (prospect_id,)
    ).fetchone()
    assert row is not None
    assert row["person_id"] is None
    audits = conn.execute(
        "SELECT * FROM audit_events WHERE action = 'person_deleted'"
    ).fetchall()
    assert len(audits) == 1


def test_delete_idea_cascades_prospects(conn):
    idea_id, org_id, person_id, prospect_id = _make_prospect(conn)
    _add_children(conn, prospect_id)

    result = data_service.delete_entity(conn, "idea", idea_id)

    assert result["deleted"] is True
    assert _count(conn, "ideas") == 0
    assert _count(conn, "prospects") == 0
    assert _count(conn, "outreach") == 0
    # Shared identity survives an idea deletion.
    assert _count(conn, "organizations") == 1
    assert _count(conn, "people") == 1


def test_delete_unknown_entity_reports_not_found(conn):
    result = data_service.delete_entity(conn, "prospect", "does-not-exist")

    assert result["deleted"] is False
    assert result["blocked_reason"] == "not_found"
