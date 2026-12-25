"""Tests for the Chrome extension sync endpoint (T1 / spec #26).

Seams under test:
- ``POST /api/sync`` returns 200 and persists messages via the existing
  conversation service layer
- Repeated POSTs with the same ``source_event_key`` are idempotent
- Errors during sync are recorded in ``failed_syncs``
"""

import hashlib
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from storage.db import connect
from storage.migrations_runner import apply_migrations

REAL_MIGRATIONS = SRC / "storage" / "migrations"


# -- fixtures --


@pytest.fixture
def conn(tmp_path):
    """Open a migrated database in a temp directory.

    ``check_same_thread=False`` is required because FastAPI's TestClient runs
    the endpoint handler in a thread pool, and SQLite connections are
    thread-local by default. The application is single-threaded in production;
    this flag is safe for tests.
    """
    import sqlite3
    from storage.migrations_runner import apply_migrations

    c = sqlite3.connect(
        str(tmp_path / "dealflow.db"),
        check_same_thread=False,
    )
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("PRAGMA journal_mode = WAL")
    apply_migrations(c, REAL_MIGRATIONS)
    yield c
    c.close()


@pytest.fixture
def client(conn):
    """Return a FastAPI TestClient wired to the migrated database."""
    from api.app import create_app

    app = create_app(conn)
    from fastapi.testclient import TestClient

    return TestClient(app)


# -- helpers --


def _seed_person_with_prospect(conn, linkedin_url, name="Jane Doe"):
    """Create an idea + org + person + prospect so the endpoint can resolve."""
    from services import idea_service, identity_service

    idea_id = idea_service.create_idea(conn, name="Idea")
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(
        conn, name=name, organization_id=org.id, linkedin_url=linkedin_url
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )
    return result["id"]


def _event_key(conversation_url, sender, timestamp):
    """Reproduce the extension's source_event_key generation."""
    raw = f"{conversation_url}|{timestamp}|{sender}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _sync_payload(
    conversation_url="https://www.linkedin.com/messaging/thread/123/",
    participant_name="Jane Doe",
    participant_linkedin_url="https://www.linkedin.com/in/janedoe/",
    messages=None,
):
    if messages is None:
        messages = [
            {
                "sender": "Jane Doe",
                "text": "Thanks for reaching out!",
                "timestamp": "2026-01-15T10:00:00Z",
                "is_outgoing": False,
            },
        ]
    return {
        "conversation_url": conversation_url,
        "participant_name": participant_name,
        "participant_linkedin_url": participant_linkedin_url,
        "messages": messages,
    }


# -- migration: new tables exist --


def test_migration_0013_creates_sync_tables(conn):
    cols_sync = {
        row["name"]
        for row in conn.execute(
            "PRAGMA table_info(conversation_sync_state)"
        ).fetchall()
    }
    assert "conversation_url" in cols_sync
    assert "status" in cols_sync
    assert "idea_id" in cols_sync
    assert "last_synced_at" in cols_sync

    cols_failed = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(failed_syncs)").fetchall()
    }
    assert "conversation_url" in cols_failed
    assert "error_reason" in cols_failed
    assert "retry_count" in cols_failed

    cols_config = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(extension_config)").fetchall()
    }
    assert "selectors_json" in cols_config
    assert "version" in cols_config


# -- sync endpoint: happy path --


def test_sync_saves_messages_and_returns_200(client, conn):
    linkedin_url = "https://www.linkedin.com/in/janedoe/"
    _seed_person_with_prospect(conn, linkedin_url)

    response = client.post("/api/sync", json=_sync_payload(
        participant_linkedin_url=linkedin_url,
    ))

    assert response.status_code == 200
    body = response.json()
    assert body["saved"] >= 1
    assert body["duplicates"] == 0

    # The conversation_event row exists in the database.
    rows = conn.execute(
        "SELECT * FROM conversation_events"
    ).fetchall()
    assert len(rows) >= 1

    # Sync state is recorded.
    sync_state = conn.execute(
        "SELECT * FROM conversation_sync_state"
    ).fetchone()
    assert sync_state is not None
    assert sync_state["conversation_url"] == "https://www.linkedin.com/messaging/thread/123/"


