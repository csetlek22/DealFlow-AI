# Implementation Tickets

Vertical slices (tracer bullets) in dependency order. Each ticket is a complete,
demoable slice through schema → service → UI → tests. Blocking edges are listed
per ticket. Tickets are materialized as GitHub issues (see
`docs/agents/issue-tracker.md`) only after the proposed structure is approved;
never duplicated. Apply the `ready-for-agent` triage label when a ticket is
ready for an agent.

## Design decisions (approved) and remaining blocker

- **System of record:** local-first SQLite (`dealflow.db`) is the system of
  record (ADR-002); `state.db` holds only LangGraph checkpoints. The schema and
  knowledge-graph representation are documented in
  `docs/architecture/DATA_MODEL.md`; the forward-only migration runner spec is in
  `docs/architecture/MIGRATIONS.md` (approved). T1–T8 build against that schema.
  The prospect model is **person-scoped** (`idea_id`, `person_id`) so multiple
  people per organization per idea and one person across ideas are both
  supported.
- **Cross-idea outreach uniqueness:** one person may belong to multiple ideas,
  but must not have two simultaneously active outreach conversations. The schema
  enforces this with the partial `UNIQUE` index
  `idx_one_active_outreach_per_person` (TB), and the service layer raises
  `ConcurrentOutreachViolation` transactionally (T2/T4). Sequential campaigns in
  different ideas remain possible.
- **LinkedIn sync:** no officially authorized API exists for a standard Premium
  account (ADR-001). T8's LinkedIn-export import is user-initiated parsing only;
  no live connector may be built without approval. Superseded in part by
  ADR-003: live access proceeds only through the staged boundary (mock → real
  read-only → human-approved writes → gated unattended).

## T0 — Baseline repair and test harness ✅ (complete)

- **User-visible outcome:** `pytest` runs green in a fresh environment; the app
  imports without missing dependencies.
- **Files/modules affected:** `pyproject.toml`, `requirements.txt`, `tests/`
  (convert `test_notion_dedup.py`, `test_rewrite_sync.py` to pytest), add
  pytest config, `src/config.py` (minimal).
- **Definition of done:** full test suite green; `langgraph` declared; README
  test command updated.

## TA — DeepSeek-only provider migration (sole LLM) ✅ (complete)

- **User-visible outcome:** DeepSeek is the only configured LLM; `GOOGLE_API_KEY`
  is no longer required; existing workflows still pass tests.
- **Files/modules affected:** `src/config.py` (`get_chat_model()` factory),
  `src/orchestrator.py` (use the factory, drop Gemini), `pyproject.toml` /
  `requirements.txt` / `uv.lock`, `.env_example`, `tests/test_config.py`,
  `tests/test_notion_dedup.py`.
- **Definition of done:** DeepSeek is the sole runtime provider; Gemini deps and
  the `GOOGLE_API_KEY` requirement removed; specs reflect DeepSeek-only.

## TB — Local SQLite storage layer + Notion read-only migration

- **User-visible outcome:** `dealflow.db` exists with the full schema
  (`docs/architecture/DATA_MODEL.md`), migrations run forward-only and
  transactionally (see `docs/architecture/MIGRATIONS.md`), backups run before
  migrations, and existing Notion CRM data is imported once (read-only) so no
  prior lead is lost.
- **Files/modules affected:** `src/storage/db.py` (connection + `PRAGMA
  foreign_keys`), `src/storage/migrations/` + `migrations_runner.py`,
  `src/storage/repositories/`, `src/services/import_service.py`,
  `src/integrations/notion.py` (read path). Retarget
  `orchestrator.get_existing_crm_companies` and `orchestrator.crm_node` to
  SQLite; make `NOTION_TOKEN` / `NOTION_DATABASE_ID` optional.
