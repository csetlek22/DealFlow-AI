"""Tests for DNC follow-up during import (T8).

An incoming row must honor an existing Do Not Contact flag even when the row's
identity only hints at the person (email). Email is a hint, never authoritative:
a non-DNC email match must not silently merge unrelated people.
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


def _count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def _existing_person(conn, *, name, domain, email=None, linkedin=None):
    org = identity_service.add_organization(conn, name=domain.split(".")[0], domain=domain)
    person_id, _ = identity_service.add_person(
        conn,
        name=name,
        organization_id=org.id,
        email=email,
        linkedin_url=linkedin,
    )
    return org.id, person_id


def test_import_skips_row_matched_to_dnc_by_email(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")
    _, dnc_id = _existing_person(
        conn, name="Jane Doe", domain="acme.com", email="jane@acme.com"
    )
    identity_service.block_person(conn, person_id=dnc_id)

    csv_text = (
        "Company,Person,Domain,Email\n"
        "Other Corp,J. Doe,other.com,jane@acme.com\n"
    )

    report = import_service.import_csv(conn, csv_text, idea_id=idea_id)

    assert report["skipped"] == 1
    assert report["rows"][0]["reason"] == "do_not_contact"
    assert report["created"] == 0
    # Nothing was written for the DNC row.
    assert _count(conn, "organizations") == 1
    assert _count(conn, "people") == 1
    assert _count(conn, "prospects") == 0


def test_import_skips_row_matched_to_dnc_by_linkedin(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")
    _, dnc_id = _existing_person(
        conn,
        name="Jane Doe",
        domain="acme.com",
        linkedin="https://linkedin.com/in/jane",
    )
    identity_service.block_person(conn, person_id=dnc_id)

    csv_text = (
        "Company,Person,Domain,LinkedIn\n"
        "Other Corp,Janet D,other.com,https://www.linkedin.com/in/jane/\n"
    )

    report = import_service.import_csv(conn, csv_text, idea_id=idea_id)

    assert report["skipped"] == 1
    assert report["rows"][0]["reason"] == "do_not_contact"
    assert _count(conn, "people") == 1
    assert _count(conn, "prospects") == 0


def test_email_of_non_dnc_person_does_not_merge(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")
    org_id, existing_id = _existing_person(
        conn, name="Jane Doe", domain="acme.com", email="shared@acme.com"
    )

    csv_text = (
        "Company,Person,Domain,Email\n"
        "Other Corp,Bob Smith,other.com,shared@acme.com\n"
    )

    report = import_service.import_csv(conn, csv_text, idea_id=idea_id)

    assert report["created"] == 1
    # Email is not authoritative: a second person is created, not merged.
    assert _count(conn, "people") == 2
    assert _count(conn, "prospects") == 1
    prospect = conn.execute("SELECT person_id FROM prospects").fetchone()
    assert prospect["person_id"] != existing_id


def test_ambiguous_dnc_email_never_silently_merges(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")
    _, first = _existing_person(
        conn, name="Jane Doe", domain="acme.com", email="dup@acme.com"
    )
    _, second = _existing_person(
        conn, name="J. Doe", domain="acme-eu.com", email="dup@acme.com"
    )
    identity_service.block_person(conn, person_id=first)
    identity_service.block_person(conn, person_id=second)

    csv_text = (
        "Company,Person,Domain,Email\n"
        "Other Corp,Someone,other.com,dup@acme.com\n"
    )

    report = import_service.import_csv(conn, csv_text, idea_id=idea_id)

    assert report["skipped"] == 1
    assert report["rows"][0]["reason"] == "do_not_contact"
    assert _count(conn, "people") == 2
    assert _count(conn, "prospects") == 0
