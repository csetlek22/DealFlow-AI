"""Connection-state invariants (T2/T3 slice; T4 extends with the full table).

T2 enforces the cross-idea outreach uniqueness rule (I6). T3 enforces the
``DISCOVERED -> QUALIFIED -> INVITE_READY -> INVITE_SENT`` slice of the approved
transition table (``docs/specs/CONNECTION_STATE_MACHINE.md``), so a prospect can
never skip qualification on the way to an invitation. The full machine (the
post-acceptance states and the ``connection_service`` mutator) is implemented in
T4.
"""

# Non-terminal outreach/messaging states count as "active outreach" (I6).
ACTIVE_OUTREACH_STATES = frozenset(
    {
        "INVITE_READY",
        "INVITE_SENT",
        "ACCEPTED_VERIFIED",
        "MESSAGE_READY",
        "AWAITING_REPLY",
        "DISCOVERY_ACTIVE",
        "MEETING_REQUESTED",
        "QUALIFIED_OPPORTUNITY",
    }
)


class ConcurrentOutreachViolation(Exception):
    """Raised when attaching a person would create a second active outreach.

    Enforced transactionally in the service layer (with the partial UNIQUE index
    ``idx_one_active_outreach_per_person`` as the database backstop) — never a
    bare SQLite constraint error surfaced to the user.
    """


class GateViolation(Exception):
    """Raised when a state mutation violates the acceptance-gate invariants.

    T3 uses it for the invitation-send gate (invariant I2: a non-empty note is
    required before "invitation sent" can be recorded). T4 extends it to the
    full acceptance gate.
    """


# The subset of the approved transition table (CONNECTION_STATE_MACHINE.md) that
# T3 owns. T4 adds the post-acceptance states and the connection_service mutator.
ALLOWED_TRANSITIONS = {
    "DISCOVERED": frozenset({"QUALIFIED"}),
    "QUALIFIED": frozenset({"INVITE_READY"}),
    "INVITE_READY": frozenset({"INVITE_SENT"}),
    "INVITE_SENT": frozenset(),  # T4 owns post-acceptance transitions
    "REVIEW_REQUIRED": frozenset({"QUALIFIED"}),  # human records the missing invite
}


class InvalidTransition(Exception):
    """Raised when a connection-state change is not in the allowed table."""


class UnresolvedReviewError(Exception):
    """Raised when an action is blocked by an unresolved dedup review."""


def assert_transition_allowed(from_state, to_state):
    """Raise ``InvalidTransition`` unless ``from_state -> to_state`` is allowed."""
    if to_state not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
        raise InvalidTransition(
            f"Cannot transition from {from_state!r} to {to_state!r}."
        )