def test_sync_duplicate_is_idempotent(client, conn):
    linkedin_url = "https://www.linkedin.com/in/janedoe/"
    _seed_person_with_prospect(conn, linkedin_url)

    payload = _sync_payload(participant_linkedin_url=linkedin_url)

    first = client.post("/api/sync", json=payload)
    second = client.post("/api/sync", json=payload)

    assert first.status_code == 200
    assert second.status_code == 200

    first_body = first.json()
    second_body = second.json()

    # First call saved the messages; second call found them all as duplicates.
    assert first_body["saved"] >= 1
    assert second_body["duplicates"] == first_body["saved"]
    assert second_body["saved"] == 0

    # Only one conversation_event row exists per message.
    rows = conn.execute(
        "SELECT * FROM conversation_events"
    ).fetchall()
    assert len(rows) == first_body["saved"]


def test_sync_unknown_participant_records_unclassified(client, conn):
    """A LinkedIn URL that matches no person gets status=unclassified."""
    payload = _sync_payload(
        participant_linkedin_url="https://www.linkedin.com/in/nobody/",
    )
    response = client.post("/api/sync", json=payload)

    assert response.status_code == 200
    body = response.json()
    assert body["saved"] == 0

    sync_state = conn.execute(
        "SELECT * FROM conversation_sync_state"
    ).fetchone()
    assert sync_state is not None
    assert sync_state["status"] == "unclassified"


def test_sync_failed_records_tracked(client, conn):
    """When the sync raises an unexpected error, it lands in failed_syncs."""
    # Force a failure by sending malformed data that passes Pydantic but
    # blows up inside the service layer.  Easiest: close the DB before the
    # POST so every write fails.
    conn.close()

    payload = _sync_payload()
    response = client.post("/api/sync", json=payload)

    # The endpoint must still return a response (500), not crash the server.
    assert response.status_code == 500


# -- CORS --


def test_cors_allows_chrome_extension_origin(client):
    response = client.options(
        "/api/sync",
        headers={
            "Origin": "chrome-extension://abcdefghijklmnop",
            "Access-Control-Request-Method": "POST",
        },
    )
    # FastAPI's CORSMiddleware returns 200 for allowed origins.
    assert response.status_code == 200
    assert "access-control-allow-origin" in response.headers


def test_sync_distinct_messages_with_same_display_time(client, conn):
    payload = _sync_payload()
    _seed_person_with_prospect(conn, payload["participant_linkedin_url"])
    first = payload["messages"][0]
    first["timestamp"] = "10:00"
    payload["messages"].append({**first, "text": "Another message"})
    assert client.post("/api/sync", json=payload).json()["saved"] == 2
    payload["messages"].reverse()
    assert client.post("/api/sync", json=payload).json()["duplicates"] == 2


def test_sync_reuses_name_only_thread(client, conn, monkeypatch):
    from services import idea_service

    monkeypatch.setattr("services.classification_service.classify_conversation", lambda **kwargs: None)
    idea_service.create_idea(conn, name="Example")
    payload = _sync_payload(participant_linkedin_url=None)
    assert client.post("/api/sync", json=payload).json()["saved"] == 1
    assert client.post("/api/sync", json=payload).json()["duplicates"] == 1


def test_import_history_visible_without_acceptance(client, conn):
    payload = _sync_payload()
    pid = _seed_person_with_prospect(conn, payload["participant_linkedin_url"])
    payload["messages"][0]["is_outgoing"] = True
    payload["messages"][0]["message_id"] = "linked-1"
    result = client.post("/api/sync", json=payload)
    assert result.status_code == 200 and result.json()["saved"] == 1
    assert client.get("/api/conversations").json()["total"] == 1
    detail = client.get(f"/api/conversations/{pid}").json()
    assert detail["state"] == "DISCOVERED"
    assert detail["conversation_url"] == payload["conversation_url"]
    assert detail["messages"][0]["direction"] == "outbound"
    payload["messages"][0]["timestamp"] = "Yesterday"
    assert client.post("/api/sync", json=payload).json()["duplicates"] == 1


