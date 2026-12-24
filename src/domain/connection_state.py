"""Connection-state invariants and the strict acceptance gate (T2–T5).

The full 15-state machine and the acceptance gate live here as pure,
deterministic rules with no I/O. ``services/connection_service.py`` owns the
gate, acceptance, readiness, and terminal transitions;
``services/conversation_service.py`` owns the message-driven transitions
(outbound delivery and inbound reply, T5); ``services/outreach_service.py`` and
``services/identity_service.py`` apply the pre-outreach slice (T2/T3). Every
mutator validates through this module's transition table.

States and transitions are defined in
``docs/specs/CONNECTION_STATE_MACHINE.md``.
"""

# Canonical state names.
DISCOVERED = "DISCOVERED"
QUALIFIED = "QUALIFIED"
INVITE_READY = "INVITE_READY"
INVITE_SENT = "INVITE_SENT"
ACCEPTED_VERIFIED = "ACCEPTED_VERIFIED"
MESSAGE_READY = "MESSAGE_READY"
AWAITING_REPLY = "AWAITING_REPLY"
DISCOVERY_ACTIVE = "DISCOVERY_ACTIVE"
MEETING_REQUESTED = "MEETING_REQUESTED"
QUALIFIED_OPPORTUNITY = "QUALIFIED_OPPORTUNITY"
CLOSED = "CLOSED"
DECLINED = "DECLINED"
OPTED_OUT = "OPTED_OUT"
DISCONNECTED = "DISCONNECTED"
REVIEW_REQUIRED = "REVIEW_REQUIRED"

ALL_STATES = frozenset(
    {
        DISCOVERED,
        QUALIFIED,
        INVITE_READY,
        INVITE_SENT,
        ACCEPTED_VERIFIED,
        MESSAGE_READY,
        AWAITING_REPLY,
        DISCOVERY_ACTIVE,
        MEETING_REQUESTED,
        QUALIFIED_OPPORTUNITY,
        CLOSED,
        DECLINED,
        OPTED_OUT,
        DISCONNECTED,
        REVIEW_REQUIRED,
    }
)

# Terminal states are sticky: no transition may leave them (I5).
TERMINAL_STATES = frozenset({CLOSED, DECLINED, OPTED_OUT, DISCONNECTED})

# Non-terminal outreach/messaging states count as "active outreach" (I6).
ACTIVE_OUTREACH_STATES = frozenset(
    {
        INVITE_READY,
        INVITE_SENT,
        ACCEPTED_VERIFIED,
        MESSAGE_READY,
        AWAITING_REPLY,
        DISCOVERY_ACTIVE,
        MEETING_REQUESTED,
        QUALIFIED_OPPORTUNITY,
    }
)

# States the identity/outreach entry points may create a prospect in. Everything
# else (post-acceptance and terminal states) is reachable only through
# ``connection_service``, which enforces the acceptance gate (invariant I4).
ATTACHABLE_STATES = frozenset(
    {DISCOVERED, QUALIFIED, INVITE_READY, INVITE_SENT, REVIEW_REQUIRED}
)

# Post-acceptance messaging states: a contact has cleared the acceptance gate
# and a conversation may be recorded (T5). These are the states the conversation
# UI lists. Derived from the active-outreach set minus the pre-acceptance
# invitation states, so the two definitions cannot drift apart.
POST_ACCEPTANCE_STATES = ACTIVE_OUTREACH_STATES - frozenset({INVITE_READY, INVITE_SENT})

# Acceptance methods a human may record. ADR-001: acceptance is never inferred
# from a reply, so no reply-derived method is offered — each is an explicit,
# human-verified confirmation.
ACCEPTANCE_METHODS = ("manual", "profile-review")

# Full transition table (CONNECTION_STATE_MACHINE.md). Any transition not listed
# raises ``InvalidTransition``; terminal states have no outgoing edges.
ALLOWED_TRANSITIONS = {
    DISCOVERED: frozenset({QUALIFIED, DISCONNECTED}),
    QUALIFIED: frozenset({INVITE_READY, DISCONNECTED, DECLINED}),
    INVITE_READY: frozenset({INVITE_SENT, DISCONNECTED, DECLINED}),
    INVITE_SENT: frozenset({ACCEPTED_VERIFIED, DECLINED, OPTED_OUT, DISCONNECTED}),
    ACCEPTED_VERIFIED: frozenset({MESSAGE_READY, DISCONNECTED, OPTED_OUT}),
    MESSAGE_READY: frozenset({AWAITING_REPLY, DISCONNECTED, OPTED_OUT}),
    AWAITING_REPLY: frozenset(
        {DISCOVERY_ACTIVE, MESSAGE_READY, DISCONNECTED, OPTED_OUT}
    ),
    DISCOVERY_ACTIVE: frozenset(
        {
            MEETING_REQUESTED,
            QUALIFIED_OPPORTUNITY,
            CLOSED,
            AWAITING_REPLY,
            DISCONNECTED,
            OPTED_OUT,
        }
    ),
    MEETING_REQUESTED: frozenset(
        {QUALIFIED_OPPORTUNITY, CLOSED, DISCONNECTED, OPTED_OUT}
    ),
    QUALIFIED_OPPORTUNITY: frozenset({CLOSED, DISCONNECTED, OPTED_OUT}),
    CLOSED: frozenset(),
    DECLINED: frozenset(),
    OPTED_OUT: frozenset(),
    DISCONNECTED: frozenset(),
    REVIEW_REQUIRED: frozenset({QUALIFIED, DISCONNECTED, OPTED_OUT}),
}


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


