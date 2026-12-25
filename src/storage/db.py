"""Connection management for the local SQLite system of record (``dealflow.db``)."""

import os
import sqlite3
from pathlib import Path

from storage.migrations_runner import apply_migrations

_DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "dealflow.db"
_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def open_connection(db_path=None):
    """Open a connection with ``PRAGMA foreign_keys = ON`` (+ WAL)."""
    path = db_path or _DEFAULT_DB_PATH
    if db_path is None and os.getenv("DEALFLOW_FRESH_INBOX") == "1":
        path = _DEFAULT_DB_PATH.with_name("dealflow-inbox.db")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def connect(db_path=None, *, migrations_dir=None, backup_dir=None):
    """Open a connection and apply any pending forward-only migrations."""
    conn = open_connection(db_path)
    apply_migrations(
        conn,
        migrations_dir or _MIGRATIONS_DIR,
        backup_dir=backup_dir,
    )
    return conn
