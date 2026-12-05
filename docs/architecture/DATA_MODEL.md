# Data Model — Local-first SQLite

> **Status: APPROVED DIRECTION — schema proposal for implementation.** The
> system of record is **local SQLite** (see ADR-002). Notion is **not** a
> runtime dependency; it is a possible future sync target. The earlier
> "Notion as primary CRM system of record" decision (2026-11-20) is
> **superseded**. Existing Notion data is preserved read-only and migrated,
> never deleted or overwritten.

SQLite stores the CRM: ideas, playbooks, organizations, people, prospects,
outreach state, conversation events, message drafts, evidence, tasks, and audit
events. All timestamps are UTC ISO-8601. Identity is a normalized `dedup_key`
enforced by SQL `UNIQUE` constraints, not by the service layer alone.

## Two databases

| File | Role |
| --- | --- |
| `dealflow.db` | **Application system of record** — the schema below. |
| `state.db` | **LangGraph checkpoints only** (existing, unchanged; owned by `SqliteSaver`). |

Application data and graph checkpoints stay in separate files. The domain layer
never writes application rows into `state.db`, and never writes checkpoints into
`dealflow.db`.

## Design rules

- **Provenance everywhere**: any externally-derived field carries `source_url`
  and `retrieved_at` (or a pointer to an import batch).
- **Evidence classes are never merged**: `customer_statement`, `ai_inference`,
  `external_research`, and `unverified_hypothesis` are distinct rows with
  distinct fields.
- **Idempotent imports**: every imported row carries a `dedup_key`; re-running
  an import upserts on that key instead of creating duplicates.
- **Audit trail**: every state-changing action writes an `audit_event`. The
  table is append-only and immutable: `BEFORE UPDATE`/`BEFORE DELETE`
  triggers (migration `0007_audit_immutable.sql`) abort any mutation, so
  tampering raises `sqlite3.IntegrityError` instead of silently succeeding.
- **Referential integrity in the database**: `PRAGMA foreign_keys = ON` on every
  connection; foreign keys with explicit `ON DELETE` rules. Invariants that SQL
  cannot express (the acceptance gate, evidence classes) are enforced in
  `domain/` + `services/`. The cross-idea "one active outreach per person" rule
  is enforced by a partial `UNIQUE` index (`idx_one_active_outreach_per_person`)
  *and* re-checked transactionally in the service layer, which raises a clear
  `ConcurrentOutreachViolation` instead of a bare constraint failure.

## Schema (SQLite)

