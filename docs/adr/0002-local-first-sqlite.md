# ADR-002 — Local-first SQLite as system of record

**Status:** Accepted
**Date:** 2026-11-26

## Context

The product previously recorded "Notion is the primary CRM system of record"
(2026-11-20). That decision constrained the data model around Notion's
limitations: no foreign keys, no unique constraints, no cross-database
transactions, ~3 req/s rate limit, 100-item pagination, a 2000-char rich-text
cap, and network dependency for every read/write.

This is a **single local user**. The requirements are offline-capable,
deterministic state recovery across daily runs, deduplication, referential
integrity, migrations, and backups — all of which SQLite provides natively and
Notion does not. The prior decision is therefore **revoked**.

## Decision

- **SQLite is the application system of record.** One file, `dealflow.db`,
  holds ideas, playbooks, organizations, people, prospects, outreach state,
  conversation events, message drafts, evidence, tasks, and audit events.
- **LangGraph checkpoint storage stays separate** in the existing `state.db`
  (owned by `SqliteSaver`), not mixed with application data.
- **Notion is demoted to a possible future sync target**, not a runtime
  dependency. `NOTION_TOKEN` / `NOTION_DATABASE_ID` become optional.
- **Existing Notion data is preserved.** Migration is read-only against Notion;
  no Notion database is modified or deleted.
- **No graph database.** The knowledge graph is the relational schema's foreign
  keys + typed `evidence` rows; SQL joins (and recursive CTEs if needed) are
  sufficient at this scale.

## Consequences

- The schema and integrity rules live in
  `docs/architecture/DATA_MODEL.md`. `PRAGMA foreign_keys = ON`, `UNIQUE`
  dedup keys, and forward-only `schema_migrations` replace the service-layer
  integrity workarounds Notion required.
- Tickets T1–T8 build against the local SQLite schema instead of Notion. A new
  ticket (TB) introduces the storage layer, schema, migrations, and the
  read-only Notion import.
- Backups are local files (`VACUUM INTO`), not manual exports from a remote
  service.

## Supersedes

The "Notion remains the primary CRM system of record" decision (2026-11-20),
recorded in `docs/product/PRD.md` §10 and `docs/architecture/ARCHITECTURE.md`.
