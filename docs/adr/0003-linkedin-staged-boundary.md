# ADR-003 — LinkedIn Staged Boundary

**Status:** Accepted
**Date:** 2026-12-04

## Context

ADR-001 recorded a hard manual boundary: the application must never perform any
automated LinkedIn action. LinkedIn Daily Run (spec #17) changes how the product
operates LinkedIn — the operator wants conversations read, replies drafted, and
approved messages executed through a browser agent — so the recorded decision
must match the new plan without weakening the safety constraints that motivated
ADR-001.

LinkedIn's user agreement restricts unofficial automation, including read-only
browsing, so platform authorization stays a separate question from technical
success. The boundary is therefore staged: capability is earned stage by stage,
and the forbidden list below never relaxes.

References:
- https://www.linkedin.com/legal/user-agreement
- https://www.linkedin.com/help/linkedin/answer/a563153
- https://www.linkedin.com/help/linkedin/answer/a551527
- https://www.linkedin.com/help/billing/answer/a1341387/
- https://www.linkedin.com/help/linkedin/answer/a1339364

## Decision

LinkedIn access follows a **staged boundary**. Each stage is entered only by an
explicit operator decision, and no stage may be skipped.

1. **Mock** — the whole Daily Run cycle (reads, reply drafting, approval,
   sends, delivery verification) is proven end-to-end on a local mock. No real
   LinkedIn session, cookie, invitation, or message is touched.
2. **Real LinkedIn, read-only** — opened only by a separate explicit go
   decision after the mock passes its gate. Reads only; no writes of any kind.
3. **Human-approved writes** — the system may execute a write (e.g. sending a
   staged message) only after the operator has reviewed and approved that
   specific action. Every send is verified by reading the conversation back in
   the same run; an unverified send is marked uncertain and never retried
   automatically.
4. **Gated unattended execution** — permitted only after the Phase-A checklist
   passes, a read-only stretch runs clean (zero uncertain sends, zero stop
   triggers), read-back verification proves out, and the operator signs off
   separately. Even then, only pre-approved action types.

### Forbidden at every stage

These are absolute; no stage, including a future unattended one, relaxes them:

- **No stealth** — no anti-detection disguise, no impersonation of manual use
  to avoid detection.
- **No CAPTCHA bypass** — a CAPTCHA or identity check is a hard stop: log the
  phase and reason, notify the operator, never solve or route around it.
- **No evasion or restriction circumvention** — no proxy rotation, no working
  around account-restriction warnings, rate limits, or platform limits of any
  kind. Platform problems halt the run; they are never engineered around.
- **No unattended writes yet** — writes exist only as human-approved actions
  (stage 3). Unattended writes are gated (stage 4) and remain forbidden until
  that gate passes on evidence and a separate sign-off.

Everything else ADR-001 prohibited remains prohibited unless this ADR says
otherwise: no unauthorized or unofficial LinkedIn API access, no programmatic
cookie/session extraction (sessions are established by manual login), no
scraping of profiles, no claiming any rate or action is "guaranteed safe", and
no treating a third-party vendor's offer as authorization.

### One person attaches to exactly one Idea

A person may be attached to exactly one Idea. Attaching the same person to a
second Idea is rejected and goes to explicit review; it never happens silently.

**Motivating scenario (farming vs. logistics).** The operator runs two ideas in
parallel — a farming-supply idea and a logistics idea — and the same prospect
engages with both topics in one conversation. If that person could attach to
both Ideas at once, their conversation would be drafted against both Playbooks,
their feedback would be extracted as evidence for both validation efforts, and
a message written for one Idea's discovery goals could be sent inside a
conversation that belongs to the other. Conversations, evidence, and messaging
for a person therefore belong to one Idea, so validation results are never
split across unrelated efforts.

## Consequences

- The Daily Run work (spec #17) proceeds under stage 1 (mock) first; real
  LinkedIn access requires its own explicit go decision and starts read-only.
- ADR-001's acceptance gate for post-acceptance messaging, its data-provenance
  rules, and its API-feasibility findings remain in force; only its absolute
  "never automate" rule is replaced by this staged boundary.
- The forbidden list is testable as hard stops in the run logic: any CAPTCHA,
  forced logout, restriction warning, or cap reached logs phase/reason/time and
  stops the run.
- Autonomy (stage 4) is earned by evidence — a passing Phase-A checklist, a
  clean read-only stretch, proven verification, and a separate operator
  sign-off — never assumed.

## Supersedes

ADR-001 (`0001-linkedin-manual-boundary.md`, LinkedIn Manual Boundary,
2026-11-20): its rule that the application must never perform any automated
LinkedIn action is replaced by the staged boundary above. Its acceptance gate,
data-provenance rules, and LinkedIn API feasibility findings are not superseded.
