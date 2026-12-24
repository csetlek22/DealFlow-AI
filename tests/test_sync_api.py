"""Tests for the Chrome extension sync endpoint (POST /api/sync).

They are hermetic: each test uses a fresh SQLite file in a temporary directory
and drives the real app through Starlette's TestClient, the way the extension
would post a scraped conversation.
"""

import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from starlette.testclient import TestClient

import sync_api
import sync_store

EXTENSION_ORIGIN = "chrome-extension://" + "a" * 32
CONVERSATION_URL = "https://www.linkedin.com/messaging/thread/2-abc123/"


def _payload(messages=None):
    if messages is None:
        messages = [
            {
                "sender": "Me",
                "text": "Hi Jane, saw your post about scaling ops.",
                "timestamp": "2026-12-01T10:00:00Z",
                "is_outgoing": True,
            },
            {
                "sender": "Jane Doe",
                "text": "Thanks! Happy to chat next week.",
                "timestamp": "2026-12-01T10:05:00Z",
                "is_outgoing": False,
            },
        ]

    return {
        "conversation_url": CONVERSATION_URL,
        "participant_name": "Jane Doe",
        "participant_linkedin_url": "https://www.linkedin.com/in/janedoe/",
        "messages": messages,
    }


def _key(message):
    return sync_store.source_event_key(
        CONVERSATION_URL, message["timestamp"], message["sender"], message["text"]
    )


def _app(tmp_dir):
    db_path = str(Path(tmp_dir) / "dealflow.db")
    return sync_api.create_app(db_path), db_path


def _rows(db_path, query):
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(query).fetchall()