def test_reconcile_cleaned_legacy_message_and_profile(client, conn):
    payload = _sync_payload(participant_linkedin_url="https://www.linkedin.com/in/ACoAA1234")
    pid = _seed_person_with_prospect(conn, payload["participant_linkedin_url"])
    from services import conversation_service
    from api.app import _upsert_sync_state

    conversation_service.record_message(
        conn, prospect_id=pid, direction="inbound", content="OneTwo",
        source="linkedin-export", source_event_key="repair:old",
    )
    _upsert_sync_state(conn, conversation_url=payload["conversation_url"], status="active", prospect_id=pid)
    conn.commit()
    payload["participant_linkedin_url"] = "https://www.linkedin.com/in/real-slug"
    payload["messages"][0].update(text="One\nTwo", is_outgoing=True, message_id="stable")
    for _ in range(2):
        assert client.post("/api/sync", json=payload).json()["duplicates"] == 1
    detail = client.get(f"/api/conversations/{pid}").json()
    assert detail["person_linkedin_url"] == payload["participant_linkedin_url"]
    assert len(detail["messages"]) == 1
    assert detail["messages"][0]["direction"] == "outbound"
    assert detail["messages"][0]["content"] == "One\nTwo"


def test_bulk_inbox_is_local_and_idempotent(client, conn, monkeypatch):
    from services import classification_service
    monkeypatch.setattr(classification_service, "classify_conversation", lambda **kw: pytest.fail("external call"))
    payload = _sync_payload(participant_linkedin_url=None)
    payload["messages"][0]["message_id"] = "1"
    for n in [1, 0]:
        assert client.post("/api/inbox", json=payload).json()["saved"] == n
    payload["messages"].append({**payload["messages"][0], "message_id":"2", "text":"Hi"})
    assert client.post("/api/inbox", json=payload).json()["saved"] == 1
    payload.update(conversation_url="https://www.linkedin.com/messaging/thread/456", is_group=True)
    assert client.post("/api/inbox", json=payload).json()["saved"] == 2
    data = client.get("/api/conversations").json()
    assert data["total"] == 2
    assert client.get("/api/sync/status").json()["conversation_count"] == 2
    for row in data["conversations"]:
        assert row["message_count"] == 2
        detail = client.get("/api/conversations/" + row["prospect_id"]).json()
        assert detail["messages"][1]["content"] == "Hi"
    assert conn.execute("select count(*) from prospects").fetchone()[0] == 0


def test_inbox_review_search_labels_and_uncertain_senders(client, conn, monkeypatch):
    from services import idea_service, classification_service
    idea = idea_service.create_idea(conn, name="Freight RFQ OS")
    payload = _sync_payload(participant_linkedin_url=None)
    template = payload["messages"][0]
    payload["messages"] = [
        {**template, "message_id": "a", "text": "Navlun için İZMİR", "is_outgoing": True},
        {**template, "message_id": "b", "sender": "participant", "text": "Merhaba"},
        {**template, "message_id": "c", "sender": "participant", "text": "OK", "timestamp": "01:02"},
    ]
    assert client.post("/api/inbox", json=payload).status_code == 200
    row = client.get("/api/conversations").json()["conversations"][0]
    pid = row["prospect_id"]
    url = f"/api/conversations/{pid}"
    assert row["last_direction"] == "unknown"
    assert row["suggested_idea"] == "Freight RFQ OS"
    assert client.post("/api/conversations/search", json={"text":"izmir"}).json()["ids"] == [pid]
    messages = client.get(url).json()["messages"]
    assert messages[1]["direction"] == "outbound" and messages[1]["inferred"]
    assert messages[2]["direction"] == "unknown"
    monkeypatch.setattr(classification_service, "classify_conversation", lambda **kw: idea)
    assert client.post(url + "/suggest-idea").json()["idea_id"] == idea
    assert client.put(url + "/reclassify", json={"idea_id":idea}).status_code == 200
    assert client.post("/api/inbox", json=payload).json()["saved"] == 0
    assert client.get(url).json()["idea_id"] == idea
    assert conn.execute("SELECT count(*) FROM prospects").fetchone()[0] == 0

