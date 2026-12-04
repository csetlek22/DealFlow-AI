# Product Requirements Document — AI Customer Discovery OS

## 1. Overview

Evolve DealFlow AI from a single-shot B2B lead-sourcing pipeline into a
single-user **AI Customer Discovery OS**: a workspace for validating multiple B2B
startup ideas in parallel, discovering and qualifying prospects, running a
**human-supervised** LinkedIn outreach workflow, and extracting structured
evidence from conversations.

This is a **customer-discovery product**, not a bulk-messaging bot. The system
advances LinkedIn automation only through the staged boundary (ADR-003): mock
first, then real LinkedIn read-only, then human-approved writes, then gated
unattended execution — generating copy, staging writes, and recording what the
human approves.

## 2. Problem

A solo founder validating several B2B ideas at once must, per idea:

- define an ICP and hypotheses,
- find and qualify companies and decision-makers,
- send personalized LinkedIn connection requests,
- converse to extract evidence,
- and compare ideas on real evidence.

Today these are scattered across search, a spreadsheet/CRM, and manual note-taking.
The existing DealFlow AI automates only the top of the funnel (discover → qualify →
email draft), with no idea/playbook model, no outreach state machine, no
conversation/evidence capture, and no cross-idea validation view.

## 3. Goals

1. Manage multiple idea workspaces with versioned, configurable playbooks.
2. Discover and qualify companies and decision-makers from permitted sources.
3. Generate personalized LinkedIn connection-request notes (Turkish + English).
4. Operate a manual LinkedIn outreach workflow with a strict acceptance gate.
5. Generate context-aware first messages and follow-up questions (manual send).
6. Analyze responses and extract structured, provenance-preserving evidence.
7. Maintain a central, deduplicated, local-first CRM (SQLite).
8. Track campaign progress and discovery quality with honest denominators.
9. Compare ideas using real evidence — no fabricated probabilities.
10. Reconstruct the day's queue from local SQLite in a user-initiated daily Run
    (future goal; not an implemented LinkedIn automation).

## 4. Non-goals

- No LinkedIn stealth, CAPTCHA bypass, or restriction/limit evasion — at any
  stage (ADR-003). No unattended LinkedIn writes until the stage-4 gate passes.
- No automated email blast; email sending (legacy) is kept but not a focus.
- No multi-user, team, or permission system (single local user).
- No market-size estimates, statistical-significance claims, or success-probability
  numbers.
- No Sales Navigator / Recruiter automation.

## 5. Persona

A single operator (the founder) working locally, who:

- runs a personal LinkedIn Premium account (not Sales Navigator),
- wants a daily research workflow (fast, clear next actions),
- values honesty of evidence over inflated scores.

## 6. Product modules

### A. Idea Management
Create, edit, archive, and compare ideas. An idea owns hypotheses + playbook; it
references shared organizations/people via associations.

### B. Prospect Research
Reuse the existing discovery → qualification → research pipeline. Add manual entry,
CSV import, legitimate enrichment only, evidence-based fit scoring, source URL +
retrieval timestamp, duplicate detection, and review queues for uncertain matches.

### C. Outreach Workbench
Queue of prospects with: prospect, idea, personalization rationale, invitation-note
draft, editable final, character count, copy action, manual "invitation sent"
confirmation, state, and next human action. No bulk send.

### D. Connection State Machine
Explicit, testable states with strict gates (see
`docs/specs/CONNECTION_STATE_MACHINE.md`).

### E. Conversation Copilot
LangGraph agent that reads conversation + playbook, extracts evidence, identifies
gaps, chooses the next question, and drafts one concise editable message. Never
sends. Deterministic rules for state transitions and permissions; LLM only drafts.

### F. Evidence-Based CRM
Local SQLite (`dealflow.db`) is the system of record for organizations, people,
idea–prospect associations, outreach state, conversation events, drafts, extracted
problems, workflow volume, existing solutions, reported impact, decision-maker role,
budget/WTP signals, evidence source, confidence, tasks, and audit events. The schema
and knowledge-graph representation are documented in
`docs/architecture/DATA_MODEL.md`. Notion is a possible future sync target, not a
runtime dependency; existing Notion data is migrated read-only and preserved.

