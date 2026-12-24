"""Deterministic tests for the PlaybookConfig schema.

A playbook is configuration data, not validated business logic: every field is
optional with a safe default, but the schema still rejects clearly malformed
input (a bad language code, a list where a string belongs, etc.).
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from pydantic import ValidationError

from schemas import PlaybookConfig


def test_playbook_config_defaults():
    cfg = PlaybookConfig()
    assert cfg.target_industries == []
    assert cfg.job_titles == []
    assert cfg.company_size == ""
    assert cfg.geography == ""
    assert cfg.problem_hypothesis == ""
    assert cfg.language == "en"
    assert cfg.disqualification_criteria == []


def test_playbook_config_accepts_seed_shape():
    cfg = PlaybookConfig.model_validate(
        {
            "target_industries": ["industrial distributors"],
            "job_titles": ["sales managers"],
            "problem_hypothesis": "manual RFQ processing",
        }
    )
    assert cfg.target_industries == ["industrial distributors"]
    assert cfg.job_titles == ["sales managers"]
    assert cfg.problem_hypothesis == "manual RFQ processing"


def test_playbook_config_rejects_unknown_language():
    with pytest.raises(ValidationError):
        PlaybookConfig.model_validate({"language": "fr"})


def test_playbook_config_rejects_wrong_list_type():
    with pytest.raises(ValidationError):
        PlaybookConfig.model_validate({"target_industries": "not-a-list"})


def test_playbook_config_rejects_unknown_field():
    with pytest.raises(ValidationError):
        PlaybookConfig.model_validate({"target_industies": ["logistics"]})


def test_playbook_config_invitation_note_max_chars_default():
    assert PlaybookConfig().invitation_note_max_chars == 200


def test_playbook_config_invitation_note_max_chars_custom():
    cfg = PlaybookConfig.model_validate({"invitation_note_max_chars": 150})
    assert cfg.invitation_note_max_chars == 150


def test_playbook_config_rejects_nonpositive_invitation_note_max_chars():
    with pytest.raises(ValidationError):
        PlaybookConfig.model_validate({"invitation_note_max_chars": 0})


def test_playbook_config_accepts_invitation_note_max_chars_at_200():
    cfg = PlaybookConfig.model_validate({"invitation_note_max_chars": 200})
    assert cfg.invitation_note_max_chars == 200


def test_playbook_config_rejects_invitation_note_max_chars_over_200():
    with pytest.raises(ValidationError):
        PlaybookConfig.model_validate({"invitation_note_max_chars": 201})