```sql
PRAGMA foreign_keys = ON;

-- Ideas
CREATE TABLE ideas (
    id            TEXT PRIMARY KEY,               -- ULID
    name          TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active', -- active | archived
    hypothesis    TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    archived_at   TEXT
);

-- Playbooks (versioned; a version is immutable once created)
CREATE TABLE playbooks (
    id            TEXT PRIMARY KEY,
    idea_id       TEXT NOT NULL REFERENCES ideas(id) ON DELETE CASCADE,
    version       INTEGER NOT NULL,
    config        TEXT NOT NULL,                  -- JSON, validated by PlaybookConfig
    created_at    TEXT NOT NULL,
    UNIQUE (idea_id, version)
);

-- Organizations (shared across ideas)
CREATE TABLE organizations (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    name_normalized TEXT NOT NULL,                -- matching aid; NOT globally unique
    website         TEXT,
    domain          TEXT,                         -- authoritative dedup key when present
    industry        TEXT,
    size_range      TEXT,
    geography       TEXT,
    source_url      TEXT,
    retrieved_at    TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
-- A company's website domain is globally unique; two orgs never share one.
CREATE UNIQUE INDEX idx_org_domain ON organizations(domain)
    WHERE domain IS NOT NULL AND domain != '';
-- Normalized name is a fast lookup aid only, not a uniqueness constraint
-- (two distinct companies can share a normalized name).
CREATE INDEX idx_org_name_norm ON organizations(name_normalized);

-- People (shared across ideas)
CREATE TABLE people (
    id              TEXT PRIMARY KEY,
    organization_id TEXT REFERENCES organizations(id) ON DELETE SET NULL,
    name            TEXT NOT NULL,
    title           TEXT,
    linkedin_url    TEXT,
    email           TEXT,
    email_source    TEXT,                         -- e.g. hunter
    confidence      TEXT NOT NULL DEFAULT 'low',  -- high | medium | low
    source_url      TEXT,
    retrieved_at    TEXT,
    dedup_key       TEXT NOT NULL UNIQUE,         -- computed identity (see Dedup)
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    do_not_contact  INTEGER NOT NULL DEFAULT 0,   -- global DNC flag (person-scoped)
    dnc_reason      TEXT,                         -- 'opted_out' | 'blocked'
    dnc_at          TEXT,                         -- ISO-8601 UTC
    dnc_actor       TEXT
);
CREATE UNIQUE INDEX idx_person_linkedin ON people(linkedin_url)
    WHERE linkedin_url IS NOT NULL AND linkedin_url != '';

-- Prospects (person-scoped idea <-> organization <-> person association).
-- A prospect targets a decision-maker: multiple people from the same
-- organization can be prospects for the same idea (one row per person), but
-- one person attaches to at most one Idea — the one-person-one-Idea rule
-- (a second Idea's row is refused at attach time). Until a
-- decision-maker is identified, the row is org-level (person_id NULL).
CREATE TABLE prospects (
    id                  TEXT PRIMARY KEY,
    idea_id             TEXT NOT NULL REFERENCES ideas(id) ON DELETE CASCADE,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    person_id           TEXT REFERENCES people(id) ON DELETE SET NULL,
    state               TEXT NOT NULL DEFAULT 'DISCOVERED',  -- connection_state enum
    fit_score           INTEGER,
    icp_score           INTEGER,
    business_need_score INTEGER,
    recency_score       INTEGER,
    signal_strength_score INTEGER,
    rationale           TEXT,
    review_reason       TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

-- One decision-maker per idea (person-scoped dedup). Allows many people per
-- organization per idea; a person appears in at most one idea's prospect row
-- (one-person-one-Idea, re-checked in the service layer).
CREATE UNIQUE INDEX idx_prospect_person ON prospects(idea_id, person_id)
    WHERE person_id IS NOT NULL;

-- At most one org-level prospect (person not yet chosen) per idea per org.
-- SQLite treats NULL person_id as distinct in a UNIQUE index, so the org-level
-- case needs its own partial unique index; this prevents a second
-- DISCOVERED/QUALIFIED row for the same organization before a person attaches.
CREATE UNIQUE INDEX idx_prospect_org ON prospects(idea_id, organization_id)
    WHERE person_id IS NULL;

-- Cross-idea invariant: one person must not have two simultaneously active
-- outreach conversations. "Active" = non-terminal outreach/messaging states.
-- Pre-outreach (DISCOVERED/QUALIFIED/REVIEW_REQUIRED) and terminal
-- (CLOSED/DECLINED/OPTED_OUT/DISCONNECTED) states are excluded, so once a
-- campaign reaches a terminal state the person is free for a new campaign in
-- another idea (sequential campaigns remain possible). Enforced at the DB by
-- this partial UNIQUE index, and re-checked transactionally in the service
-- layer (which raises ConcurrentOutreachViolation, not a bare constraint error).
CREATE UNIQUE INDEX idx_one_active_outreach_per_person ON prospects(person_id)
    WHERE person_id IS NOT NULL
      AND state IN ('INVITE_READY', 'INVITE_SENT', 'ACCEPTED_VERIFIED',
                    'MESSAGE_READY', 'AWAITING_REPLY', 'DISCOVERY_ACTIVE',
                    'MEETING_REQUESTED', 'QUALIFIED_OPPORTUNITY');

-- Outreach (one invitation campaign per prospect = one per idea+person)
CREATE TABLE outreach (
    id                TEXT PRIMARY KEY,
    prospect_id       TEXT NOT NULL UNIQUE REFERENCES prospects(id) ON DELETE CASCADE,
    note              TEXT NOT NULL DEFAULT '',   -- non-empty required before send
    char_count        INTEGER NOT NULL DEFAULT 0,
    language          TEXT NOT NULL DEFAULT 'en', -- en | tr
    sent_at           TEXT,
    sent_by           TEXT,
    accepted_at       TEXT,
    accepted_by       TEXT,
    acceptance_method TEXT,                       -- manual | profile-review
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

-- Conversation events (ordered)
CREATE TABLE conversation_events (
    id            TEXT PRIMARY KEY,
    prospect_id   TEXT NOT NULL REFERENCES prospects(id) ON DELETE CASCADE,
    seq           INTEGER NOT NULL,
    direction     TEXT NOT NULL,                  -- inbound | outbound
    content       TEXT NOT NULL,
    authored_by   TEXT NOT NULL,                  -- user | ai
    source        TEXT NOT NULL,                  -- manual-entry | linkedin-export | paste
    source_event_key TEXT,                        -- nullable idempotency key (T5)
    created_at    TEXT NOT NULL,
    UNIQUE (prospect_id, seq)
);
-- Source-aware idempotency: a repeated entry/import of the same message (same
-- prospect + source + key) is a no-op; content is never used to dedupe.
CREATE UNIQUE INDEX idx_conversation_event_source_key
    ON conversation_events(prospect_id, source, source_event_key)
    WHERE source_event_key IS NOT NULL AND source_event_key != '';

-- Message drafts (never auto-sent)
CREATE TABLE message_drafts (
    id            TEXT PRIMARY KEY,
    prospect_id   TEXT NOT NULL REFERENCES prospects(id) ON DELETE CASCADE,
    content       TEXT NOT NULL,
    language      TEXT NOT NULL DEFAULT 'en',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- Evidence (typed claims; classes never merged)
CREATE TABLE evidence (
    id                  TEXT PRIMARY KEY,
    prospect_id         TEXT NOT NULL REFERENCES prospects(id) ON DELETE CASCADE,
    class               TEXT NOT NULL,            -- customer_statement | ai_inference | external_research | unverified_hypothesis
    claim               TEXT NOT NULL,
    source              TEXT NOT NULL,            -- URL | conversation_event.id | playbook:<version>
    confidence          TEXT NOT NULL DEFAULT 'medium',
    extraction_method   TEXT NOT NULL,            -- human | llm-structured | search
    supports_hypothesis INTEGER,                  -- 1 | 0 | NULL (unverified)
    category            TEXT,                     -- problem | existing_solution | workflow_cost | commercial_signal | other | NULL (unknown)
    created_at          TEXT NOT NULL
);

-- Tasks (reminders)
CREATE TABLE tasks (
    id            TEXT PRIMARY KEY,
    prospect_id   TEXT REFERENCES prospects(id) ON DELETE CASCADE,
    type          TEXT NOT NULL,                  -- review-conversation | follow-up | verify-acceptance
    due_at        TEXT,
    done          INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);

-- Audit events (immutable, append-only)
CREATE TABLE audit_events (
    id            TEXT PRIMARY KEY,
    entity_type   TEXT NOT NULL,
    entity_id     TEXT NOT NULL,
    action        TEXT NOT NULL,                  -- acceptance_verified | invitation_sent | state_transition | ...
    actor         TEXT NOT NULL,
    metadata      TEXT NOT NULL DEFAULT '{}',     -- JSON: old/new state, method
    created_at    TEXT NOT NULL
);

-- Organization deduplication review queue (migration 0002)
CREATE TABLE dedup_reviews (
    id              TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    candidate_id    TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    reason          TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    created_at      TEXT NOT NULL,
    resolved_at     TEXT,
    CHECK (organization_id <> candidate_id)
);
CREATE UNIQUE INDEX idx_dedup_reviews_pending ON dedup_reviews(organization_id, candidate_id, reason)
    WHERE status = 'pending';

-- Daily Run records (migrations 0008, 0012): one row per run — status, the
-- phase it reached, why it stopped, read/write counts, and how many
-- conversation participants could not be matched (manual-review flag).
CREATE TABLE daily_runs (
    id             TEXT PRIMARY KEY,
    started_at     TEXT NOT NULL,
    ended_at       TEXT,
    status         TEXT NOT NULL
        CHECK (status IN ('running', 'completed', 'stopped', 'failed')),
    phase          TEXT NOT NULL,
    stop_reason    TEXT,
    read_count     INTEGER NOT NULL DEFAULT 0,
    write_count    INTEGER NOT NULL DEFAULT 0,
    unmatched_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_daily_runs_started_at ON daily_runs(started_at DESC);

-- Staged reply drafts (migrations 0009, 0010, 0011): versioned, never
-- auto-sent. Status covers the approval lifecycle plus the send-execution
-- states (sending/sent/uncertain); approved_at stamps the approval for the
-- 7-day TTL. Draft content is frozen, never rewritten.
CREATE TABLE reply_drafts (
    id                TEXT PRIMARY KEY,
    run_id            TEXT NOT NULL REFERENCES daily_runs(id) ON DELETE CASCADE,
    idea_id           TEXT NOT NULL REFERENCES ideas(id) ON DELETE CASCADE,
    prospect_id       TEXT NOT NULL REFERENCES prospects(id) ON DELETE CASCADE,
    content           TEXT NOT NULL,
    language          TEXT NOT NULL DEFAULT 'en',
    draft_version     INTEGER NOT NULL,
    is_latest         INTEGER NOT NULL DEFAULT 1,
    status            TEXT NOT NULL
        CHECK (status IN ('proposed', 'approved', 'rejected', 'expired',
                          'replaced', 'escalated', 'sending', 'sent',
                          'uncertain')),
    escalation_reason TEXT,
    approved_at       TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    UNIQUE (prospect_id, draft_version)
);
CREATE INDEX idx_reply_drafts_latest ON reply_drafts(prospect_id, is_latest);
CREATE INDEX idx_reply_drafts_run ON reply_drafts(run_id);
CREATE INDEX idx_reply_drafts_idea ON reply_drafts(idea_id);

-- Schema versioning (forward-only migrations)
CREATE TABLE schema_migrations (
    version       INTEGER PRIMARY KEY,
    applied_at    TEXT NOT NULL
);
```