### G. Validation Dashboard
Per idea: researched prospects, invitations recorded sent, verified accepted,
conversations started, response counts/rates (with denominators), completed
discovery conversations, pain-point frequencies, reported costs, buying signals,
meetings/pilot interest, unanswered hypotheses, evidence quality, sample size.

## 7. UX

Seven Streamlit pages: **Overview, Ideas, Prospects, Outreach Queue, Conversations,
Validation Insights, Settings / Imports.** Clean, daily-workflow oriented, concise
copy, clear next actions. Preserve the existing app's strongest flows (editable
draft, human approval).

## 8. LinkedIn safety (summary)

Full rules in `docs/adr/0003-linkedin-staged-boundary.md` (supersedes
`docs/adr/0001-linkedin-manual-boundary.md`). In short: LinkedIn access follows
four ordered stages — mock, then real read-only, then human-approved writes,
then gated unattended — with no stealth, CAPTCHA bypass, or evasion at any
stage; the initial invitation note is the only pre-acceptance action; a contact
enters post-acceptance messaging only after a recorded, non-empty personalized
invitation and manually-verified acceptance.

## 9. Success criteria

- All 14 acceptance scenarios (see `docs/specs/ACCEPTANCE_CRITERIA.md`) pass.
- A founder can run 7 parallel idea workspaces without cross-idea data leakage.
- The strict acceptance gate is enforced in the service layer, not only the UI.
- No evidence is presented without provenance + class + confidence.
- Existing DealFlow AI email-sourcing flow still runs.

## 10. Decisions (resolved / open)

**Approved decisions (2026-11-20):**

- Preserve existing Gmail/SMTP email functionality; do not use email in the new
  LinkedIn workflow; avoid email refactoring.
- DeepSeek is the sole runtime LLM provider. Gemini dependencies and the
  `GOOGLE_API_KEY` requirement have been removed (see architecture §5).
- LinkedIn connection-status/conversation sync is a product requirement, but no
  officially authorized API exists for a standard Premium account (see ADR-001 and
  architecture §9). Do not implement a LinkedIn connector until approved.
  Superseded in part by ADR-003 (2026-12-04): LinkedIn access proceeds only
  through the staged boundary — mock, then real read-only, then human-approved
  writes, then gated unattended.
- Repository names (local and remote) unchanged.

**Approved decisions (2026-11-26):**

- **Local-first storage (SQLite) is the system of record** — see ADR-002 and
  `docs/architecture/DATA_MODEL.md`. This **supersedes** the 2026-11-20 "Notion is
  the primary CRM system of record" decision. SQLite `dealflow.db` holds all
  application data; `state.db` holds only LangGraph checkpoints. Notion is a
  possible future sync target, not a runtime dependency; existing Notion data is
  migrated read-only and preserved.
- Knowledge graph is expressed relationally (foreign keys + typed evidence); no
  graph database unless a concrete requirement appears.
- **Minimal forward-only migration runner** (`schema_migrations`, stdlib
  `sqlite3` only) over Alembic — see `docs/architecture/MIGRATIONS.md`.
- **Cross-idea outreach uniqueness**: one person may belong to multiple ideas,
  but must not have two simultaneously active outreach conversations. Sequential
  campaigns for different ideas remain possible. The rule is enforced
  transactionally — a partial `UNIQUE` index (`idx_one_active_outreach_per_person`)
  plus a service-layer check that raises `ConcurrentOutreachViolation` — never
  merely a UI warning. See `docs/specs/CONNECTION_STATE_MACHINE.md`.

**Unresolved decisions (require approval):**

- LinkedIn sync alternative selection (manual copy/CSV import vs. Sales Navigator
  CRM Sync vs. Compliance API).
