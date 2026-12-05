"""Shared service-guard tests (one-person-one-Idea rule + I6 translation)."""

import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain.connection_state import ConcurrentOutreachViolation
from services import guards, idea_service, identity_service
from storage.db import connect


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def test_concurrent_outreach_violation_chains_the_original_integrity_error():
    """The domain error must keep the SQLite error as its cause (``raise ... from``)."""
    original = sqlite3.IntegrityError(guards.ACTIVE_OUTREACH_VIOLATION_MSG)

    with pytest.raises(ConcurrentOutreachViolation) as excinfo:
        guards.raise_concurrent_outreach_if_duplicate(original, "person-1")

    assert excinfo.value.__cause__ is original
    assert "person-1" in str(excinfo.value)


def test_unrelated_integrity_errors_are_left_to_the_caller():
    original = sqlite3.IntegrityError("UNIQUE constraint failed: something_else")

    assert guards.raise_concurrent_outreach_if_duplicate(original, "person-1") is None


def test_person_already_attached_to_another_idea_is_rejected(conn):
    org = identity_service.add_organization(conn, name="Acme", domain="acme.example")
    idea_a = idea_service.create_idea(conn, name="Idea A")
    idea_b = idea_service.create_idea(conn, name="Idea B")
    person_id, _ = identity_service.add_person(
        conn, name="Jane Doe", organization_id=org.id
    )
    identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_a,
        organization_id=org.id,
        person_id=person_id,
        state="INVITE_READY",
    )

    # One person, one Idea: attaching the same person to a second Idea is
    # refused, naming the rule rather than leaking an index error.
    with pytest.raises(ConcurrentOutreachViolation) as excinfo:
        guards.assert_person_not_attached_elsewhere(
            conn, person_id=person_id, idea_id=idea_b
        )

    assert "already attached" in str(excinfo.value)

    # The same Idea is not "elsewhere": attaching there is allowed.
    guards.assert_person_not_attached_elsewhere(
        conn, person_id=person_id, idea_id=idea_a
    )
