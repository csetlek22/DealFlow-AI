# Connection State Machine

The lifecycle of an idea–prospect relationship. Deterministic, explicit, testable.
Enforced in `domain/connection_state.py` (pure) and applied by
`services/connection_service.py` (gate, acceptance, message-ready, and terminal
transitions) and `services/conversation_service.py` (message-driven transitions:
outbound delivery and inbound reply, T5).

## States

| State | Meaning |
| --- | --- |
| `DISCOVERED` | Organization found/entered, not yet qualified. |
| `QUALIFIED` | Passed the playbook's qualification; no decision-maker chosen yet. |
| `INVITE_READY` | Decision-maker identified; invitation note drafted, not sent. |
| `INVITE_SENT` | Human recorded sending a non-empty invitation. |
| `ACCEPTED_VERIFIED` | Human verified acceptance (who/when/method recorded). |
| `MESSAGE_READY` | Cleared the gate; a first message draft may be generated. |
| `AWAITING_REPLY` | Outbound message recorded delivered; awaiting response. |
| `DISCOVERY_ACTIVE` | Back-and-forth discovery conversation underway. |
| `MEETING_REQUESTED` | A meeting/call/pilot was requested. |
| `QUALIFIED_OPPORTUNITY` | Strong buying signals; a genuine sales opportunity. |
| `CLOSED` | Terminal success (won/lost/not-a-fit after conversation). |
| `DECLINED` | Invitation or request declined. |
| `OPTED_OUT` | Contact asked to stop. |
| `DISCONNECTED` | Connection removed. |
| `REVIEW_REQUIRED` | Existing connection with no recorded personalized-invitation workflow. |

## Transition table

Allowed transitions (source → targets). Any transition not listed is illegal and
raises `InvalidTransition`.

```
DISCOVERED          → QUALIFIED, DISCONNECTED
QUALIFIED           → INVITE_READY, DISCONNECTED, DECLINED
INVITE_READY        → INVITE_SENT, DISCONNECTED, DECLINED
INVITE_SENT         → ACCEPTED_VERIFIED, DECLINED, OPTED_OUT, DISCONNECTED
ACCEPTED_VERIFIED   → MESSAGE_READY, DISCONNECTED, OPTED_OUT
MESSAGE_READY       → AWAITING_REPLY, DISCONNECTED, OPTED_OUT
AWAITING_REPLY      → DISCOVERY_ACTIVE, MESSAGE_READY, DISCONNECTED, OPTED_OUT
DISCOVERY_ACTIVE    → MEETING_REQUESTED, QUALIFIED_OPPORTUNITY, CLOSED, AWAITING_REPLY, DISCONNECTED, OPTED_OUT
MEETING_REQUESTED   → QUALIFIED_OPPORTUNITY, CLOSED, DISCONNECTED, OPTED_OUT
QUALIFIED_OPPORTUNITY → CLOSED, DISCONNECTED, OPTED_OUT
CLOSED              → (terminal)
DECLINED            → (terminal)
OPTED_OUT           → (terminal)
DISCONNECTED        → (terminal)
REVIEW_REQUIRED     → QUALIFIED, DISCONNECTED, OPTED_OUT   # after a human records the missing invite
```

## The acceptance gate

`can_enter_post_acceptance(p)` returns true **iff** all of:

1. `p.state == INVITE_SENT`
2. invitation `note` is non-empty (whitespace-trimmed)
3. `accepted_at`, `accepted_by`, `acceptance_method` are all set
4. contact is not blocked/opted-out/disconnected/archived

Only then does `record_acceptance(...)` advance to `ACCEPTED_VERIFIED`. A reply
(event with `direction=inbound`) while in `INVITE_SENT` does **not** change state.

## Gate invariants (must always hold)

- **I1**: No transition into `MESSAGE_READY` (or beyond) unless
  `can_enter_post_acceptance` was true at the moment of transition.
- **I2**: `INVITE_SENT` requires `note` non-empty and `sent_at`/`sent_by` set.
- **I3**: `ACCEPTED_VERIFIED` requires `accepted_at`/`accepted_by`/`acceptance_method`.
- **I4**: A prospect without a recorded personalized invitation can never reach
  `ACCEPTED_VERIFIED` from a fresh state; existing connections must start in
  `REVIEW_REQUIRED`.
- **I5**: Once `OPTED_OUT`/`DISCONNECTED`/`DECLINED`/`CLOSED`, no further
  follow-up tasks can be created (terminal states are sticky).
- **I6**: A person may have at most one prospect in a *non-terminal outreach*
  state across all ideas (cross-idea outreach uniqueness, below).

## Do Not Contact (DNC)