class InvalidTransition(Exception):
    """Raised when a connection-state change is not in the allowed table."""


class UnresolvedReviewError(Exception):
    """Raised when an action is blocked by an unresolved dedup review."""


class DoNotContactError(Exception):
    """Raised when an outreach action is blocked by a person's global DNC flag.

    DNC is person-scoped and spans every idea: an ``OPTED_OUT`` prospect or an
    explicit ``block_person`` marks the shared ``people`` row, and every
    outreach activation/send/acceptance/message action on that person is then
    refused. ``DECLINED``/``DISCONNECTED``/``CLOSED`` do **not** set DNC.
    """


# Person-level DNC reasons. ADR-001/D3: DNC is a human decision, never inferred.
DNC_REASON_OPTED_OUT = "opted_out"
DNC_REASON_BLOCKED = "blocked"
DNC_REASONS = (DNC_REASON_OPTED_OUT, DNC_REASON_BLOCKED)


def is_person_dnc(person):
    """Return ``True`` when a person row carries an active do-not-contact flag.

    ``person`` may be a ``sqlite3.Row`` (supports ``[]``) or a plain mapping; a
    missing/``NULL`` flag is treated as "not DNC".
    """
    if person is None:
        return False
    try:
        return bool(person["do_not_contact"])
    except (KeyError, IndexError, TypeError):
        return False


def assert_transition_allowed(from_state, to_state):
    """Raise ``InvalidTransition`` unless ``from_state -> to_state`` is allowed."""
    if to_state not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
        raise InvalidTransition(
            f"Cannot transition from {from_state!r} to {to_state!r}."
        )


def can_record_outbound(state):
    """Return ``True`` when an outbound message may be recorded from ``state``.

    Outbound delivery is the ``MESSAGE_READY``/``DISCOVERY_ACTIVE`` →
    ``AWAITING_REPLY`` transition in the approved table (T5). Used by the UI to
    decide whether to show the outbound record form; the service still enforces
    the transition with ``assert_transition_allowed``.
    """
    return AWAITING_REPLY in ALLOWED_TRANSITIONS.get(state, frozenset())


def assert_attachable_state(state):
    """Raise ``InvalidTransition`` unless a prospect may be created in ``state``.

    Post-acceptance and terminal states are only reachable through
    ``connection_service`` (the acceptance gate), never through the
    identity/outreach entry points (invariant I4).
    """
    if state not in ATTACHABLE_STATES:
        raise InvalidTransition(
            f"Cannot attach a person in state {state!r}; post-acceptance and "
            "terminal states require the acceptance gate."
        )


def _non_empty(value):
    """Return ``True`` when ``value`` has at least one non-whitespace character."""
    return bool((value or "").strip())


def can_enter_post_acceptance(state, outreach, *, blocked=False):
    """Return ``True`` iff the acceptance gate opens (invariant I1).

    The gate is true iff all of:

    1. ``state == INVITE_SENT``
    2. the invitation ``note`` is non-empty (whitespace-trimmed)
    3. ``accepted_at``/``accepted_by`` are set and ``acceptance_method`` is one of
       ``ACCEPTANCE_METHODS`` (an explicit, human-verified method — never a reply
       or AI inference, ADR-001)
    4. the contact is not blocked/opted-out/disconnected/archived

    ``outreach`` is the outreach row (or an in-memory candidate) carrying
    ``note`` and the three acceptance fields; ``blocked`` is ``True`` when the
    service has determined the contact or idea is blocked/archived. Conditions
    1 and 4 together mean a terminal state can never pass.
    """
    if blocked or state != INVITE_SENT:
        return False
    if outreach is None:
        return False
    if not _non_empty(outreach["note"]):
        return False
    if not (
        _non_empty(outreach["accepted_at"])
        and _non_empty(outreach["accepted_by"])
        and outreach["acceptance_method"] in ACCEPTANCE_METHODS
    ):
        return False
    return True
