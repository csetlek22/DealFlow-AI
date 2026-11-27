"""Tests for organization and person repository upsert/dedup semantics."""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from storage.db import connect
from storage.repositories.organizations import (
    find_by_domain,
    list_names_and_domains,
    upsert_organization,
)
from storage.repositories.people import find_by_dedup_key, upsert_person


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def test_upsert_organization_dedups_by_domain(conn):
    org_id, created = upsert_organization(conn, name="Acme Corp", domain="acme.com")
    assert created is True

    same_id, created_again = upsert_organization(
        conn, name="Acme (renamed)", domain="acme.com"
    )
    assert created_again is False
    assert same_id == org_id

    # The display name is preserved from the first insert (no merge/overwrite).
    row = find_by_domain(conn, "acme.com")
    assert row["name"] == "Acme Corp"


def test_upsert_organization_domainless_name_match_routes_to_review(conn):
    first_id, created = upsert_organization(conn, name="  Acme, Inc.  ")
    assert created is True

    # A domain-less exact-name match is ambiguous: a new organization is created
    # and flagged for review, never silently merged (issue #8).
    second_id, created_again = upsert_organization(conn, name="acme inc")
    assert created_again is True
    assert second_id != first_id

    reviews = conn.execute(
        "SELECT organization_id, candidate_id, reason, status FROM dedup_reviews"
    ).fetchall()
    assert len(reviews) == 1
    assert reviews[0]["organization_id"] == second_id
    assert reviews[0]["candidate_id"] == first_id
    assert reviews[0]["reason"] == "name_without_domain"
    assert reviews[0]["status"] == "pending"


def test_list_names_and_domains(conn):
    upsert_organization(conn, name="Acme Corp", domain="acme.com")
    upsert_organization(conn, name="Globex")  # no domain

    names, domains = list_names_and_domains(conn)
    assert names == {"Acme Corp", "Globex"}
    assert domains == {"acme.com"}


def test_upsert_person_dedups_by_linkedin(conn):
    person_id, created = upsert_person(
        conn,
        name="Jane Doe",
        linkedin_url="https://linkedin.com/in/jane",
    )
    assert created is True

    same_id, created_again = upsert_person(
        conn,
        name="Jane Q. Doe",
        linkedin_url="https://linkedin.com/in/jane",
    )
    assert created_again is False
    assert same_id == person_id


def test_upsert_person_dedups_by_name_and_org(conn):
    org1, _ = upsert_organization(conn, name="Org One")
    org2, _ = upsert_organization(conn, name="Org Two")

    person_id, created = upsert_person(conn, name="Jane", organization_id=org1)
    assert created is True

    same_id, created_again = upsert_person(conn, name=" jane ", organization_id=org1)
    assert created_again is False
    assert same_id == person_id

    # A different organization yields a distinct person.
    other_id, other_created = upsert_person(conn, name="Jane", organization_id=org2)
    assert other_created is True
    assert other_id != person_id

    # Dedup key is materialized correctly.
    assert find_by_dedup_key(conn, f"name:jane|org:{org1}")["id"] == person_id