def test_migrations_create_sync_tables():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "dealflow.db")
        sync_store.connect(db_path).close()

        # Connecting again must not re-run or break the migrations.
        with closing(sync_store.connect(db_path)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            columns = {
                table: {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
                for table in (
                    "conversation_events",
                    "conversation_sync_state",
                    "failed_syncs",
                    "extension_config",
                )
            }

    assert version == len(sync_store.MIGRATIONS), version
    assert "source_event_key" in columns["conversation_events"], columns
    assert {
        "conversation_url",
        "last_synced_message_id",
        "last_synced_at",
        "idea_id",
        "status",
    } <= columns["conversation_sync_state"], columns
    assert {
        "conversation_url",
        "error_reason",
        "retry_count",
        "last_attempted_at",
    } <= columns["failed_syncs"], columns
    assert {"version", "selectors"} <= columns["extension_config"], columns


def test_extension_config_stores_versioned_selectors():
    with tempfile.TemporaryDirectory() as tmp:
        with closing(sync_store.connect(str(Path(tmp) / "dealflow.db"))) as conn:
            assert sync_store.get_latest_extension_config(conn) is None

            sync_store.save_extension_config(conn, 1, {"message": ".msg-s-event-listitem"})
            sync_store.save_extension_config(conn, 2, {"message": ".msg-s-message-list__event"})
            latest = sync_store.get_latest_extension_config(conn)

    assert latest == {"version": 2, "selectors": {"message": ".msg-s-message-list__event"}}, latest


def test_first_sync_saves_messages_and_sync_state():
    with tempfile.TemporaryDirectory() as tmp:
        app, db_path = _app(tmp)

        with TestClient(app) as client:
            response = client.post(
                "/api/sync", json=_payload(), headers={"Origin": EXTENSION_ORIGIN}
            )

        assert response.status_code == 200, response.text
        assert response.json() == {
            "status": "ok",
            "conversation_url": CONVERSATION_URL,
            "received": 2,
            "inserted": 2,
            "duplicates": 0,
        }, response.json()
        assert response.headers.get("access-control-allow-origin") == EXTENSION_ORIGIN

        events = _rows(db_path, "SELECT * FROM conversation_events ORDER BY id")
        state = _rows(db_path, "SELECT * FROM conversation_sync_state")

    messages = _payload()["messages"]
    assert [
        (e["sender"], e["text"], e["message_timestamp"], e["is_outgoing"]) for e in events
    ] == [
        ("Me", messages[0]["text"], messages[0]["timestamp"], 1),
        ("Jane Doe", messages[1]["text"], messages[1]["timestamp"], 0),
    ]
    assert [e["source_event_key"] for e in events] == [_key(m) for m in messages]
    assert all(e["conversation_url"] == CONVERSATION_URL for e in events)
    assert all(e["participant_name"] == "Jane Doe" for e in events)
    assert all(
        e["participant_linkedin_url"] == "https://www.linkedin.com/in/janedoe/" for e in events
    )

    assert len(state) == 1, state
    assert state[0]["conversation_url"] == CONVERSATION_URL
    assert state[0]["status"] == "synced"
    assert state[0]["last_synced_message_id"] == _key(messages[-1])
    assert state[0]["last_synced_at"]
    assert state[0]["idea_id"] is None


def test_duplicate_post_does_not_create_duplicate_records():
    new_message = {
        "sender": "Me",
        "text": "Great, does Tuesday at 2pm work?",
        "timestamp": "2026-12-01T10:07:00Z",
        "is_outgoing": True,
    }

    with tempfile.TemporaryDirectory() as tmp:
        app, db_path = _app(tmp)

        with TestClient(app) as client:
            first = client.post("/api/sync", json=_payload())
            second = client.post("/api/sync", json=_payload())
            after_duplicate = _rows(db_path, "SELECT source_event_key FROM conversation_events")

            third = client.post(
                "/api/sync", json=_payload(_payload()["messages"] + [new_message])
            )

        events = _rows(db_path, "SELECT source_event_key FROM conversation_events ORDER BY id")
        state = _rows(db_path, "SELECT * FROM conversation_sync_state")

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert second.json()["inserted"] == 0, second.json()
    assert second.json()["duplicates"] == 2, second.json()
    assert len(after_duplicate) == 2, after_duplicate

    assert third.status_code == 200, third.text
    assert third.json()["inserted"] == 1, third.json()
    assert third.json()["duplicates"] == 2, third.json()

    expected_keys = [_key(m) for m in _payload()["messages"]] + [_key(new_message)]
    assert [e["source_event_key"] for e in events] == expected_keys
    assert len(state) == 1, state
    assert state[0]["last_synced_message_id"] == _key(new_message)


def test_invalid_payload_is_rejected_and_routed_to_failed_syncs():
    bad = _payload()
    del bad["messages"][0]["is_outgoing"]

    with tempfile.TemporaryDirectory() as tmp:
        app, db_path = _app(tmp)

        with TestClient(app) as client:
            first = client.post("/api/sync", json=bad)
            second = client.post("/api/sync", json=bad)
            failed = _rows(db_path, "SELECT * FROM failed_syncs")
            events = _rows(db_path, "SELECT * FROM conversation_events")

            recovered = client.post("/api/sync", json=_payload())
            failed_after_recovery = _rows(db_path, "SELECT * FROM failed_syncs")

    assert first.status_code == 422, first.text
    assert second.status_code == 422, second.text
    assert any("is_outgoing" in error["loc"] for error in first.json()["detail"]), first.json()

    assert len(failed) == 1, failed
    assert failed[0]["conversation_url"] == CONVERSATION_URL
    assert failed[0]["retry_count"] == 1
    assert "is_outgoing" in failed[0]["error_reason"], failed[0]["error_reason"]
    assert failed[0]["last_attempted_at"]
    assert events == [], events

    assert recovered.status_code == 200, recovered.text
    assert failed_after_recovery == [], failed_after_recovery


def test_cors_allows_chrome_extension_origin_only():
    preflight = {
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }

    with tempfile.TemporaryDirectory() as tmp:
        app, _ = _app(tmp)

        with TestClient(app) as client:
            allowed = client.options(
                "/api/sync", headers={"Origin": EXTENSION_ORIGIN, **preflight}
            )
            blocked = client.options(
                "/api/sync", headers={"Origin": "https://evil.example", **preflight}
            )

    assert allowed.status_code == 200, allowed.text
    assert allowed.headers["access-control-allow-origin"] == EXTENSION_ORIGIN
    assert blocked.status_code == 400, blocked.text
    assert "access-control-allow-origin" not in blocked.headers


def main():
    test_migrations_create_sync_tables()
    test_extension_config_stores_versioned_selectors()
    test_first_sync_saves_messages_and_sync_state()
    test_duplicate_post_does_not_create_duplicate_records()
    test_invalid_payload_is_rejected_and_routed_to_failed_syncs()
    test_cors_allows_chrome_extension_origin_only()
    print("SYNC_API_TESTS_OK")


if __name__ == "__main__":
    main()
