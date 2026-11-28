"""Domain-level tests for the T3 connection-state transition table.

Verifies the ``DISCOVERED -> QUALIFIED -> INVITE_READY -> INVITE_SENT`` slice of
the approved state machine: every permitted transition is accepted and every
forbidden transition (skipping qualification, escaping an unresolved identity
review, or regressing from a terminal state) is rejected.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain.connection_state import (
    InvalidTransition,
    assert_transition_allowed,
)

ALL_STATES = ["DISCOVERED", "QUALIFIED", "INVITE_READY", "INVITE_SENT", "REVIEW_REQUIRED"]

PERMITTED = [
    ("DISCOVERED", "QUALIFIED"),
    ("QUALIFIED", "INVITE_READY"),
    ("INVITE_READY", "INVITE_SENT"),
    ("REVIEW_REQUIRED", "QUALIFIED"),
]


@pytest.mark.parametrize("from_state,to_state", PERMITTED)
def test_permitted_transition_is_allowed(from_state, to_state):
    assert_transition_allowed(from_state, to_state)  # does not raise


@pytest.mark.parametrize("from_state", ALL_STATES)
@pytest.mark.parametrize("to_state", ALL_STATES)
def test_all_other_transitions_are_forbidden(from_state, to_state):
    if (from_state, to_state) in PERMITTED:
        pytest.skip("covered by the permitted-transition test")
    with pytest.raises(InvalidTransition):
        assert_transition_allowed(from_state, to_state)
