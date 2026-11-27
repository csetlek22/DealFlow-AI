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