## Relations (the knowledge graph)

The knowledge graph is a **labeled property graph expressed relationally**. No
graph database is required (see below).

- **Nodes**: `ideas`, `playbooks`, `organizations`, `people`, `prospects`
  (association node), `outreach`, `conversation_events`, `message_drafts`,
  `evidence`, `tasks`, `daily_runs`, `reply_drafts`. (Non-graph tables:
  `audit_events`, `dedup_reviews`, `schema_migrations`.
  15 tables total — the 14 application tables plus `schema_migrations`.)
- **Edges** (foreign keys):
  - `ideas → playbooks` (versioned, 1:N)
  - `ideas → prospects` (1:N)
  - `organizations → people` (1:N employment)
  - `organizations → prospects` (1:N, one row per person per idea)
  - `people → prospects` (decision-maker link; one-person-one-Idea: a person
    has a prospect row in at most one Idea, enforced at attach time)
  - `prospects → outreach` (1:1 campaign)
  - `prospects → conversation_events` (1:N ordered by `seq`)
  - `daily_runs → reply_drafts` (1:N: a run stages drafts; a draft names its run)
  - `ideas → reply_drafts` (1:N staged drafts per Idea)
  - `prospects → reply_drafts` (1:N versioned drafts per person)
  - `prospects → evidence` (1:N typed claims)
  - `prospects → tasks` (1:N)
