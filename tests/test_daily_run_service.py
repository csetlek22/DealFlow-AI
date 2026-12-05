"""Daily Run service tests (T19, issue #19).

End-to-end coverage of the tracer-bullet run against the in-process fake
LinkedIn client and a temporary database: seeded conversations are read
through the seven-operation interface, saved exactly once via the existing
``source_event_key`` dedup, and the run records itself (status, phase,
stop reason, read/write counts).
"""

import json
import logging
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from linkedin.fake import FakeLinkedInClient
from schemas import IdeaReplyDrafts, PersonReplyDraft
from services import conversation_service, daily_run_service, idea_service, identity_service
from storage.db import connect


class _QuietModel:
    """Fake model seam: an empty batch, so no real LLM call can ever run."""

    def with_structured_output(self, schema):
        return self

    def invoke(self, prompt):
        return IdeaReplyDrafts()


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _seed_prospect(conn, *, name, profile_url, domain):
    idea_id = idea_service.create_idea(conn, name="Idea")
    org = identity_service.add_organization(conn, name=f"{name} Inc", domain=domain)
    person_id, _ = identity_service.add_person(
        conn, name=name, organization_id=org.id, linkedin_url=profile_url
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="INVITE_READY",
    )
    return result["id"]


def test_run_reads_seeded_conversations_and_saves_them_exactly_once(conn):
    prospect_id = _seed_prospect(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    client = FakeLinkedInClient()

    run = daily_run_service.run_daily(conn, client=client, model=_QuietModel())

    # The run completed and recorded every phase transition it reached.
    assert run["status"] == "completed"
    assert run["phase"] == "complete"
    assert run["stop_reason"] is None
    assert run["started_at"] and run["ended_at"]

    # Four messages were read across the two seeded conversations; the two
    # inbound replies for the matched prospect were saved once each (the
    # outbound message is not a reply). The unmatched conversation (John
    # Smith) was skipped without creating data.
    assert run["read_count"] == 4
    assert run["write_count"] == 2

    events = conversation_service.list_events(conn, prospect_id)
    assert [(e["direction"], e["content"]) for e in events] == [
        ("inbound", "Thanks for the invite — happy to chat."),
        ("inbound", "We are five people, all engineers."),
    ]
    assert all(e["source"] == "daily-run" for e in events)
    assert conn.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 1

    # The run record is visible in run history, newest first.
    runs = daily_run_service.list_runs(conn)
    assert [r["id"] for r in runs] == [run["id"]]
    assert runs[0]["status"] == "completed"


def test_unmatched_participants_are_flagged_for_manual_review(conn):
    """US14: a participant we cannot match is recorded visibly, not silently."""
    _seed_prospect(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )

    run = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=_QuietModel()
    )

    # The default inbox holds John Smith beside matched Jane: he is counted
    # on the run record and flagged in the audit trail, never dropped
    # without a trace (and no person/prospect is created for him).
    assert run["unmatched_count"] == 1
    rows = conn.execute(
        "SELECT entity_id, metadata FROM audit_events "
        "WHERE action = 'daily_run_unmatched_participant'"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["entity_id"] == run["id"]
    metadata = json.loads(rows[0]["metadata"])
    assert metadata["name"] == "John Smith"
    assert metadata["profile_url"] == "https://www.linkedin.com/in/john-smith"
    assert conn.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 1

    record = conn.execute(
        "SELECT unmatched_count FROM daily_runs WHERE id = ?", (run["id"],)
    ).fetchone()
    assert record["unmatched_count"] == 1
    assert daily_run_service.list_runs(conn)[0]["unmatched_count"] == 1


def test_re_run_is_idempotent_and_each_run_records_itself(conn):
    _seed_prospect(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    client = FakeLinkedInClient()

    first = daily_run_service.run_daily(conn, client=client, model=_QuietModel())
    second = daily_run_service.run_daily(conn, client=client, model=_QuietModel())

    # The re-run reads the same messages but creates nothing new: the
    # existing source_event_key dedup absorbs every message.
    assert first["read_count"] == second["read_count"] == 4
    assert first["write_count"] == 2
    assert second["write_count"] == 0
    assert second["status"] == "completed"

    prospect_id = conn.execute("SELECT id FROM prospects LIMIT 1").fetchone()["id"]
    events = conversation_service.list_events(conn, prospect_id)
    assert len(events) == 2

    # Both runs are in the history, each with its own record.
    runs = daily_run_service.list_runs(conn)
    assert {r["id"] for r in runs} == {first["id"], second["id"]}
    assert all(r["status"] == "completed" for r in runs)


def test_read_cap_hard_stops_with_phase_reason_and_time_logged(conn, caplog):
    _seed_prospect(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    _seed_prospect(
        conn,
        name="John Smith",
        profile_url="https://www.linkedin.com/in/john-smith",
        domain="johnsmith.example",
    )
    conversations = [
        {
            "conversation_id": "conv-1",
            "participant_name": "Jane Doe",
            "profile_url": "https://www.linkedin.com/in/jane-doe",
            "messages": [
                {
                    "message_id": "m-1",
                    "direction": "inbound",
                    "content": "Hello there",
                    "sent_at": "2026-12-01T09:00:00+00:00",
                }
            ],
        },
        {
            "conversation_id": "conv-2",
            "participant_name": "John Smith",
            "profile_url": "https://www.linkedin.com/in/john-smith",
            "messages": [
                {
                    "message_id": "m-2",
                    "direction": "inbound",
                    "content": "And hello to you",
                    "sent_at": "2026-12-02T09:00:00+00:00",
                }
            ],
        },
    ]
    client = FakeLinkedInClient(conversations=conversations)

    with caplog.at_level(logging.WARNING, logger="services.daily_run_service"):
        run = daily_run_service.run_daily(conn, client=client, read_cap=1, model=_QuietModel())

    # The run stopped at the cap: one message read, one saved, second
    # conversation never touched.
    assert run["status"] == "stopped"
    assert run["stop_reason"] == "read-cap-reached"
    assert run["phase"] == "read-messages"
    assert run["ended_at"]
    assert run["read_count"] == 1
    assert run["write_count"] == 1
    assert "messages:conv-2" not in client.read_log

    # The hard stop was logged with phase, reason, and time.
    stops = [r for r in caplog.records if r.getMessage() == "daily run hard stop"]
    assert stops, [r.getMessage() for r in caplog.records]
    record = stops[-1]
    assert record.phase == "read-messages"
    assert record.reason == "read-cap-reached"
    assert record.at


def test_unauthenticated_session_hard_stops_before_any_read(conn):
    client = FakeLinkedInClient(authenticated=False)

    run = daily_run_service.run_daily(conn, client=client, model=_QuietModel())

    assert run["status"] == "stopped"
    assert run["stop_reason"] == "session-not-authenticated"
    assert run["phase"] == "session"
    assert run["ended_at"]
    assert run["read_count"] == 0
    assert run["write_count"] == 0
    assert client.read_log == []


def _conversation(i, *, messages=1):
    """One fake inbox conversation for participant ``i`` (unmatched is fine)."""
    return {
        "conversation_id": f"conv-{i}",
        "participant_name": f"Contact {i}",
        "profile_url": f"https://www.linkedin.com/in/contact-{i}",
        "messages": [
            {
                "message_id": f"m-{i}-{j}",
                "direction": "inbound",
                "content": f"Hello there {j}",
                "sent_at": "2026-12-02T09:00:00+00:00",
            }
            for j in range(messages)
        ],
    }


@pytest.mark.parametrize(
    "session_state,expected_reason",
    [
        ("challenge", "session-challenge"),
        ("restricted", "session-restricted"),
        ("logged-out", "session-not-authenticated"),
    ],
)
def test_session_security_states_hard_stop_the_run(
    conn, caplog, session_state, expected_reason
):
    """US4/US5: the client's own session state is a logged hard stop.

    CAPTCHA/identity challenge, account restriction, and a forced logout/
    login redirect are detected inside the existing ``session_status()``
    contract (its richer state enum) and stop the run at the session phase —
    never a generic failure, never a read.
    """
    _seed_prospect(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    client = FakeLinkedInClient(session_state=session_state)

    with caplog.at_level(logging.WARNING, logger="services.daily_run_service"):
        run = daily_run_service.run_daily(conn, client=client, model=_QuietModel())

    assert run["status"] == "stopped"
    assert run["stop_reason"] == expected_reason
    assert run["phase"] == "session"
    assert run["read_count"] == 0
    assert client.read_log == []
    record = conn.execute(
        "SELECT status, stop_reason, phase, ended_at FROM daily_runs"
    ).fetchone()
    assert record["status"] == "stopped"
    assert record["stop_reason"] == expected_reason
    assert record["phase"] == "session"
    assert record["ended_at"]

    # Logged with phase, reason, and time.
    stops = [r for r in caplog.records if r.getMessage() == "daily run hard stop"]
    assert stops, [r.getMessage() for r in caplog.records]
    assert stops[-1].phase == "session"
    assert stops[-1].reason == expected_reason
    assert stops[-1].at


class _UnreadableClient(FakeLinkedInClient):
    """Fake whose conversation reads always raise (a page we cannot parse)."""

    def read_messages(self, conversation_id):
        raise KeyError(f"no such conversation: {conversation_id}")


class _FlakyReadClient(FakeLinkedInClient):
    """Fake that fails reads only for the given conversation ids."""

    def __init__(self, *, fail_ids=(), **kwargs):
        super().__init__(**kwargs)
        self._fail_ids = set(fail_ids)

    def read_messages(self, conversation_id):
        if conversation_id in self._fail_ids:
            raise KeyError(f"no such conversation: {conversation_id}")
        return super().read_messages(conversation_id)


def test_three_consecutive_read_failures_hard_stop_the_run(conn, caplog):
    """Three selector/parse failures in a row: stop hard, don't grind on."""
    client = _UnreadableClient(conversations=[_conversation(i) for i in range(1, 5)])

    with caplog.at_level(logging.WARNING, logger="services.daily_run_service"):
        run = daily_run_service.run_daily(conn, client=client, model=_QuietModel())

    assert run["status"] == "stopped"
    assert run["stop_reason"] == "repeated-parse-failure"
    assert run["phase"] == "read-messages"
    assert run["read_count"] == 0
    stops = [r for r in caplog.records if r.getMessage() == "daily run hard stop"]
    assert stops, [r.getMessage() for r in caplog.records]
    assert stops[-1].phase == "read-messages"
    assert stops[-1].reason == "repeated-parse-failure"
    assert stops[-1].at
    record = conn.execute("SELECT status, stop_reason FROM daily_runs").fetchone()
    assert record["status"] == "stopped"
    assert record["stop_reason"] == "repeated-parse-failure"


def test_read_failure_streak_resets_after_a_successful_read(conn):
    """Consecutive means consecutive: one good read clears the streak."""
    client = _FlakyReadClient(
        conversations=[_conversation(i) for i in range(1, 5)],
        fail_ids={"conv-1", "conv-2", "conv-4"},
    )

    run = daily_run_service.run_daily(conn, client=client, model=_QuietModel())

    # fail, fail, success (reset), fail: never three in a row — the run
    # finishes and only the successful conversation's messages are saved.
    assert run["status"] == "completed"
    assert run["read_count"] == 1


class _GhostModel:
    """Fake model that always answers for a prospect outside the batch."""

    def with_structured_output(self, schema):
        return self

    def invoke(self, prompt):
        return IdeaReplyDrafts(
            drafts=[PersonReplyDraft(prospect_id="ghost-prospect", message="Hello")]
        )


def test_three_consecutive_malformed_batches_hard_stop_the_run(conn):
    """Three parse failures in a row: stop the draft phase with a reason."""
    for i in range(1, 4):
        _seed_prospect(
            conn,
            name=f"Contact {i}",
            profile_url=f"https://www.linkedin.com/in/contact-{i}",
            domain=f"contact{i}.example",
        )
    client = FakeLinkedInClient(conversations=[_conversation(i) for i in range(1, 4)])

    run = daily_run_service.run_daily(conn, client=client, model=_GhostModel())

    assert run["status"] == "stopped"
    assert run["stop_reason"] == "repeated-parse-failure"
    assert run["phase"] == "draft"
    assert run["drafts"] == {}
    assert len(run["draft_errors"]) == 3
    assert conn.execute("SELECT COUNT(*) FROM reply_drafts").fetchone()[0] == 0
    record = conn.execute("SELECT status, stop_reason, phase FROM daily_runs").fetchone()
    assert record["status"] == "stopped"
    assert record["stop_reason"] == "repeated-parse-failure"
    assert record["phase"] == "draft"


def test_run_lifecycle_writes_audit_rows(conn):
    _seed_prospect(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    client = FakeLinkedInClient()

    run = daily_run_service.run_daily(conn, client=client, model=_QuietModel())

    rows = conn.execute(
        "SELECT action, entity_type, entity_id, actor FROM audit_events "
        "WHERE entity_type = 'daily_run' ORDER BY rowid"
    ).fetchall()
    assert [r["action"] for r in rows] == [
        "daily_run_started",
        "daily_run_unmatched_participant",
        "daily_run_completed",
    ]
    assert all(r["entity_id"] == run["id"] for r in rows)
    assert all(r["actor"] == "user" for r in rows)
