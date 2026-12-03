"""Tests for CSV / LinkedIn-export import into the shared identity graph (T8).

Covers:
- A CSV row creates an organization, person, and prospect through the shared
  identity/dedup flow.
- Re-importing the same CSV is idempotent (scenario 13): no duplicate orgs,
  people, or prospects.
- Unsupported columns are ignored and reported, never guessed.
- Per-row validation failures are reported with a reason and write nothing.
- LinkedIn Connections export parsing (static snapshot, not live sync) feeds
  the same pipeline and marks every contact as an existing connection.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from services import idea_service, identity_service, import_service
from storage.db import connect


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _idea(conn, name="Idea"):
    return idea_service.create_idea(conn, name=name)


BASIC_CSV = (
    "Company,Person,Title,LinkedIn,Email,Domain\n"
    "Acme Corp,Jane Doe,CTO,https://linkedin.com/in/jane,"
    "jane@acme.com,acme.com\n"
)


def _count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


# --- behavior #1: idempotent CSV import ---


def test_import_csv_creates_org_person_and_prospect(conn):
    idea_id = _idea(conn)

    report = import_service.import_csv(conn, BASIC_CSV, idea_id=idea_id)

    assert report["seen"] == 1
    assert report["created"] == 1
    assert report["errors"] == 0
    assert report["unsupported_columns"] == []

    orgs = identity_service.list_organizations(conn)
    assert [o["name"] for o in orgs] == ["Acme Corp"]
    assert [o["domain"] for o in orgs] == ["acme.com"]

    people = identity_service.list_people(conn)
    assert [p["name"] for p in people] == ["Jane Doe"]
    assert people[0]["email"] == "jane@acme.com"

    prospects = conn.execute("SELECT * FROM prospects").fetchall()
    assert len(prospects) == 1
    assert prospects[0]["idea_id"] == idea_id
    assert prospects[0]["organization_id"] == orgs[0]["id"]
    assert prospects[0]["person_id"] == people[0]["id"]
    assert prospects[0]["state"] == "DISCOVERED"

    row = report["rows"][0]
    assert row["status"] == "created"
    assert row["prospect_id"] == prospects[0]["id"]


def test_import_csv_reimport_creates_no_duplicates(conn):
    idea_id = _idea(conn)

    first = import_service.import_csv(conn, BASIC_CSV, idea_id=idea_id)
    second = import_service.import_csv(conn, BASIC_CSV, idea_id=idea_id)

    assert first["created"] == 1
    assert second["created"] == 0
    assert second["matched"] == 1

    assert _count(conn, "organizations") == 1
    assert _count(conn, "people") == 1
    assert _count(conn, "prospects") == 1


def test_import_csv_reports_unsupported_columns_without_crashing(conn):
    idea_id = _idea(conn)
    csv_text = (
        "Company,Person,Domain,Favorite Color,Profit Margin\n"
        "Acme Corp,Jane Doe,acme.com,blue,42\n"
    )

    report = import_service.import_csv(conn, csv_text, idea_id=idea_id)

    assert report["unsupported_columns"] == ["Favorite Color", "Profit Margin"]
    assert report["created"] == 1
    assert report["errors"] == 0
    assert _count(conn, "prospects") == 1


def test_import_csv_skips_rows_with_missing_organization(conn):
    idea_id = _idea(conn)
    csv_text = (
        "Company,Person,Domain\n"
        ",Jane Doe,acme.com\n"
    )

    report = import_service.import_csv(conn, csv_text, idea_id=idea_id)

    assert report["created"] == 0
    assert report["skipped"] == 1
    assert report["rows"][0]["reason"] == "missing_organization"
    assert _count(conn, "organizations") == 0
    assert _count(conn, "people") == 0
    assert _count(conn, "prospects") == 0


def test_import_csv_reports_invalid_state_as_error_and_writes_nothing(conn):
    idea_id = _idea(conn)
    csv_text = (
        "Company,Person,Domain,State\n"
        "Acme Corp,Jane Doe,acme.com,NOPE\n"
    )

    report = import_service.import_csv(conn, csv_text, idea_id=idea_id)

    assert report["errors"] == 1
    assert report["created"] == 0
    assert "invalid" in report["rows"][0]["reason"].lower()
    assert _count(conn, "organizations") == 0
    assert _count(conn, "people") == 0
    assert _count(conn, "prospects") == 0


def test_import_csv_requires_a_resolvable_idea(conn):
    csv_text = BASIC_CSV

    report = import_service.import_csv(conn, csv_text)

    assert report["skipped"] == 1
    assert report["rows"][0]["reason"] == "no_idea"
    assert _count(conn, "prospects") == 0
