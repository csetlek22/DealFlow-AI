"""SQLite storage for LinkedIn conversations synced by the Chrome extension.

Every synced message becomes a row in ``conversation_events`` keyed by
``source_event_key``, a hash of the conversation URL, timestamp, sender and
text. The column is UNIQUE, so re-syncing a message that is already stored is
a no-op. ``conversation_sync_state`` tracks the latest sync per conversation,
``failed_syncs`` collects conversations whose sync failed so they can be
retried, and ``extension_config`` keeps versioned DOM selectors for the
extension.
"""

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone

DEFAULT_DB_PATH = "dealflow.db"
EVENT_SOURCE = "linkedin_extension"

# Each entry is one schema migration; PRAGMA user_version records how many ran.
MIGRATIONS = [
    """
    CREATE TABLE IF NOT EXISTS conversation_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_url TEXT NOT NULL,
        source TEXT NOT NULL,
        source_event_key TEXT NOT NULL UNIQUE,
        participant_name TEXT,
        participant_linkedin_url TEXT,
        sender TEXT NOT NULL,
        text TEXT NOT NULL,
        message_timestamp TEXT NOT NULL,
        is_outgoing INTEGER NOT NULL,
        created_at TEXT NOT NULL
    );

    CREATE INDEX IF NOT EXISTS idx_conversation_events_conversation_url
        ON conversation_events (conversation_url);

    CREATE TABLE IF NOT EXISTS conversation_sync_state (
        conversation_url TEXT PRIMARY KEY,
        last_synced_message_id TEXT,
        last_synced_at TEXT,
        idea_id INTEGER,
        status TEXT NOT NULL DEFAULT 'pending'
    );

    CREATE TABLE IF NOT EXISTS failed_syncs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_url TEXT NOT NULL UNIQUE,
        error_reason TEXT NOT NULL,
        retry_count INTEGER NOT NULL DEFAULT 0,
        last_attempted_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS extension_config (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        version INTEGER NOT NULL UNIQUE,
        selectors TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
]


def _now():
    return datetime.now(timezone.utc).isoformat()


def connect(db_path=None):
    """Open the sync database and apply any pending migrations."""
    conn = sqlite3.connect(db_path or os.getenv("DEALFLOW_DB_PATH", DEFAULT_DB_PATH))
    conn.row_factory = sqlite3.Row

    try:
        migrate(conn)
    except Exception:
        conn.close()
        raise

    return conn


def migrate(conn):
    """Run every migration newer than the database's user_version."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]

    for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
        conn.executescript(script)
        conn.execute(f"PRAGMA user_version = {number}")

    conn.commit()


def source_event_key(conversation_url, timestamp, sender, text):
    """Deterministic idempotency key for one LinkedIn message."""
    raw = "\x1f".join((conversation_url, timestamp, sender, text))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def save_conversation(conn, payload):
    """Store a synced conversation; already-stored messages are skipped.

    ``payload`` carries ``conversation_url``, ``participant_name``,
    ``participant_linkedin_url`` and a non-empty ``messages`` list (each with
    ``sender``, ``text``, ``timestamp`` and ``is_outgoing``) in chronological
    order. The last message becomes the conversation's last synced message.
    """
    now = _now()
    inserted = 0
    last_key = None

    with conn:
        for message in payload.messages:
            last_key = source_event_key(
                payload.conversation_url,
                message.timestamp,
                message.sender,
                message.text,
            )
            cursor = conn.execute(
                """
                INSERT INTO conversation_events (
                    conversation_url, source, source_event_key, participant_name,
                    participant_linkedin_url, sender, text, message_timestamp,
                    is_outgoing, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_event_key) DO NOTHING
                """,
                (
                    payload.conversation_url,
                    EVENT_SOURCE,
                    last_key,
                    payload.participant_name,
                    payload.participant_linkedin_url,
                    message.sender,
                    message.text,
                    message.timestamp,
                    int(message.is_outgoing),
                    now,
                ),
            )
            inserted += cursor.rowcount

        conn.execute(
            """
            INSERT INTO conversation_sync_state (
                conversation_url, last_synced_message_id, last_synced_at, status
            )
            VALUES (?, ?, ?, 'synced')
            ON CONFLICT(conversation_url) DO UPDATE SET
                last_synced_message_id = excluded.last_synced_message_id,
                last_synced_at = excluded.last_synced_at,
                status = excluded.status
            """,
            (payload.conversation_url, last_key, now),
        )
        conn.execute(
            "DELETE FROM failed_syncs WHERE conversation_url = ?",
            (payload.conversation_url,),
        )

    received = len(payload.messages)
    return {
        "status": "ok",
        "conversation_url": payload.conversation_url,
        "received": received,
        "inserted": inserted,
        "duplicates": received - inserted,
    }


def record_failed_sync(conn, conversation_url, error_reason):
    """Route a failed conversation to ``failed_syncs``; repeats bump retry_count."""
    with conn:
        conn.execute(
            """
            INSERT INTO failed_syncs (
                conversation_url, error_reason, retry_count, last_attempted_at
            )
            VALUES (?, ?, 0, ?)
            ON CONFLICT(conversation_url) DO UPDATE SET
                error_reason = excluded.error_reason,
                retry_count = failed_syncs.retry_count + 1,
                last_attempted_at = excluded.last_attempted_at
            """,
            (conversation_url, error_reason, _now()),
        )


def save_extension_config(conn, version, selectors):
    """Store a new version of the extension's DOM selectors as JSON."""
    with conn:
        conn.execute(
            "INSERT INTO extension_config (version, selectors, created_at) VALUES (?, ?, ?)",
            (version, json.dumps(selectors), _now()),
        )


def get_latest_extension_config(conn):
    """Return the newest selector config, or None when none is stored."""
    row = conn.execute(
        "SELECT version, selectors FROM extension_config ORDER BY version DESC LIMIT 1"
    ).fetchone()

    if row is None:
        return None

    return {"version": row["version"], "selectors": json.loads(row["selectors"])}
