"""Domain-level tests for the full connection state machine and acceptance gate.

Verifies the complete 15-state transition table (every permitted transition is
accepted and every forbidden transition — including leaving a terminal state —
is rejected), plus the pure ``can_enter_post_acceptance`` predicate.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain.connection_state import (
    ACCEPTANCE_METHODS,
    ALL_STATES,
    ALLOWED_TRANSITIONS,
    ATTACHABLE_STATES,
    TERMINAL_STATES,
    InvalidTransition,
    assert_attachable_state,
    assert_transition_allowed,
    can_enter_post_acceptance,
)

ORDERED_STATES = sorted(ALL_STATES)


def _pairs():
    pairs = []
    for from_state in ORDERED_STATES:
        for to_state in ORDERED_STATES:
            pairs.append((from_state, to_state))
    return pairs


def _permitted(from_state, to_state):
    return to_state in ALLOWED_TRANSITIONS.get(from_state, frozenset())


@pytest.mark.parametrize("from_state,to_state", _pairs())
def test_transition_table(from_state, to_state):
    if _permitted(from_state, to_state):
        assert_transition_allowed(from_state, to_state)  # does not raise
    else:
        with pytest.raises(InvalidTransition):
            assert_transition_allowed(from_state, to_state)


def test_terminal_states_have_no_outgoing_edges():
    for terminal in TERMINAL_STATES:
        assert ALLOWED_TRANSITIONS.get(terminal, frozenset()) == frozenset()


def _outreach(note="Hello", accepted_at="2026-01-01T00:00:00+00:00",
              accepted_by="user", acceptance_method="manual"):
    return {
        "note": note,
        "accepted_at": accepted_at,
        "accepted_by": accepted_by,
        "acceptance_method": acceptance_method,
    }


def test_gate_true_for_valid_invite_sent():
    assert can_enter_post_acceptance("INVITE_SENT", _outreach()) is True


@pytest.mark.parametrize("state", sorted(ALL_STATES - {"INVITE_SENT"}))
def test_gate_false_unless_invite_sent(state):
    assert can_enter_post_acceptance(state, _outreach()) is False


def test_gate_false_for_none_outreach():
    assert can_enter_post_acceptance("INVITE_SENT", None) is False


@pytest.mark.parametrize("note", ["", "   ", None])
def test_gate_false_for_empty_or_whitespace_note(note):
    assert can_enter_post_acceptance("INVITE_SENT", _outreach(note=note)) is False


@pytest.mark.parametrize("field", ["accepted_at", "accepted_by", "acceptance_method"])
def test_gate_false_when_acceptance_field_missing(field):
    outreach = _outreach()
    outreach[field] = ""
    assert can_enter_post_acceptance("INVITE_SENT", outreach) is False


def test_gate_false_when_blocked():
    assert can_enter_post_acceptance("INVITE_SENT", _outreach(), blocked=True) is False


@pytest.mark.parametrize("method", ["reply-observation", "AI-inferred", "garbage-value"])
def test_gate_false_for_non_verification_method(method):
    assert can_enter_post_acceptance("INVITE_SENT", _outreach(acceptance_method=method)) is False


def test_attachable_states_allow_pre_outreach():
    for state in ("DISCOVERED", "QUALIFIED", "INVITE_READY", "INVITE_SENT", "REVIEW_REQUIRED"):
        assert_attachable_state(state)  # does not raise


def test_attachable_states_reject_post_acceptance_and_terminal():
    forbidden = ALL_STATES - ATTACHABLE_STATES
    for state in sorted(forbidden):
        with pytest.raises(InvalidTransition):
            assert_attachable_state(state)


def test_acceptance_methods_require_explicit_verification():
    # ADR-001: acceptance is never inferred from a reply.
    assert "reply-observation" not in ACCEPTANCE_METHODS
    assert all("reply" not in m for m in ACCEPTANCE_METHODS)
    assert set(ACCEPTANCE_METHODS) == {"manual", "profile-review"}
