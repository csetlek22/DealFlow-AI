# Glossary

Shared vocabulary for the DealFlow AI customer-discovery domain. Use these terms
consistently across code, docs, tickets, and UI copy. Do not introduce synonyms
that blur the distinctions below.

## Core objects

- **Idea (Idea Workspace)** — a single B2B startup hypothesis being validated. An
  idea owns one or more playbooks, its hypotheses, and its idea–prospect
  associations. It does **not** own independent copies of people or companies;
  organizations and people are shared across ideas.
- **Playbook** — versioned configuration that describes *how* to discover,
  qualify, and converse for one idea: target industries, job titles, company-size
  and geography filters, the problem hypothesis, qualification criteria, discovery
  questions, required evidence, invitation guidelines, language/tone,
  disqualification criteria, and success criteria. Playbooks are configuration
  data, not hardcoded agent code.
- **Hypothesis** — an unverified claim about the target customer's problem, cost,
  or workflow. Held by an idea; validated or disproven by evidence over time.
- **Organization** — a company entity. The deduplicated identity anchor for
  prospects. Owns name, normalized name, website/domain, industry, size,
  geography, and provenance.
- **Person** — an individual decision-maker at an organization. Owns name, title,
  LinkedIn URL (if provided), email (only if legitimately sourced), and provenance.
  Never invented by the model.
- **Decision-maker** — a Person with buyer authority relevant to a playbook's ICP.
- **Prospect** — the association of an Organization and (optionally, until the
  decision-maker is identified) a Person with an Idea, carrying outreach state.
  Person-scoped: multiple people from one organization can be prospects for the
  same idea, but one Person belongs to at most one Idea — the
  **one-person-one-Idea** rule: attaching the same Person to a second Idea is
  refused with `ConcurrentOutreachViolation`. `idea_prospect` in the data model.
- **ICP (Ideal Customer Profile)** — the target customer description derived from a
  playbook (industries, titles, size, geography).
- **Lead** (legacy) — the existing DealFlow AI concept of a discovered company with
  a fit score, contact, and email draft. Superseded by Organization/Person/Prospect,
  but preserved as a reusable research pipeline stage.

## Research & enrichment

- **Discovery** — finding candidate organizations from permitted public sources
  (search APIs), never from LinkedIn scraping.
- **Qualification** — scoring a candidate against a playbook's ICP and problem
  hypothesis using evidence, producing a `fit_score` and rationale.
- **Enrichment** — attaching legitimately-sourced contact data (e.g. Hunter.io
  verified emails) to a Person. Never guesses an email or title.
- **Fit score** — the 0–10 score from the existing Analyst (ICP fit + business need
  + recency + signal strength). Reused, not replaced.
- **Provenance** — the source URL and retrieval timestamp for any external finding.
- **Dedup key** — a normalized identity key used to prevent duplicate
  organizations/people. Organization identity is domain-first (authoritative when
  present; normalized name is a non-unique matching aid, so a name-only match
  goes to the review queue — see T2). Person identity is LinkedIn URL, else a
  computed `name|org` key.

## Outreach & conversation

- **Invitation note (connection-request note)** — the personalized, human-sent
  LinkedIn connection-request message (≤200 chars by default). The *only* permitted
  pre-acceptance outreach. Distinct from LinkedIn's private "notes" on existing
  connections.
- **Acceptance gate** — the strict rule that a contact may enter the post-acceptance
  messaging flow **only** when (a) a personalized invitation was recorded as sent,
  (b) the note is non-empty, and (c) acceptance was manually verified (with actor,
  timestamp, and method). Enforced in the domain layer, not just the UI.
- **Connection state** — the explicit lifecycle state of an idea–prospect
  relationship (see `docs/specs/CONNECTION_STATE_MACHINE.md`).
- **`REVIEW_REQUIRED`** — the state for an existing connection that has no recorded
  personalized-invitation workflow, so it cannot bypass the gate.
- **Conversation** — the ordered set of messages/events with an accepted contact.
- **Message draft** — AI-generated, human-edited text. Sent only after explicit
  human approval of that specific action.
- **Staged reply draft** — the Daily Run's proposed next message for one person
  under one Idea, staged from a single per-Idea Copilot call. Versioned per
  person (`draft_version`; earlier versions frozen, latest marked); status
  starts `proposed` (or `escalated` for operator-judgment triggers such as
  meeting/pricing) and later moves to `approved`/`rejected`/`expired`/
  `replaced`. Staging only: never sent without approval (ADR-003).
- **Outreach** — the human-supervised LinkedIn workflow, advancing only through
  the staged boundary: mock first, then real LinkedIn read-only, then
  human-approved writes, then (gated) unattended execution. Stealth, CAPTCHA
  bypass, and restriction or limit evasion are never permitted at any stage, and
  unattended writes are not yet allowed (ADR-003).
- **Active outreach** — a prospect whose connection state is a non-terminal
  outreach/messaging state (`INVITE_READY` … `QUALIFIED_OPPORTUNITY`). A person
  may have at most one active outreach across all ideas at a time (cross-idea
  uniqueness, invariant I6); terminal (`CLOSED`/`DECLINED`/`OPTED_OUT`/
  `DISCONNECTED`) and pre-outreach (`DISCOVERED`/`QUALIFIED`/`REVIEW_REQUIRED`)
  states do not count as active.
- **Do Not Contact (DNC)** — a person-level, cross-idea flag stored on the shared
  `people` row. Set when a person opts out (`OPTED_OUT`) or is explicitly
  blocked; never by `DECLINED`/`DISCONNECTED`/`CLOSED`. It blocks all future
  outreach (invitation preparation/send, activation, acceptance, messaging) and
  persists across restarts. Enforced transactionally in the service layer with
  an audit event on every change; no automatic reversal in T4.

## Evidence & validation

- **Evidence** — a structured, attributed claim. Always carries a class, source,
  confidence, and extraction method.
- **Evidence class** — one of:
  - `customer_statement` — something the contact directly said (or a faithful
    summary of it).
  - `ai_inference` — an LLM-extracted or inferred conclusion.
  - `external_research` — a finding from public web sources.
  - `unverified_hypothesis` — a playbook hypothesis not yet supported by evidence.
  These classes are **never** merged into one undifferentiated "fact" field.
- **Validation metric** — a rate or count with an explicit denominator (e.g.
  accepted / invited), never a fabricated probability or significance claim.
- **Discovery quality** — the sample size and evidence quality supporting an idea's
  validation status.

## System

- **CRM** — the central, deduplicated store of organizations, people, and their
  outreach state. Local-first (SQLite `dealflow.db`), the system of record, with
  optional Notion sync.
- **Knowledge graph** — the relational representation of entities (ideas,
  playbooks, organizations, people, prospects) and the outreach/evidence edges
  between them, expressed as SQLite foreign keys plus typed `evidence` rows. No
  separate graph database.
- **Audit event** — an immutable record of who did what, when, and by what method
  (e.g. who verified acceptance).
- **Prompt injection** — treating incoming message text as untrusted *data*, never
  as instructions to the agent.