- **Evidence** is the graph's "attributed claim" node: it links to a `prospect`
  (the subject) and, through `source` and `supports_hypothesis`, back to a
  playbook hypothesis/version. `evidence.class` keeps claims typed.

Because `prospects` carries both `idea_id` and `person_id`, a
`conversation_event` or `evidence` row joined to its `prospect` preserves both
person-specific and idea-specific context. There is no redundant `person_id` or
`idea_id` on those tables.

Queries are ordinary SQL joins. Path traversal (e.g. "which organizations are
shared across two ideas", "what evidence supports a hypothesis across
prospects") is a `JOIN` chain or, if ever needed, a recursive CTE — SQLite
supports `WITH RECURSIVE`.

**Why not Neo4j / a graph DB**: single local user, hundreds-to-thousands of
nodes, no graph-native queries that relational joins cannot answer, and an
explicit goal to stay on the existing SQLite/`stdlib` stack. A graph database
would add an operational dependency with no concrete payoff. Revisit only if a
real requirement (e.g. deep path analytics at scale) appears.

## Dedup

- **Organization** identity: `domain` is the authoritative, globally-unique key
  (a company's website domain is unique to that company). `name_normalized` is a
  matching aid only — it is **not** globally unique, because two distinct
  companies can share a normalized name (e.g. "Acme" in different markets).
  Matching rules:
  - a `domain` match is the same organization (hard dedup);
  - a `name_normalized` match with **no** domain, or with a **different**
    domain, is *not* auto-merged — it lands in the review queue as an uncertain
    match (see T2).
  `domain` is a partial `UNIQUE` index; `name_normalized` has a non-unique
  index for fast lookup.
- **Review resolution** (issues #8): a pending `dedup_reviews` row is closed in
  a single transaction (`services.identity_service.resolve_dedup_review`):
  - `same` — the candidate organization is canonical. Every person owned by the
    flagged (duplicate) organization is moved onto the candidate with a
    recomputed `dedup_key`, and its prospects are reassigned. If a recomputed
    person identity would collide with an existing person, the whole
    transaction aborts with `DedupResolutionError` and the review stays
    pending for human reconciliation. Missing `domain`/`website` on the
    candidate is filled from the duplicate, then the now-empty duplicate
    organization is deleted.
  - `distinct` — both organizations are retained; only the review is closed.
  Every resolution writes an append-only `dedup_review_resolved` audit event
  (actor = `resolved_by`, metadata = resolution and optional note). After
  resolution `dedup_reviews.has_pending_review` is false, so the acceptance
  gate no longer blocks the affected prospects.
- **Person** identity: `linkedin_url` if present (partial `UNIQUE`), else the
  computed `dedup_key = "name:<normalized>|org:<organization_id>"`. Emails are a
  hint, never authoritative. `dedup_key` is materialized `UNIQUE` so the
  "else" case is also deduplicated.
- **Prospect** identity: `(idea_id, person_id)` once a decision-maker is
  attached (partial `UNIQUE` index `idx_prospect_person`). Before a
  decision-maker is chosen, an org-level prospect is keyed
  `(idea_id, organization_id)` with `person_id NULL` (partial `UNIQUE` index
  `idx_prospect_org`). This supports:
  - multiple people from the same organization as prospects for the same idea,
  - one person in at most one idea (one-person-one-Idea: the service layer
    refuses a second Idea's prospect row with `ConcurrentOutreachViolation`),
  - at most one org-level row per idea per organization.
  A prospect transitions from org-level to person-level by attaching
  `person_id`; the service layer attaches to the existing org-level row rather
  than creating a second. When `person_id` is set, `organization_id` must equal
  `people.organization_id` (service-layer invariant).
- **Outreach** identity: `prospect_id` is `UNIQUE`, so there is at most one
  campaign per prospect — i.e. one per `(idea_id, person_id)`. No duplicate or
  conflicting campaign can exist for the same person within the same idea.
  Cross-idea: a person is attached to at most one idea (one-person-one-Idea),
  so two ideas never hold prospect rows for the same person at once. The
  partial `UNIQUE` index `idx_one_active_outreach_per_person` (invariant I6)
  remains the database backstop for *active* outreach/messaging states, and
  the service layer re-checks transactionally and raises a hard, atomic
  rejection (`ConcurrentOutreachViolation`), never merely a UI warning.
- **Imports** reference a source (CSV / LinkedIn export) and dedup key; a
  re-import is a no-op for already-present rows.

## Do Not Contact (DNC)

A person-level, cross-idea suppression flag on `people` (`do_not_contact`,
`dnc_reason`, `dnc_at`, `dnc_actor`; migration `0003_person_dnc.sql`). Set by
`OPTED_OUT` (prospect) or an explicit `block_person`; never by
`DECLINED`/`DISCONNECTED`/`CLOSED`. The service layer refuses all future
outreach actions on a DNC person and writes an audit event on every change.
There is no reversal in T4. Identity is the existing deterministic person dedup
key; ambiguous (non-exact) person matching is not claimed and is tracked in T8
(#14).

## Referential integrity, migrations, backups

- **Foreign keys on**: `PRAGMA foreign_keys = ON` for every connection.
  `prospects` owns its children with `ON DELETE CASCADE`; shared entities are
  protected (`organizations` `ON DELETE RESTRICT`, `people` `ON DELETE SET
  NULL`), so an organization referenced by a prospect cannot be silently
  removed. A person's `prospect.organization_id` must equal
  `people.organization_id` (service-layer invariant; a cross-table `CHECK` is
  unavailable in SQLite without triggers, so it is enforced in `domain/` +
  `services/`).
- **Migrations** are forward-only and safe — see
  `docs/architecture/MIGRATIONS.md` for the runner spec. In short: numbered
  `.sql` files under `src/storage/migrations/` are applied exactly once inside a
  transaction, with a backup taken first. SQLite DDL is transactional, but
  `PRAGMA foreign_keys` is connection-level and cannot be toggled mid-
  transaction, so schema-rebuild migrations disable FKs (outside the
  transaction), rebuild, re-enable, and verify with `PRAGMA foreign_key_check`.
- **Migration history** (one number per file, applied in order): `0001` core
  schema · `0002` dedup reviews · `0003` person DNC · `0004` conversation
  source key · `0005` evidence idempotency · `0006` evidence category -
  `0007` audit immutability triggers · `0008` `daily_runs` · `0009`
  `reply_drafts` · `0010` approval bookkeeping (`approved_at`) · `0011`
  send-execution states (table rebuild, `-- no-foreign-keys` marker) -
  `0012` `daily_runs.unmatched_count`.
- **Backups** run before each migration and before any destructive operation via
  `VACUUM INTO 'backups/dealflow-<timestamp>.db'`. The `.db` and `backups/`
  files are git-ignored.

## Update frequency and write path

Writes happen only on **user-initiated actions**: approving a lead, recording
"invitation sent", verifying acceptance, pasting/importing a message, marking a
task done, or archiving. There is no background polling, and no LinkedIn
read/write outside the staged boundary (ADR-003; currently stage 1, mock).
Reads happen at the start of discovery (dedup)
and at the start of each daily Run (state recovery). This is a single local
SQLite file with no remote rate limit to budget against.

## Daily Run state recovery (no duplication)

The "daily Run" is a user-initiated orchestration over a chosen active idea and
its current playbook version — **not yet** a real LinkedIn automation (LinkedIn
access runs only under the staged boundary, ADR-003, currently stage 1 mock),
and not a data-migration step.

1. Read active `ideas` and each idea's latest `playbooks` version.
2. For those ideas, read `prospects` joined to `outreach`, the latest
   `conversation_events` (max `seq` per prospect), open `tasks`, and `evidence`.
3. Reconstruct the queue deterministically from what was read:
   - follow-ups for prospects in `AWAITING_REPLY` past a threshold,
   - `verify-acceptance` tasks where `outreach.sent_at` is set but
     `outreach.accepted_at` is null,
   - drafts still in `MESSAGE_READY`.
4. Because `outreach` / `conversation_events` / `evidence` / `tasks` all
   reference the `prospect` row, joining a prospect returns its whole thread.
   The state machine is derived from `outreach` timestamps and
   `conversation_events` — it is not stored a second time. No prospect, message,
   or task is duplicated, because every write is keyed by `dedup_key` / `UNIQUE`
   constraints and upserted.

"Recovery" is a read + deterministic derivation, never a re-creation of rows, so
the system can be stopped, restarted, or run daily without drift.

## Enums

`connection_state` (see `docs/specs/CONNECTION_STATE_MACHINE.md`):
`DISCOVERED, QUALIFIED, INVITE_READY, INVITE_SENT, ACCEPTED_VERIFIED,
MESSAGE_READY, AWAITING_REPLY, DISCOVERY_ACTIVE, MEETING_REQUESTED,
QUALIFIED_OPPORTUNITY, CLOSED, DECLINED, OPTED_OUT, DISCONNECTED,
REVIEW_REQUIRED`.

## Migration from the current Notion workflow

The existing pipeline reads the Notion CRM for dedup
(`orchestrator.get_existing_crm_companies`) and writes approved leads to Notion
(`orchestrator.crm_node`). Migration is **read-only against Notion**:

1. A one-time import (`src/services/import_service.py` /
   `src/integrations/notion.py` read path) reuses the existing
   `data_sources.query` reader to pull existing CRM pages and inserts them as
   `organizations` (plus `people` where a decision-maker / contact email is
   present), with `dedup_key` derived from normalized name/domain.
2. `generate_leads()` switches its dedup source from Notion to
   `organizations` in `dealflow.db`.
3. `crm_node()` switches its write target from Notion pages to
   `organizations`/`people`/`prospects`/`outreach` rows.
4. `NOTION_TOKEN` / `NOTION_DATABASE_ID` become **optional**; only the migration
   script requires them. The app no longer raises at import when they are
   absent.
5. Existing Notion data is **preserved**: the migration reads it and leaves the
   Notion database untouched. Notion remains a possible future sync target
   behind `src/integrations/notion.py`, never a runtime dependency.

## Rollout (proposed, not scheduled)

Forward-only: land the storage layer + schema + migrations + Notion import
(ticket TB), then retarget the discovery dedup and CRM write onto SQLite. No
existing Notion database is modified or deleted. Any destructive local change
is preceded by a `VACUUM INTO` backup.
