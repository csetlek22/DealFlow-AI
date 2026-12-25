"""Tests for the forward-only SQLite migration runner.

Covers:
- Applying the real ``0001_init.sql`` creates every table plus ``schema_migrations``.
- Migrations are idempotent (a second run applies nothing).
- Filename validation rejects gaps, duplicates, and unrecognized names.
- Statement splitting keeps each DDL statement inside the caller's transaction.
- A failing migration rolls back its own transaction and leaves the database at
  the previous applied version.
- ``-- no-foreign-keys`` migrations toggle foreign keys off/on around the work.
"""

import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from storage.db import open_connection
from storage.migrations_runner import (
    MigrationError,
    _discover,
    _split_statements,
    apply_migrations,
)

REAL_MIGRATIONS = SRC / "storage" / "migrations"

APP_TABLES = {
    "ideas",
    "playbooks",
    "organizations",
    "people",
    "prospects",
    "outreach",
    "conversation_events",
    "message_drafts",
    "evidence",
    "tasks",
    "audit_events",
    "dedup_reviews",
    "daily_runs",
    "reply_drafts",
    "conversation_sync_state",
    "failed_syncs",
    "extension_config",
    "linkedin_inbox",
    "linkedin_import_messages",
}


def _table_names(conn):
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    return {row["name"] for row in rows}


def test_apply_migrations_creates_schema_and_tables(tmp_path):
    conn = open_connection(tmp_path / "dealflow.db")
    try:
        applied = apply_migrations(conn, REAL_MIGRATIONS)
        assert applied == list(range(1, 18)), applied
        assert _table_names(conn) == APP_TABLES | {"schema_migrations"}
        versions = [
            row["version"]
            for row in conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            )
        ]
        assert versions == list(range(1, 18))
    finally:
        conn.close()


def test_migration_0004_adds_conversation_source_event_key(tmp_path):
    conn = open_connection(tmp_path / "dealflow.db")
    try:
        apply_migrations(conn, REAL_MIGRATIONS)
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(conversation_events)").fetchall()
        }
        assert "source_event_key" in cols

        # The partial UNIQUE index scopes dedup to (prospect, source, key).
        indexes = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        ).fetchall()
        assert "idx_conversation_event_source_key" in {i["name"] for i in indexes}
    finally:
        conn.close()


def test_migration_0011_adds_send_states_to_reply_drafts(tmp_path):
    conn = open_connection(tmp_path / "dealflow.db")
    try:
        apply_migrations(conn, REAL_MIGRATIONS)
        # The rebuilt CHECK accepts the three execution states (0011).
        for status in ("sending", "sent", "uncertain"):
            row = conn.execute(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'table' AND name = 'reply_drafts'"
            ).fetchone()
            assert status in row["sql"]
        # The approval columns and the three indexes survived the rebuild.
        cols = {
            r["name"]
            for r in conn.execute("PRAGMA table_info(reply_drafts)").fetchall()
        }
        assert {"approved_at", "status", "draft_version"} <= cols
        indexes = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        ).fetchall()
        assert {
            "idx_reply_drafts_latest",
            "idx_reply_drafts_run",
            "idx_reply_drafts_idea",
        } <= {i["name"] for i in indexes}
    finally:
        conn.close()


def test_migration_0005_adds_evidence_unique_index(tmp_path):
    conn = open_connection(tmp_path / "dealflow.db")
    try:
        apply_migrations(conn, REAL_MIGRATIONS)
        indexes = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        ).fetchall()
        assert "idx_evidence_claim" in {i["name"] for i in indexes}
    finally:
        conn.close()


def test_migration_0005_preserves_existing_evidence(tmp_path):
    d = tmp_path / "migrations"
    d.mkdir()
    for name in (
        "0001_init.sql",
        "0002_dedup_reviews.sql",
        "0003_person_dnc.sql",
        "0004_conversation_source_key.sql",
    ):
        shutil.copy(REAL_MIGRATIONS / name, d / name)

    conn = open_connection(tmp_path / "dealflow.db")
    try:
        apply_migrations(conn, d)

        # Evidence rows that predate 0005: the same claim from two different
        # sources is legitimate (no unique index yet), so both insert cleanly.
        # Foreign keys are off here because the raw rows reference a synthetic
        # prospect id; the test is about the evidence index, not referential
        # integrity.
        conn.execute("PRAGMA foreign_keys = OFF")
        for eid, source in (("e1", "s1"), ("e2", "s2")):
            conn.execute(
                "INSERT INTO evidence (id, prospect_id, class, claim, source, "
                "confidence, extraction_method, supports_hypothesis, created_at) "
                "VALUES (?, 'p1', 'customer_statement', 'we use spreadsheets', "
                "?, 'high', 'llm-structured', NULL, '2024-01-01')",
                (eid, source),
            )
        conn.commit()
        conn.execute("PRAGMA foreign_keys = ON")

        shutil.copy(
            REAL_MIGRATIONS / "0005_evidence_idempotency.sql",
            d / "0005_evidence_idempotency.sql",
        )
        assert apply_migrations(conn, d) == [5]

        # Existing rows survive, and the unique index now exists.
        count = conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]
        assert count == 2
        indexes = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        }
        assert "idx_evidence_claim" in indexes
    finally:
        conn.close()


