"""Connection-state invariants (T2 slice; T4 extends with the full transition table).

Only the cross-idea outreach uniqueness rule (I6) is needed for T2: a person may
have at most one prospect in a non-terminal outreach/messaging state across all
ideas. The full state machine lives in ``docs/specs/CONNECTION_STATE_MACHINE.md``
and is implemented in T4.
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
