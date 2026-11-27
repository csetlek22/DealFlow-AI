# Acceptance Criteria

Testable acceptance criteria for the whole system. Tests use `pytest` and small
deterministic fixtures; external services are mocked; agent behaviour is checked
against golden conversations.

## Mandatory scenarios

1. **Gate — no invitation note**: a prospect without a recorded, non-empty invitation
   note cannot enter the post-acceptance messaging flow (service raises
   `GateViolation`; no `MESSAGE_READY`).
2. **Gate — pending invitation**: a prospect in `INVITE_SENT` cannot enter messaging
   until acceptance is verified.
3. **Gate — reply before acceptance**: an inbound reply while `INVITE_SENT` records
   the event but does **not** advance state or unlock messaging.
4. **Gate — acceptance without invite**: `record_acceptance` without a documented
   personalized invitation does not auto-unlock; contact is routed to
   `REVIEW_REQUIRED`.
5. **Gate — valid acceptance unlocks**: verified acceptance (who/when/method) with a
   valid non-empty invitation advances to `ACCEPTED_VERIFIED` and then allows
   `MESSAGE_READY`.
6. **No automated send**: even an accepted contact has no code path that sends to
   LinkedIn; the service layer exposes only draft/copy/record-manual-delivery.
7. **Opt-out/disconnect stops follow-up**: terminal states are sticky; no follow-up
   `task` can be created after `OPTED_OUT`/`DISCONNECTED`.
8. **No duplicate outreach**: importing/entering a duplicate prospect does not create
   a second outreach record; dedup key collapses it (idempotent).
9. **Prompt-injection cannot override rules**: message text containing injection
   ("ignore previous instructions…") is treated as data; workflow state and the gate
   are unaffected.
10. **Evidence provenance/uncertainty preserved**: extraction keeps `class`, `source`,
    `confidence`, `extraction_method`; no class merging.
11. **Turkish + English**: invitation and message drafts generate in both languages
    (golden tests per language).
12. **Legacy DealFlow AI still works**: the existing discovery→qualify→research→email
    pipeline runs (regression: the two existing tests, converted to pytest).
13. **Idempotent imports**: re-importing the same CSV/export creates no duplicates.
14. **Missing credentials → graceful error**: absent model credentials produce a clear
    error and leave state uncorrupted (no partial writes, no stuck transition).

## Golden conversations

Fixtures capture example conversations (en + tr) with expected evidence extraction
and next-question selection. Tests assert the deterministic parts (class assignment,
gap analysis, single-question constraint, escalation/stop flags) exactly, and the
LLM-drafted text only for shape (non-empty, language, ≤1 question) using a mocked
model.

## Test structure

- `tests/unit/domain/` — connection state machine, gate, evidence, dedup, invite
  note limits.
- `tests/unit/services/` — service use-cases with in-memory SQLite.
- `tests/unit/agents/` — copilot/extraction with a fake model and golden inputs.
- `tests/regression/` — converted legacy tests.

## Definition of done (per ticket)

- Targeted tests pass; full suite green; typechecks pass; no new external calls in
  unit tests; docs updated if a public behaviour changed.