- **Dependencies:** T0, TA (complete).
- **Acceptance tests:** schema applied idempotently; `foreign_keys` on; person-
  scoped prospect key (`idx_prospect_person` / `idx_prospect_org`) allows many
  people per org per idea and one person across ideas while rejecting a duplicate
  org-level row; org `domain` partial `UNIQUE` rejects duplicate domains;
  `idx_one_active_outreach_per_person` rejects a second active (non-terminal)
  prospect for the same person while allowing a new campaign once the first is
  terminal; a failing migration rolls back to the previous version; Notion import
  is idempotent; app imports and runs with no `NOTION_*` env; existing CRM data
  preserved in SQLite and never deleted from Notion.
- **Definition of done:** SQLite is the system of record; Notion is an optional
  import source; no data is deleted from Notion; migrations are safe, forward-
  only, and testable.

## T1 — Idea + playbook persistence and configuration

- **User-visible outcome:** create/edit/archive ideas, each with a versioned
  playbook; the 7 seed playbooks (Industrial Quote OS … Vertical Lead-to-Revenue OS)
  ship as configuration data.
- **Files/modules affected:** `src/storage/repositories/idea_repo.py` (builds on
  TB), `src/schemas.py` (`PlaybookConfig`), `src/services/idea_service.py`,
  `src/ui/ideas.py`.
- **Dependencies:** TB.
- **Acceptance tests:** CRUD + archive round-trip; playbook versioning (new version
  does not mutate old); seed data loads; validation rejects malformed playbook.
- **Definition of done:** ideas + playbooks persist across restarts; 7 playbooks
  selectable; versioning tested.

## T2 — Shared prospect/company identity and deduplication

- **User-visible outcome:** organizations and people are shared across ideas;
  entering/importing a duplicate does not create a second record; uncertain matches
  land in a review queue.
- **Files/modules affected:** `src/domain/dedup.py`, `src/storage/repositories/`
  (org/person), `src/services/` (identity), `src/ui/prospects.py` (manual entry +
  review queue).
- **Dependencies:** TB.
- **Acceptance tests:** domain match is authoritative (hard dedup); an exact-
  normalized name with no domain, or with a conflicting domain, goes to the
  review queue rather than auto-merging; person dedup by LinkedIn URL; idempotent
  re-entry; review-queue flag for uncertain matches (scenarios 8, 13); attaching
  a person who already has an active outreach in another idea raises
  `ConcurrentOutreachViolation` (cross-idea rule).
- **Definition of done:** no duplicate organization/person for the same identity;
  review queue rendered.

## T3 — Personalized invitation-note generation and manual queue

- **User-visible outcome:** the Outreach Queue shows prospect, idea, rationale,
  editable invitation-note draft (≤200 chars, en+tr), character count, copy action,
  and a manual "invitation sent" confirmation.
- **Files/modules affected:** `src/domain/invite_note.py`, `src/agents/` (note
  generator + prompts), `src/services/outreach_service.py`, `src/ui/outreach_queue.py`,
  `src/ui/components.py`.
- **Dependencies:** T1, T2.
- **Acceptance tests:** note ≤200 chars; bilingual output; non-empty required before
  "sent"; copy action; manual send records `sent_at`/`sent_by` (scenario 11; gate
  invariant I2).
- **Definition of done:** full invite flow works end-to-end; no bulk-send exists.

## T4 — Strict connection acceptance gate

- **User-visible outcome:** a prospect can only be marked accepted by recording who,
  when, and how; the gate is enforced in the service layer; existing connections
  without a recorded invite go to `REVIEW_REQUIRED`.
- **Files/modules affected:** `src/domain/connection_state.py` (state machine +
  gate), `src/services/connection_service.py`, `src/ui/outreach_queue.py` +
  `conversations.py` (acceptance UI), `src/storage/` (invitation, audit).
- **Dependencies:** T3.
- **Acceptance tests:** all gate scenarios 1–7; audit event written on every
  transition; `REVIEW_REQUIRED` routing; invariant I6 (one active outreach per
  person across ideas) holds under test.
- **Definition of done:** gate invariants I1–I5 hold under test; UI cannot bypass
  the service layer.

## T5 — Conversation history and manual message recording

- **User-visible outcome:** a conversation page shows an ordered message history;
  the user records an outbound message as delivered manually; inbound messages are
  pasted/imported.