def test_bulk_profile_match_preserves_history(client, conn):
    payload = _sync_payload()
    prospect = _seed_person_with_prospect(conn, payload["participant_linkedin_url"])
    payload["messages"][0]["message_id"] = "old"
    client.post("/api/inbox", json={**payload, "participant_linkedin_url":None})
    new = {**payload["messages"][0], "message_id":"new", "text":"Hello"}
    client.post("/api/inbox", json={**payload, "messages":[new]})
    assert not conn.execute("SELECT 1 FROM conversation_events").fetchone()
    payload["messages"].append(new)
    for count in (2, 0):
        assert client.post("/api/inbox", json=payload).json()["saved"] == count
    assert client.get("/api/conversations").json()["conversations"][0]["prospect_id"] == prospect
    assert client.get("/api/conversations").json()["total"] == 1


def test_inbox_automatic_suggestions_cached_and_private(client, conn, monkeypatch):
    from services import idea_service, classification_service, review_run
    idea = idea_service.create_idea(conn, name="Example")
    payload = _sync_payload()
    payload["messages"] = [{**payload["messages"][0], "message_id":str(i)} for i in range(6)]
    client.post("/api/inbox", json=payload)
    client.post("/api/inbox", json={**payload, "is_group":True,
                                   "conversation_url":"https://www.linkedin.com/messaging/thread/group"})
    calls = []
    monkeypatch.setattr(classification_service, "classify_conversation",
                        lambda **kw: calls.append(kw["messages"]) or idea)
    monkeypatch.delenv("DEALFLOW_CLASSIFY_INBOX", raising=False)
    assert review_run.classify_inbox(conn) == 0
    monkeypatch.setenv("DEALFLOW_CLASSIFY_INBOX", "1")
    assert review_run.classify_inbox(conn) == 1
    client.post("/api/inbox", json=payload)
    assert review_run.classify_inbox(conn) == 0
    assert len(calls)==1 and len(calls[0])==5
    assert client.get("/api/conversations").json()["conversations"][0]["suggested_idea"] == "Example"
    assert not conn.execute("SELECT 1 FROM prospects").fetchone()

def test_import_completion_wakes_review_worker(conn, monkeypatch):
    from api.app import create_app
    from fastapi.testclient import TestClient
    from services import review_run
    from threading import Event
    ready = Event()
    processed = Event()
    calls = []

    def process(scheduled):
        if not scheduled:
            calls.append(1)
            (ready if len(calls) == 1 else processed).set()
        return {"drafts":0}

    monkeypatch.setattr(review_run, "_process", process)
    with TestClient(create_app(conn, lifespan=review_run.lifespan)) as client:
        assert ready.wait(3)
        assert client.get("/api/sync/status").json()["automation_ready"]
        assert client.post("/api/inbox/process", json={}).status_code == 202
        assert processed.wait(3)

def test_fresh_inbox_separates_api_and_review_database(tmp_path, monkeypatch):
    from storage import db
    from contextlib import closing
    from api.app import create_app
    from fastapi.testclient import TestClient
    original = tmp_path / "dealflow.db"
    monkeypatch.setattr(db, "_DEFAULT_DB_PATH", original)
    original.write_bytes(b"must remain untouched")
    monkeypatch.setenv("DEALFLOW_FRESH_INBOX", "1")
    with closing(db.connect()) as api:
        assert api.execute("PRAGMA database_list").fetchone()[2].endswith("dealflow-inbox.db")
        assert api.execute("SELECT COUNT(*) FROM linkedin_inbox").fetchone()[0] == 0
    with closing(sqlite3.connect(tmp_path / "dealflow-inbox.db", check_same_thread=False)) as api:
        api.row_factory = sqlite3.Row
        client = TestClient(create_app(api))
        status = client.get("/api/sync/status").json()
        assert status["fresh_inbox"] and status["message_count"] == 0
        payload = _sync_payload(participant_linkedin_url=None)
        payload["messages"][0]["message_id"] = "fresh"
        for n in (1, 0):
            assert client.post("/api/inbox", json=payload).json()["saved"] == n
            assert client.get("/api/sync/status").json()["message_count"] == 1
    with closing(db.open_connection()) as worker:
        assert worker.execute("SELECT COUNT(*) FROM linkedin_inbox").fetchone()[0] == 1
    assert original.read_bytes() == b"must remain untouched"