def test_migration_0006_adds_evidence_category(tmp_path):
    conn = open_connection(tmp_path / "dealflow.db")
    try:
        apply_migrations(conn, REAL_MIGRATIONS)
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(evidence)").fetchall()
        }
        assert "category" in cols
    finally:
        conn.close()


def test_migration_0007_makes_audit_events_append_only(tmp_path):
    conn = open_connection(tmp_path / "dealflow.db")
    try:
        apply_migrations(conn, REAL_MIGRATIONS)
        conn.execute(
            "INSERT INTO audit_events "
            "(id, entity_type, entity_id, action, actor, metadata, created_at) "
            "VALUES ('a1', 'idea', 'i1', 'idea_created', 'user', '{}', "
            "'2024-01-01T00:00:00Z')"
        )
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE audit_events SET action = 'tampered' WHERE id = 'a1'"
            )
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM audit_events WHERE id = 'a1'")
        conn.rollback()

        # Inserts remain allowed (append-only), and the original row is intact.
        conn.execute(
            "INSERT INTO audit_events "
            "(id, entity_type, entity_id, action, actor, metadata, created_at) "
            "VALUES ('a2', 'idea', 'i1', 'idea_matched', 'user', '{}', "
            "'2024-01-02T00:00:00Z')"
        )
        conn.commit()
        rows = conn.execute(
            "SELECT id, action FROM audit_events ORDER BY id"
        ).fetchall()
        assert [row["id"] for row in rows] == ["a1", "a2"]
        assert rows[0]["action"] == "idea_created"
    finally:
        conn.close()


def test_migration_0006_preserves_existing_evidence_as_null(tmp_path):
    d = tmp_path / "migrations"
    d.mkdir()
    for name in (
        "0001_init.sql",
        "0002_dedup_reviews.sql",
        "0003_person_dnc.sql",
        "0004_conversation_source_key.sql",
        "0005_evidence_idempotency.sql",
    ):
        shutil.copy(REAL_MIGRATIONS / name, d / name)

    conn = open_connection(tmp_path / "dealflow.db")
    try:
        apply_migrations(conn, d)

        # Pre-0006 evidence: foreign keys are off because the raw row references
        # a synthetic prospect id; the test is about the category column, not
        # referential integrity.
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(
            "INSERT INTO evidence (id, prospect_id, class, claim, source, "
            "confidence, extraction_method, supports_hypothesis, created_at) "
            "VALUES ('e1', 'p1', 'customer_statement', 'we use spreadsheets', "
            "'s1', 'high', 'llm-structured', NULL, '2024-01-01')"
        )
        conn.commit()
        conn.execute("PRAGMA foreign_keys = ON")

        shutil.copy(
            REAL_MIGRATIONS / "0006_evidence_category.sql",
            d / "0006_evidence_category.sql",
        )
        assert apply_migrations(conn, d) == [6]

        row = conn.execute("SELECT category FROM evidence WHERE id = 'e1'").fetchone()
        # The historical category is unknown and must not be fabricated.
        assert row["category"] is None
    finally:
        conn.close()


def test_apply_migrations_is_idempotent(tmp_path):
    conn = open_connection(tmp_path / "dealflow.db")
    try:
        assert apply_migrations(conn, REAL_MIGRATIONS) == list(range(1, 18))
        assert apply_migrations(conn, REAL_MIGRATIONS) == []
        count = conn.execute(
            "SELECT COUNT(*) FROM schema_migrations"
        ).fetchone()[0]
        assert count == 17
    finally:
        conn.close()


def test_discover_rejects_gap(tmp_path):
    d = tmp_path / "migrations"
    d.mkdir()
    (d / "0001_ok.sql").write_text("CREATE TABLE a (id TEXT PRIMARY KEY);\n")
    (d / "0003_gap.sql").write_text("CREATE TABLE b (id TEXT PRIMARY KEY);\n")

    with pytest.raises(MigrationError, match="gap"):
        _discover(d)


def test_discover_rejects_duplicate_version(tmp_path):
    d = tmp_path / "migrations"
    d.mkdir()
    (d / "0001_a.sql").write_text("CREATE TABLE a (id TEXT PRIMARY KEY);\n")
    (d / "0001_b.sql").write_text("CREATE TABLE b (id TEXT PRIMARY KEY);\n")

    with pytest.raises(MigrationError, match="Duplicate migration version"):
        _discover(d)


def test_discover_rejects_unrecognized_filename(tmp_path):
    d = tmp_path / "migrations"
    d.mkdir()
    (d / "not-a-migration.sql").write_text("CREATE TABLE a (id TEXT PRIMARY KEY);\n")

    with pytest.raises(MigrationError, match="Unrecognized migration filename"):
        _discover(d)


