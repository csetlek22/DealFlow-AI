"""Tests for importing a LinkedIn Connections export (T8).

The export is parsed as a **static snapshot** — no scraping, no live sync, no
network. Parsed contacts feed the same identity/dedup pipeline as a generic
CSV, so re-importing the same export creates no duplicates.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from integrations.linkedin_import import parse_connections_csv
from services import idea_service, identity_service, import_service
from storage.db import connect

LINKEDIN_CSV = (
    'Notes:\n'
    '"When exporting your connection data, you may notice that some of the '
    'fields are missing."\n'
    '\n'
    'First Name,Last Name,URL,Email Address,Company,Position,Connected On\n'
    '\n'
    'John,Doe,https://www.linkedin.com/in/john-doe/,john@acme.com,'
    '"Acme, Inc.",CTO,01 Jan 2024\n'
    'Ada,Lovelace,https://linkedin.com/in/ada,,\"Beta LLC\",Engineer,'
    '02 Feb 2024\n'
)


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_parse_connections_csv_skips_export_preamble():
    contacts = parse_connections_csv(LINKEDIN_CSV)

    assert contacts == [
        {
            "first_name": "John",
            "last_name": "Doe",
            "url": "https://www.linkedin.com/in/john-doe/",
            "email": "john@acme.com",
            "company": "Acme, Inc.",
            "position": "CTO",
            "connected_on": "01 Jan 2024",
        },
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "url": "https://linkedin.com/in/ada",
            "email": "",
            "company": "Beta LLC",
            "position": "Engineer",
            "connected_on": "02 Feb 2024",
        },
    ]


def test_import_linkedin_connections_creates_entities(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")

    report = import_service.import_linkedin_connections(
        conn, LINKEDIN_CSV, idea_id=idea_id
    )

    assert report["seen"] == 2
    assert report["created"] == 2
    assert report["errors"] == 0
    assert _count(conn, "organizations") == 2
    assert _count(conn, "people") == 2
    assert _count(conn, "prospects") == 2

    people = {p["name"] for p in identity_service.list_people(conn)}
    assert people == {"John Doe", "Ada Lovelace"}


def test_import_linkedin_connections_is_idempotent(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")

    first = import_service.import_linkedin_connections(
        conn, LINKEDIN_CSV, idea_id=idea_id
    )
    second = import_service.import_linkedin_connections(
        conn, LINKEDIN_CSV, idea_id=idea_id
    )

    assert first["created"] == 2
    assert second["created"] == 0
    assert second["matched"] == 2
    assert _count(conn, "organizations") == 2
    assert _count(conn, "people") == 2
    assert _count(conn, "prospects") == 2