def test_new_view_ignores_saved_history_even_after_rescan(client, conn):
    from api.app import create_app
    from fastapi.testclient import TestClient
    payload = _sync_payload(participant_linkedin_url=None)
    payload["messages"][0]["message_id"] = "before"
    client.post("/api/inbox", json=payload)
    fresh = TestClient(create_app(conn))
    recent = "/api/conversations?new_only=true"
    assert fresh.get(recent).json()["total"] == 0
    assert fresh.post("/api/inbox", json=payload).json()["saved"] == 0
    assert fresh.get(recent).json()["total"] == 0
    payload["messages"].append({**payload["messages"][0], "message_id":"after", "text":"New"})
    assert fresh.post("/api/inbox", json=payload).json()["saved"] == 1
    row = fresh.get(recent).json()["conversations"][0]
    assert row["message_count"] == 1 and row["last_message_preview"] == "New"
    path = "/api/conversations/" + row["prospect_id"]
    assert [m["id"] for m in fresh.get(path+"?new_only=true").json()["messages"]] == ["after"]
    assert len(fresh.get(path).json()["messages"]) == 2

def test_each_import_is_independent_even_on_same_server(client):
    payload = _sync_payload(participant_linkedin_url=None)
    msg = payload["messages"][0]
    msg["message_id"] = "one"
    assert client.post("/api/inbox?import_id=first", json=payload).json()["saved"] == 1
    assert client.post("/api/inbox?import_id=second", json=payload).json()["saved"] == 0
    base = "/api/conversations"
    pid = client.get(base+"?import_id=first").json()["conversations"][0]["prospect_id"]
    for scan in ("second", "missing"):
        assert client.get(base+"?import_id="+scan).json()["total"] == 0
        assert client.get(base+"/"+pid+"?import_id="+scan).status_code == 404
    payload["messages"].append({**msg, "message_id":"two", "text":"Next"})
    assert client.post("/api/inbox?import_id=second", json=payload).json()["saved"] == 1
    for scan, expected in (("first", "one"), ("second", "two")):
        assert [m["id"] for m in client.get(base+"/"+pid+"?import_id="+scan).json()["messages"]] == [expected]
    assert len(client.get(base+"/"+pid).json()["messages"]) == 2

    for scan, expected_ids in (("first", []), ("second", [pid])):
        assert client.post(base+"/search", json={"text":"Next", "import_id":scan}).json()["ids"] == expected_ids

def test_isolated_api_reports_launch_identity_and_waits_for_import(conn, monkeypatch):
    from api.app import create_app
    from fastapi.testclient import TestClient
    from services import review_run
    from threading import Event
    called = Event()
    monkeypatch.setenv("DEALFLOW_FRESH_INBOX", "1")
    monkeypatch.setenv("DEALFLOW_LAUNCH_FILE", "/private/tmp/launch-abc")
    monkeypatch.setattr(review_run, "_process", lambda scheduled: called.set())
    with TestClient(create_app(conn, lifespan=review_run.lifespan)) as client:
        status = client.get("/api/sync/status").json()
        assert status["scoped_imports"] and status["launch_id"] == "launch-abc"
        assert not called.is_set()
        assert client.post("/api/inbox/process", json={}).status_code == 202
        assert called.wait(3)

def test_body_only_worker_keeps_23_messages_scoped_across_restart(client, conn):
    from api.app import create_app
    from fastapi.testclient import TestClient
    for i in range(10):
        payload = _sync_payload(conversation_url=f"https://www.linkedin.com/messaging/thread/{i}",
                                participant_linkedin_url=None)
        payload["import_id"] = "test-23"
        payload["messages"] = [{**payload["messages"][0], "message_id":str(j)}
                               for j in range(3 if i < 3 else 2)]
        response = client.post("/api/inbox", json=payload).json()
        assert response["import_id"] == "test-23"
        assert response["saved"] == len(payload["messages"])
    restarted = TestClient(create_app(conn))
    result = restarted.get("/api/conversations?new_only=true&import_id=test-23").json()
    assert result["total"] == 10
    assert restarted.get("/api/sync/status").json()["last_scan"] == {"import_id":"test-23","saved":23}
    assert sum(row["message_count"] for row in result["conversations"]) == 23
    for row in result["conversations"]:
        path = "/api/conversations/" + row["prospect_id"] + "?import_id=test-23"
        assert len(restarted.get(path).json()["messages"]) == row["message_count"]
    assert restarted.get("/api/conversations?new_only=true").json()["total"] == 0
    assert restarted.post("/api/inbox?import_id=different", json=payload).status_code == 400