def test_split_statements():
    assert _split_statements(
        "CREATE TABLE a (x INTEGER);\nCREATE TABLE b (y INTEGER);"
    ) == [
        "CREATE TABLE a (x INTEGER)",
        "CREATE TABLE b (y INTEGER)",
    ]
    assert _split_statements("") == []
    assert _split_statements("  ;  ") == []


def test_split_statements_ignores_semicolons_in_line_comment():
    sql = (
        "CREATE TABLE a (x INTEGER);\n"
        "-- comment with ; semicolons\n"
        "CREATE TABLE b (y INTEGER);"
    )
    assert _split_statements(sql) == [
        "CREATE TABLE a (x INTEGER)",
        "-- comment with ; semicolons\nCREATE TABLE b (y INTEGER)",
    ]


def test_split_statements_ignores_semicolons_in_string():
    sql = "INSERT INTO t (v) VALUES ('a;b'); INSERT INTO t (v) VALUES ('c;d');"
    assert _split_statements(sql) == [
        "INSERT INTO t (v) VALUES ('a;b')",
        "INSERT INTO t (v) VALUES ('c;d')",
    ]


def test_split_statements_ignores_semicolons_in_block_comment():
    sql = "CREATE TABLE a (x INTEGER); /* ; */ CREATE TABLE b (y INTEGER);"
    statements = _split_statements(sql)
    assert len(statements) == 2
    assert statements[0] == "CREATE TABLE a (x INTEGER)"
    assert "CREATE TABLE b (y INTEGER)" in statements[1]


def test_split_statements_keeps_trigger_body_together():
    sql = (
        "-- append-only trigger\n"
        "CREATE TRIGGER audit_events_no_update\n"
        "BEFORE UPDATE ON audit_events\n"
        "BEGIN\n"
        "  SELECT RAISE(ABORT, 'audit_events is append-only');\n"
        "END;\n"
        "CREATE TABLE afterward (x INTEGER);"
    )
    statements = _split_statements(sql)
    assert len(statements) == 2, statements
    assert statements[0].startswith("-- append-only trigger\nCREATE TRIGGER")
    assert statements[0].rstrip().endswith("END")
    assert "RAISE(ABORT, 'audit_events is append-only')" in statements[0]
    assert statements[1] == "CREATE TABLE afterward (x INTEGER)"


def test_no_foreign_keys_migration_rolls_back_on_violation(tmp_path):
    d = tmp_path / "migrations"
    d.mkdir()
    (d / "0001_bad_fk.sql").write_text(
        "-- no-foreign-keys\n"
        "CREATE TABLE parent (id TEXT PRIMARY KEY);\n"
        "CREATE TABLE child ("
        "id TEXT PRIMARY KEY, parent_id TEXT REFERENCES parent(id)"
        ");\n"
        "INSERT INTO child (id, parent_id) VALUES ('c1', 'missing');\n"
    )

    conn = open_connection(tmp_path / "dealflow.db")
    try:
        with pytest.raises(MigrationError, match="foreign-key violations"):
            apply_migrations(conn, d)

        # The violation must fail the migration *before* commit, so nothing is
        # recorded and the tables are rolled back.
        count = conn.execute(
            "SELECT COUNT(*) FROM schema_migrations"
        ).fetchone()[0]
        assert count == 0
        assert _table_names(conn) == {"schema_migrations"}
    finally:
        conn.close()


def test_failing_migration_rolls_back_and_keeps_prior_version(tmp_path):
    d = tmp_path / "migrations"
    d.mkdir()
    (d / "0001_ok.sql").write_text(
        "CREATE TABLE ok_table (id TEXT PRIMARY KEY);\n"
    )
    (d / "0002_bad.sql").write_text(
        "CREATE TABLE bad_table (id TEXT PRIMARY KEY);\nTHIS IS NOT SQL;\n"
    )

    conn = open_connection(tmp_path / "dealflow.db")
    try:
        with pytest.raises(MigrationError, match="0002_bad.sql failed"):
            apply_migrations(conn, d)

        tables = _table_names(conn)
        assert "ok_table" in tables
        assert "bad_table" not in tables
        versions = [
            row["version"]
            for row in conn.execute("SELECT version FROM schema_migrations")
        ]
        assert versions == [1]
    finally:
        conn.close()


def test_backup_created_when_backup_dir_provided(tmp_path):
    conn = open_connection(tmp_path / "dealflow.db")
    backup_dir = tmp_path / "backups"
    try:
        apply_migrations(conn, REAL_MIGRATIONS, backup_dir=backup_dir)
        backups = list(backup_dir.glob("*.db"))
        assert len(backups) == 17, backups
    finally:
        conn.close()


def test_no_foreign_keys_marker_toggles_fk(tmp_path):
    d = tmp_path / "migrations"
    d.mkdir()
    (d / "0001_no_fk.sql").write_text(
        "-- no-foreign-keys\nCREATE TABLE sample (id TEXT PRIMARY KEY);\n"
    )

    conn = open_connection(tmp_path / "dealflow.db")
    try:
        assert apply_migrations(conn, d) == [1]
        assert "sample" in _table_names(conn)
        # Foreign keys must be re-enabled after the marker migration.
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        assert fk == 1
    finally:
        conn.close()
