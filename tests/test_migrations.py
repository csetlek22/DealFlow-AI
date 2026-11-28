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
        assert applied == [1, 2, 3, 4], applied
        assert _table_names(conn) == APP_TABLES | {"schema_migrations"}
        versions = [
            row["version"]
            for row in conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            )
        ]
        assert versions == [1, 2, 3, 4]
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


def test_apply_migrations_is_idempotent(tmp_path):
    conn = open_connection(tmp_path / "dealflow.db")
    try:
        assert apply_migrations(conn, REAL_MIGRATIONS) == [1, 2, 3, 4]
        assert apply_migrations(conn, REAL_MIGRATIONS) == []
        count = conn.execute(
            "SELECT COUNT(*) FROM schema_migrations"
        ).fetchone()[0]
        assert count == 4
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
        assert len(backups) == 4, backups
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
