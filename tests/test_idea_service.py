"""Service-level tests for idea + playbook persistence (T1).

Covers the acceptance criteria:
- Idea CRUD + archive round-trip (SQLite persistence).
- Playbook versioning: a new version does not mutate the old; both remain
  retrievable.
- The 7 seed playbooks load idempotently and are selectable.
- Validation rejects a malformed playbook with a clear error.
- Every state-changing operation appends an audit event (D3 / #16).
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from schemas import PlaybookConfig
from services import idea_service
from services.idea_service import PlaybookValidationError
from services.seed_data import SEED_PLAYBOOKS
from storage.db import connect


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _audit_rows(conn, action):
    return conn.execute(
        "SELECT * FROM audit_events WHERE action = ? ORDER BY created_at",
        (action,),
    ).fetchall()


# --- ideas ---


def test_create_idea_persists_and_audits(conn):
    idea_id = idea_service.create_idea(conn, name="  Idea One  ", hypothesis=" h ")

    row = idea_service.get_idea(conn, idea_id)
    assert row["name"] == "Idea One"  # trimmed
    assert row["hypothesis"] == "h"
    assert row["status"] == "active"

    audits = _audit_rows(conn, "idea_created")
    assert len(audits) == 1
    assert audits[0]["entity_type"] == "idea"
    assert audits[0]["entity_id"] == idea_id
    assert audits[0]["actor"] == "user"


def test_create_idea_requires_name(conn):
    with pytest.raises(ValueError):
        idea_service.create_idea(conn, name="   ")


def test_list_ideas_excludes_archived_by_default(conn):
    active_id = idea_service.create_idea(conn, name="Active")
    archived_id = idea_service.create_idea(conn, name="Archived")
    idea_service.archive_idea(conn, idea_id=archived_id)

    assert [i["name"] for i in idea_service.list_ideas(conn)] == ["Active"]
    names_all = [
        i["name"] for i in idea_service.list_ideas(conn, include_archived=True)
    ]
    assert set(names_all) == {"Active", "Archived"}


def test_update_idea_changes_fields_and_audits(conn):
    idea_id = idea_service.create_idea(conn, name="Old", hypothesis="h0")

    updated = idea_service.update_idea(
        conn, idea_id=idea_id, name="New", hypothesis="h1"
    )

    assert updated["name"] == "New"
    assert updated["hypothesis"] == "h1"
    assert len(_audit_rows(conn, "idea_updated")) == 1


def test_update_idea_rejects_blank_name(conn):
    idea_id = idea_service.create_idea(conn, name="X")
    with pytest.raises(ValueError):
        idea_service.update_idea(conn, idea_id=idea_id, name="   ")


def test_update_missing_idea_raises(conn):
    with pytest.raises(ValueError):
        idea_service.update_idea(conn, idea_id="missing", name="X")


def test_archive_unarchive_round_trip(conn):
    idea_id = idea_service.create_idea(conn, name="Arch")

    archived = idea_service.archive_idea(conn, idea_id=idea_id)
    assert archived["status"] == "archived"
    assert archived["archived_at"] is not None

    active = idea_service.unarchive_idea(conn, idea_id=idea_id)
    assert active["status"] == "active"
    assert active["archived_at"] is None

    assert len(_audit_rows(conn, "idea_archived")) == 1
    assert len(_audit_rows(conn, "idea_unarchived")) == 1


def test_archive_missing_idea_raises(conn):
    with pytest.raises(ValueError):
        idea_service.archive_idea(conn, idea_id="missing")


# --- playbooks ---


def test_create_playbook_versioning_is_immutable(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")

    first = idea_service.create_playbook(
        conn, idea_id=idea_id, config={"problem_hypothesis": "v1"}
    )
    second = idea_service.create_playbook(
        conn, idea_id=idea_id, config={"problem_hypothesis": "v2"}
    )

    assert first["version"] == 1
    assert second["version"] == 2

    rows = idea_service.list_playbooks(conn, idea_id)
    assert [r["version"] for r in rows] == [1, 2]
    assert (
        PlaybookConfig.model_validate_json(rows[0]["config"]).problem_hypothesis
        == "v1"
    )
    assert (
        PlaybookConfig.model_validate_json(rows[1]["config"]).problem_hypothesis
        == "v2"
    )

    assert idea_service.latest_playbook(conn, idea_id)["version"] == 2


def test_create_playbook_missing_idea_raises(conn):
    with pytest.raises(ValueError):
        idea_service.create_playbook(conn, idea_id="missing", config={})


def test_create_playbook_rejects_malformed_config(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")
    with pytest.raises(PlaybookValidationError):
        idea_service.create_playbook(
            conn, idea_id=idea_id, config={"language": "fr"}
        )


def test_create_playbook_audits(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")
    idea_service.create_playbook(conn, idea_id=idea_id, config={})

    audits = _audit_rows(conn, "playbook_created")
    assert len(audits) == 1
    assert audits[0]["entity_type"] == "playbook"
    assert audits[0]["entity_id"] == idea_service.latest_playbook(conn, idea_id)["id"]


def test_create_playbook_round_trips_full_config(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")
    config = {
        "target_industries": ["logistics", "manufacturing"],
        "job_titles": ["operations manager"],
        "company_size": "20-150",
        "geography": "Turkey",
        "problem_hypothesis": "manual quote preparation",
        "qualification_criteria": ["uses spreadsheets"],
        "discovery_questions": ["How do you price today?"],
        "required_evidence": ["pricing pain"],
        "invitation_guidelines": "be concise",
        "language": "tr",
        "tone": "direct",
        "disqualification_criteria": ["already automated"],
        "success_criteria": ["booked meeting"],
    }

    created = idea_service.create_playbook(conn, idea_id=idea_id, config=config)

    row = idea_service.latest_playbook(conn, idea_id)
    cfg = PlaybookConfig.model_validate_json(row["config"])
    assert created["version"] == 1
    assert cfg.target_industries == ["logistics", "manufacturing"]
    assert cfg.job_titles == ["operations manager"]
    assert cfg.company_size == "20-150"
    assert cfg.geography == "Turkey"
    assert cfg.problem_hypothesis == "manual quote preparation"
    assert cfg.qualification_criteria == ["uses spreadsheets"]
    assert cfg.discovery_questions == ["How do you price today?"]
    assert cfg.required_evidence == ["pricing pain"]
    assert cfg.invitation_guidelines == "be concise"
    assert cfg.language == "tr"
    assert cfg.tone == "direct"
    assert cfg.disqualification_criteria == ["already automated"]
    assert cfg.success_criteria == ["booked meeting"]


def test_edit_playbook_creates_new_version_preserving_old(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")

    idea_service.create_playbook(
        conn, idea_id=idea_id, config={"problem_hypothesis": "v1", "language": "en"}
    )
    idea_service.create_playbook(
        conn,
        idea_id=idea_id,
        config={"problem_hypothesis": "v2", "language": "tr", "tone": "direct"},
    )

    rows = idea_service.list_playbooks(conn, idea_id)
    assert [r["version"] for r in rows] == [1, 2]

    v1 = PlaybookConfig.model_validate_json(rows[0]["config"])
    v2 = PlaybookConfig.model_validate_json(rows[1]["config"])
    assert v1.problem_hypothesis == "v1"
    assert v1.language == "en"
    assert v2.problem_hypothesis == "v2"
    assert v2.language == "tr"
    assert v2.tone == "direct"


# --- seeding ---


def test_seed_ideas_creates_seven_and_is_idempotent(conn):
    first = idea_service.seed_ideas(conn)
    assert first == {"created": 7, "total": 7}

    ideas = idea_service.list_ideas(conn)
    assert {i["name"] for i in ideas} == {s["name"] for s in SEED_PLAYBOOKS}

    for idea in ideas:
        rows = idea_service.list_playbooks(conn, idea["id"])
        assert [r["version"] for r in rows] == [1]

    second = idea_service.seed_ideas(conn)
    assert second == {"created": 0, "total": 7}
    assert len(idea_service.list_ideas(conn)) == 7


def test_seed_ideas_audits_each_create(conn):
    idea_service.seed_ideas(conn)
    assert len(_audit_rows(conn, "idea_created")) == 7
    assert len(_audit_rows(conn, "playbook_created")) == 7
