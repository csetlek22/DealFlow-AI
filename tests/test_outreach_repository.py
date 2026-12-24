"""Repository-level tests for the outreach campaign (T3).

Deterministic SQL behaviour:
- ``get_or_create`` is idempotent (no duplicate campaign per prospect).
- ``set_note`` writes the note, derived ``char_count``, and language.
- A sent campaign is frozen: ``set_note`` becomes a no-op after ``mark_sent``.
- ``mark_sent`` is idempotent (re-recording does not overwrite ``sent_at``).
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from services import identity_service, idea_service
from storage.db import connect
from storage.repositories import outreach as outreach_repo


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _make_prospect(conn, state="INVITE_READY"):
    idea_id = idea_service.create_idea(conn, name="Idea")
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(
        conn, name="Jane Doe", organization_id=org.id
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state=state,
    )
    return result["id"]


def test_get_or_create_is_idempotent(conn):
    prospect_id = _make_prospect(conn)

    first, created = outreach_repo.get_or_create(conn, prospect_id)
    second, created_again = outreach_repo.get_or_create(conn, prospect_id)

    assert created is True
    assert created_again is False
    assert first["id"] == second["id"]

    count = conn.execute("SELECT COUNT(*) FROM outreach").fetchone()[0]
    assert count == 1


def test_set_note_writes_note_char_count_and_language(conn):
    prospect_id = _make_prospect(conn)
    outreach_repo.get_or_create(conn, prospect_id)

    rows = outreach_repo.set_note(conn, prospect_id, "Merhaba", "tr")
    assert rows == 1

    row = outreach_repo.find_by_prospect(conn, prospect_id)
    assert row["note"] == "Merhaba"
    assert row["char_count"] == len("Merhaba")
    assert row["language"] == "tr"


def test_set_note_is_frozen_after_sent(conn):
    prospect_id = _make_prospect(conn)
    outreach_repo.get_or_create(conn, prospect_id)
    outreach_repo.set_note(conn, prospect_id, "Original", "en")
    outreach_repo.mark_sent(conn, prospect_id, sent_by="user")

    rows = outreach_repo.set_note(conn, prospect_id, "Overwritten", "tr")
    assert rows == 0

    row = outreach_repo.find_by_prospect(conn, prospect_id)
    assert row["note"] == "Original"
    assert row["language"] == "en"


def test_mark_sent_is_idempotent(conn):
    prospect_id = _make_prospect(conn)
    outreach_repo.get_or_create(conn, prospect_id)

    first = outreach_repo.mark_sent(conn, prospect_id, sent_by="alice")
    second = outreach_repo.mark_sent(conn, prospect_id, sent_by="bob")

    assert first == 1
    assert second == 0

    row = outreach_repo.find_by_prospect(conn, prospect_id)
    assert row["sent_at"] is not None
    assert row["sent_by"] == "alice"  # first recording is preserved


def test_list_queue_joins_prospect_context(conn):
    prospect_id = _make_prospect(conn)
    outreach_repo.get_or_create(conn, prospect_id)
    outreach_repo.set_note(conn, prospect_id, "Hello Jane", "en")

    rows = outreach_repo.list_queue(conn)
    assert len(rows) == 1
    assert rows[0]["prospect_id"] == prospect_id
    assert rows[0]["person_name"] == "Jane Doe"
    assert rows[0]["organization_name"] == "Acme"
    assert rows[0]["idea_name"] == "Idea"
    assert rows[0]["note"] == "Hello Jane"
