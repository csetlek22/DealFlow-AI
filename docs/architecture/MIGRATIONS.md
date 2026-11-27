# Migration Runner — Forward-only SQLite

> **Status: APPROVED (2026-11-26).** Spec for the minimal, forward-only schema
> migration runner (ticket TB). No third-party framework; Python stdlib
> `sqlite3` only.

## Goals

- Apply `dealflow.db` schema changes safely and deterministically.
- Never lose data on a failed migration.
- Be testable in isolation (temp / in-memory SQLite, no live DB).
- Require no new dependency beyond the standard library.

## Layout

```text
src/storage/
  db.py                   # open_connection(): PRAGMA foreign_keys=ON (+ WAL)
  migrations/
    0001_init.sql
    0002_<description>.sql
    ...
  migrations_runner.py    # or migrations.py
```

Files are plain SQL, named `NNNN_description.sql`, applied in ascending numeric
order. Version numbers are monotonically increasing and never reused or edited
once shipped. There is **no down migration** — schema changes are forward-only.

## Runner algorithm

1. Open a connection; `PRAGMA foreign_keys = ON`.
2. `CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY,
   applied_at TEXT NOT NULL);`
3. Read `MAX(version)` already applied.
4. For each pending file in numeric order (version > max):
   1. Take a backup — `VACUUM INTO 'backups/dealflow-<timestamp>.db'` — **outside**
      any transaction.
   2. `BEGIN IMMEDIATE`.
   3. Execute the file's SQL.
   4. `INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)`.
   5. `COMMIT`.
5. On any error: `ROLLBACK`, leave `schema_migrations` unchanged, and abort with
   a clear error naming the file and the last successfully applied version. The
   database remains at the previous version.

## Transactional safety

- SQLite DDL is transactional: a failed `CREATE`/`ALTER`/`INSERT` inside
  `BEGIN`…`COMMIT` rolls back atomically. Steps 4.2–4.5 mean a migration either
  fully applies *and* records its version, or applies nothing.
- **Foreign-key caveat**: `PRAGMA foreign_keys` is per-connection and cannot be
  changed inside a transaction. A migration that rebuilds a table (the
  "create-new, copy, drop, rename" pattern — required because SQLite `ALTER
  TABLE` cannot add or change constraints) must:
  1. `PRAGMA foreign_keys = OFF` (outside a transaction),
  2. run the rebuild inside a transaction,
  3. `PRAGMA foreign_keys = ON`,
  4. run `PRAGMA foreign_key_check` and fail if any violation is reported.
  The runner supports this via a per-file opt-in (e.g. a `--no-foreign-keys`
  marker) and logs it loudly. The `0001_init.sql` baseline and additive `CREATE
  TABLE` / `CREATE INDEX` migrations keep FKs on throughout.
- `VACUUM` cannot run inside a transaction; backups therefore happen before
  `BEGIN`.

## Idempotency & determinism

- A version is applied exactly once (guarded by the `schema_migrations` row).
  Re-running the runner with no pending files is a no-op.
- Files are deterministic: same files + same starting schema → same result.
- A migration must not reference the current date/time or external state.

## Testing

The runner is a pure function of `(connection, migrations_dir, *, backup_dir)`.
Tests (under `tests/unit/storage/`) use a temp file or `:memory:` and assert:

- applying `0001_init.sql` creates the full schema and records version 1;
- a deliberately-failing `0002` rolls back — schema still v1, `schema_migrations`
  contains only v1;
- re-running after success is a no-op (idempotent);
- a version gap or duplicate version file is rejected with a clear error;
- a table-rebuild migration (FK off/on) leaves `PRAGMA foreign_key_check` empty;
- a backup file is created before a migration when a `backup_dir` is provided.

## Scope (out of scope for TB)

- Alembic or any third-party migration framework (rejected — SQLite-only,
  stdlib suffices; see ADR-002 and PRD §10).
- Automatic down-migrations or rollbacks beyond "abort at previous version".
- Data (row) migrations: the Notion import and CSV import are separate,
  idempotent services, not migration files.