- **Files/modules affected:** `src/services/conversation_service.py`,
  `src/storage/repositories/` (conversation_event, message_draft),
  `src/ui/conversations.py`.
- **Dependencies:** T4.
- **Acceptance tests:** ordered events; authored_by (`user`/`ai`) preserved; no
  automated send path exists (scenario 6); delivery recorded only on manual confirm.
- **Definition of done:** conversations persist and render; manual delivery recorded.

## T6 — Conversation Copilot and evidence extraction

- **User-visible outcome:** pasting a reply extracts structured evidence, lists
  missing info, and drafts one editable follow-up question in the contact's
  language; escalation/opt-out are surfaced; injection text cannot change
  workflow state (structured output + no LLM control flow; extraction fidelity is
  defense-in-depth, not guaranteed).
- **Files/modules affected:** `src/agents/conversation_copilot.py`,
  `src/domain/evidence.py`, `src/services/evidence_service.py`,
  `src/ui/conversations.py`.
- **Approved deviation:** the original sketch named a LangGraph graph here. The
  copilot is implemented as a plain-function agent instead — no LangGraph
  checkpoints for this linear, two-step (extract → draft) workflow. The
  deterministic business rules (gate, DNC, escalation, opt-out, gap analysis,
  evidence-class assignment) live in `domain/evidence.py` and the service layer;
  the LLM only parses claims and drafts text via structured output. See
  `docs/specs/CONVERSATION_COPILOT.md`.
- **Dependencies:** T5.
- **Acceptance tests:** golden conversations (en+tr) for extraction, gap analysis,
  single-question constraint, escalation/stop flags; injection test (scenarios 9,
  10, 11).
- **Definition of done:** copilot output is correct, provenance-preserving, and
  never auto-sends.

## T7 — Idea-level validation metrics

- **User-visible outcome:** the Validation Insights page shows per-idea counts and
  rates with explicit denominators (researched, invited, accepted, conversations,
  responses, pain-point frequencies, buying signals, unanswered hypotheses,
  evidence quality, sample size). No fabricated probabilities.
- **Files/modules affected:** `src/services/metrics_service.py`,
  `src/ui/insights.py`.
- **Dependencies:** T6.
- **Acceptance tests:** denominator correctness (e.g. accepted/invited); no
  probability/significance/market-size claims in output; empty-idea handling.
- **Definition of done:** dashboard renders honest, class-aware metrics.

## T8 — User-initiated import/export

- **User-visible outcome:** CSV import (idempotent) and optional LinkedIn export
  import with privacy review; data deletion and export.
- **Files/modules affected:** `src/services/import_service.py`,
  `src/integrations/linkedin_import.py` (export parsing only),
  `src/ui/settings.py`.
- **Dependencies:** T2, T5.
- **Acceptance tests:** idempotent re-import (scenario 13); unsupported columns
  handled; export is not treated as live sync; deletion removes records.
- **Definition of done:** imports are safe, idempotent, and privacy-reviewed.

## T9 — Hardening, privacy, regression, documentation

- **User-visible outcome:** no secrets in logs; structured logging; AI-vs-human
  authorship visible; the legacy DealFlow AI email flow still works; docs finalized.
- **Files/modules affected:** `src/config.py`, logging, `tests/regression/`,
  `README.md`, docs.
- **Dependencies:** T0–T8.
- **Acceptance tests:** legacy regression tests green (scenario 12); missing-cred
  graceful error (scenario 14); no credentials logged.
- **Definition of done:** full suite green; secrets excluded; docs consistent.

## Blocking edges (summary)

```
T0/TA → TB → T1 → T3 → T4 → T5 → T6 → T7
         TB → T2 → T3
                   T8 (needs T2, T5)
T9 (needs all)
```

## Recommended first slice

T0 (baseline repair) and TA (DeepSeek migration) are **complete**. Next is **TB**
(local SQLite storage layer + Notion read-only migration) — it establishes the
system of record every later ticket builds on. **T1** (ideas/playbooks) is the
first product slice **after** TB, once the schema in
`docs/architecture/DATA_MODEL.md` and the migration-tooling choice are approved.