A **person-level** flag (migration `0003_person_dnc.sql`) that spans every idea
and persists across restarts. It is stored on the shared `people` row as
`do_not_contact` (with `dnc_reason`, `dnc_at`, `dnc_actor`).

- **Set by** two things only:
  - `OPTED_OUT` — when a prospect is marked opted-out, the person is also flagged
    DNC (opt-out is a person-level "stop contacting me").
  - an explicit `block_person` (reason `blocked`).
- **Never set by** `DECLINED`, `DISCONNECTED`, or `CLOSED` — those stay
  idea-scoped and leave the person reachable for a new campaign elsewhere.
- **Blocks** (raises `DoNotContactError`): new invitation preparation
  (`save_note`), invitation-send confirmation (`record_invitation_sent`),
  outreach activation (`attach_person_to_idea` in an active state),
  acceptance recording, and post-acceptance message preparation
  (`mark_message_ready`).
- **Does not block** pre-outreach research: `mark_qualified` and recording an
  inbound `record_reply` remain allowed (DNC is about outreach, not evidence or
  qualification).
- **Enforcement** is transactional in the service layer, with an audit event on
  every DNC change. The flag is forward-only in T4 — there is no reversal.
- **Identity limitation**: DNC keys on `people.id` and therefore inherits the
  existing deterministic person dedup (LinkedIn URL, else `name|org`). A
  re-import under a genuinely different identity key can create a new `people`
  row and is **not** detectable today; that residual ambiguity is tracked in T8
  (#14), not claimed to be covered.

## Cross-idea outreach uniqueness

A person may belong to multiple ideas, but must **not** have two simultaneously
active outreach conversations. "Active" means the prospect's state is a
non-terminal outreach/messaging state:

```
INVITE_READY, INVITE_SENT, ACCEPTED_VERIFIED, MESSAGE_READY, AWAITING_REPLY,
DISCOVERY_ACTIVE, MEETING_REQUESTED, QUALIFIED_OPPORTUNITY
```

Pre-outreach states (`DISCOVERED`, `QUALIFIED`, `REVIEW_REQUIRED`) and terminal
states (`CLOSED`, `DECLINED`, `OPTED_OUT`, `DISCONNECTED`) do **not** count as
active, so a person waiting in `REVIEW_REQUIRED` does not block, and once a
campaign reaches a terminal state the person is free for a new campaign in
another idea.

Enforcement is transactional and hard — never a UI warning:

- The `prospects` table carries a partial `UNIQUE` index
  (`idx_one_active_outreach_per_person`) on `person_id` restricted to the active
  states above, so the database rejects a second active prospect for the same
  person.
- The service layer, inside the same transaction, checks for an existing active
  outreach and raises `ConcurrentOutreachViolation` (carrying the conflicting
  idea/prospect) before any write, so the user gets a clear error rather than a
  bare constraint failure.

## Edge cases & error behavior

- **Reply before acceptance**: inbound event recorded; state stays `INVITE_SENT`;
  the UI shows "reply received, but not yet accepted" — no messaging unlock.
- **Acceptance without invitation**: `record_acceptance` on a `DISCOVERED`/
  `QUALIFIED`/`INVITE_READY` prospect raises `GateViolation`; the contact is routed
  to `REVIEW_REQUIRED`.
- **Existing connection**: imported/entered with no invitation record → auto
  `REVIEW_REQUIRED`, with `review_reason` set.
- **Empty note at send**: `record_invitation_sent` with empty note raises
  `GateViolation`.
- **Unverified acceptance (no method)**: raises `GateViolation`.
- **Duplicate record_acceptance**: idempotent if already `ACCEPTED_VERIFIED`;
  otherwise validates the gate.

## Audit requirements

Every state transition writes an `audit_event` with `{old_state, new_state, actor,
method, timestamp}`. Acceptance specifically records `accepted_by`, `accepted_at`,
`acceptance_method`.

## Testable acceptance criteria

- A prospect without a sent invitation note cannot enter post-acceptance messaging.
- A pending (`INVITE_SENT`) invitation cannot enter messaging until acceptance.
- A reply before acceptance does not unlock messaging.
- Acceptance without a documented personalized invitation does not auto-unlock.
- Verified acceptance with a valid invitation unlocks `MESSAGE_READY`.
- Even an accepted contact cannot trigger an automated send (no send API exists;
  a test asserts the service layer exposes only draft/copy/record).
- Opt-out/disconnect stop all follow-up task creation.
- A person with an active outreach in one idea cannot start a second active
  outreach in another idea (raises `ConcurrentOutreachViolation`); after the
  first reaches a terminal state, a new campaign is allowed.
