"""Crash safety and clean manual restart tests (T23, issue #23).

An interrupted run (client crash, window closed, process death) must leave
no corrupt state: the run record is finalized with only committed writes,
a stuck ``running`` record is recovered by the next run, and that next
run's audit trail states it continued after an interruption with the
reason. Restart is always a fresh manual run — idempotent phases mean no
duplicate conversation records — approved-but-unexecuted actions survive
the crash, and uncertain / in-flight sends are never re-executed.
"""

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from linkedin.fake import FakeLinkedInClient
from schemas import IdeaReplyDrafts, PersonReplyDraft
from services import (
    approval_service,
    connection_service,
    daily_run_service,
    idea_service,
    identity_service,
    outreach_service,
    send_service,
)
from storage.db import connect
from storage.repositories import daily_runs as daily_runs_repo


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


class _QuietModel:
    """Fake model seam: an empty batch, so no real LLM call can ever run."""

    def with_structured_output(self, schema):
        return self

    def invoke(self, prompt):
        return IdeaReplyDrafts()


class FakeChain:
    def __init__(self, results):
        self._results = list(results)

    def invoke(self, prompt):
        return self._results.pop(0)


class FakeModel:
    def __init__(self, results=None):
        self.chain = FakeChain(list(results or []))

    def with_structured_output(self, schema):
        assert schema == IdeaReplyDrafts
        return self.chain


def _batch(*drafts):
    return IdeaReplyDrafts(
        drafts=[
            PersonReplyDraft(prospect_id=pid, message=msg) for pid, msg in drafts
        ]
    )


def _seed_prospect(conn, *, name, profile_url, domain):
    """Attach a fresh prospect to an Idea (INVITE_READY) for read/save tests."""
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


def _seed_ready_prospect(conn, *, name, profile_url, domain, idea_id=None):
    """Create a prospect and drive it to MESSAGE_READY (send-eligible)."""
    if idea_id is None:
        idea_id = idea_service.create_idea(conn, name="Idea", hypothesis="kill it")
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
    prospect_id = result["id"]
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hello there", language="en"
    )
    outreach_service.record_invitation_sent(
        conn, prospect_id=prospect_id, sent_by="alice"
    )
    connection_service.record_acceptance(
        conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
    )
    connection_service.mark_message_ready(conn, prospect_id=prospect_id)
    return idea_id, person_id, prospect_id


def _stage_and_approve(conn, *, client, content):
    """One full run stages a draft; the operator approves it. Returns draft id."""
    _seed_ready_prospect(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel(
        [_batch((conn.execute("SELECT id FROM prospects").fetchone()["id"], content))]
    )
    daily_run_service.run_daily(conn, client=client, model=model)
    pending = approval_service.list_pending(conn)
    assert len(pending) == 1
    approval_service.approve(conn, pending[0]["id"], actor="operator")
    return pending[0]["id"]


def _audit_rows(conn, action):
    return conn.execute(
        "SELECT entity_id, metadata FROM audit_events WHERE action = ? "
        "ORDER BY created_at, rowid",
        (action,),
    ).fetchall()


def _status(conn, draft_id):
    return conn.execute(
        "SELECT status FROM reply_drafts WHERE id = ?", (draft_id,)
    ).fetchone()["status"]


def _crash_in_send_phase(monkeypatch, message="browser window closed"):
    """Make the run die between the save and send phases."""

    def boom(*args, **kwargs):
        raise RuntimeError(message)

    monkeypatch.setattr(daily_run_service.send_service, "execute_approved", boom)


# --- AC1: an interrupted run leaves no corrupt state — the record is
# finalized (status, phase, reason, end time) and only committed writes
# are counted; nothing partial is counted as complete.


def test_crash_mid_run_finalizes_failed_record_with_committed_counts_only(
    conn, monkeypatch
):
    _seed_prospect(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    client = FakeLinkedInClient()
    _crash_in_send_phase(monkeypatch)

    with pytest.raises(RuntimeError, match="browser window closed"):
        daily_run_service.run_daily(conn, client=client, model=_QuietModel())

    # The run record is terminal and honest: failed at the send phase with
    # the reason and an end time — never left half-open.
    runs = daily_run_service.list_runs(conn)
    assert len(runs) == 1
    failed = runs[0]
    assert failed["status"] == "failed"
    assert failed["phase"] == "send"
    assert "browser window closed" in failed["stop_reason"]
    assert failed["ended_at"]

    # Only committed writes are counted: the two inbound replies saved in
    # the save phase (each its own committed transaction) — the crash adds
    # nothing, and no run is marked complete.
    assert failed["read_count"] == 4
    assert failed["write_count"] == 2
    assert failed["status"] != "completed"

    actions = [
        r["action"]
        for r in conn.execute(
            "SELECT action FROM audit_events WHERE entity_type = 'daily_run' "
            "ORDER BY created_at, rowid"
        )
    ]
    assert actions == [
        "daily_run_started",
        "daily_run_unmatched_participant",
        "daily_run_failed",
    ]


# --- AC2 + AC3: restart is a fresh manual run with zero duplicate
# records, and the NEXT run's audit record states it continued after the
# interruption, with the reason.


def test_restart_after_crash_is_idempotent_and_audits_continuation(
    conn, monkeypatch
):
    _seed_prospect(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    client = FakeLinkedInClient()

    # First run crashes mid-run (after the save phase committed its work).
    _crash_in_send_phase(monkeypatch, message="browser window closed")
    with pytest.raises(RuntimeError, match="browser window closed"):
        daily_run_service.run_daily(conn, client=client, model=_QuietModel())
    crashed = daily_run_service.list_runs(conn)[0]
    assert crashed["status"] == "failed"

    # The operator starts a fresh manual run: it runs from the first phase
    # and completes.
    monkeypatch.undo()
    second = daily_run_service.run_daily(conn, client=client, model=_QuietModel())
    assert second["status"] == "completed"
    assert second["id"] != crashed["id"]

    # No duplicate records: the same two inbound replies were read again
    # but absorbed by the existing source_event_key dedup.
    prospect_id = conn.execute("SELECT id FROM prospects LIMIT 1").fetchone()["id"]
    events = conn.execute(
        "SELECT content FROM conversation_events WHERE prospect_id = ? "
        "ORDER BY created_at, rowid",
        (prospect_id,),
    ).fetchall()
    assert [e["content"] for e in events] == [
        "Thanks for the invite — happy to chat.",
        "We are five people, all engineers.",
    ]
    assert second["write_count"] == 0

    # The next run's audit record states it continued after the
    # interruption, with the reason (the failed run's stop reason).
    rows = _audit_rows(conn, "daily_run_continued_after_interruption")
    assert len(rows) == 1
    assert rows[0]["entity_id"] == second["id"]
    meta = json.loads(rows[0]["metadata"])
    assert meta["interrupted_run_id"] == crashed["id"]
    assert meta["interrupted_phase"] == "send"
    assert "browser window closed" in meta["reason"]


# --- AC1 + AC3: a process death (no chance to finalize) leaves the run
# record stuck ``running``; the next run recovers it — marked stopped with
# the interruption reason — and audits the continuation.


def test_hard_crash_stuck_running_run_is_recovered_by_next_run(conn):
    _seed_prospect(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    # Simulate process death: the run record was created, work happened,
    # and the process vanished before any finalize could run.
    stuck = daily_runs_repo.create(conn, phase="save")
    conn.commit()

    client = FakeLinkedInClient()
    run = daily_run_service.run_daily(conn, client=client, model=_QuietModel())

    # The stuck record is no longer corrupt: stopped, with phase, reason,
    # and an end time — visible in run history as an interruption.
    recovered = daily_runs_repo.get_run(conn, stuck["id"])
    assert recovered["status"] == "stopped"
    assert recovered["phase"] == "save"
    assert recovered["stop_reason"] == "interrupted"
    assert recovered["ended_at"]

    # Audited on its own entity, and the new run's audit record states it
    # continued after the interruption with the reason.
    interrupted = _audit_rows(conn, "daily_run_interrupted")
    assert len(interrupted) == 1
    assert interrupted[0]["entity_id"] == stuck["id"]
    assert json.loads(interrupted[0]["metadata"])["reason"] == "interrupted"

    rows = _audit_rows(conn, "daily_run_continued_after_interruption")
    assert len(rows) == 1
    assert rows[0]["entity_id"] == run["id"]
    meta = json.loads(rows[0]["metadata"])
    assert meta["interrupted_run_id"] == stuck["id"]
    assert meta["reason"] == "interrupted"

    # The fresh run itself completed normally.
    assert run["status"] == "completed"


# --- AC4 (crash flavor): approved-but-unexecuted actions survive the
# crash and execute exactly once in the new run; the restart never
# duplicates them.


def test_approved_send_survives_crash_and_executes_exactly_once_on_restart(
    conn, monkeypatch
):
    client = FakeLinkedInClient()
    draft_id = _stage_and_approve(
        conn, client=client, content="How many quotes a week?"
    )

    # The run crashes before it reaches the send phase.
    _crash_in_send_phase(monkeypatch, message="window closed mid-run")
    with pytest.raises(RuntimeError, match="window closed mid-run"):
        daily_run_service.run_daily(conn, client=client, model=FakeModel([_batch()]))

    # The approval survived the crash, still executable, not expired.
    assert [d["id"] for d in approval_service.list_approved(conn)] == [draft_id]
    assert _status(conn, draft_id) == "approved"

    # Fresh manual restart: the approved send executes exactly once.
    monkeypatch.undo()
    run = daily_run_service.run_daily(conn, client=client, model=FakeModel([_batch()]))
    assert run["sent"] == [draft_id]
    assert run["uncertain"] == []
    assert len(client._sent_messages) == 1
    assert client._sent_messages[0]["content"] == "How many quotes a week?"
    assert _status(conn, draft_id) == "sent"


# --- AC4: an uncertain send (failed before verification) is never
# auto-retried by the restart run.


def test_uncertain_send_from_crashed_run_is_never_auto_retried(conn):
    client = FakeLinkedInClient()

    class FailingSendClient(FakeLinkedInClient):
        def send_message(self, conversation_id, text):
            raise RuntimeError("connection reset")

    failing = FailingSendClient()
    draft_id = _stage_and_approve(
        conn, client=client, content="How many quotes a week?"
    )

    # The send fails inside the run: uncertain, listed for the operator.
    run = daily_run_service.run_daily(
        conn, client=failing, model=FakeModel([_batch()])
    )
    assert run["uncertain"] == [draft_id]
    assert _status(conn, draft_id) == "uncertain"
    assert [u["id"] for u in send_service.list_uncertain(conn)] == [draft_id]

    # Restart: still uncertain, no second send, out of the executable set.
    again = daily_run_service.run_daily(conn, client=client, model=FakeModel([_batch()]))
    assert again["sent"] == [] and again["uncertain"] == []
    assert _status(conn, draft_id) == "uncertain"
    assert len(client._sent_messages) == 0
    assert approval_service.list_approved(conn) == []


# --- AC5: restart while a send is in flight (``sending`` marker from
# migration 0011) resolves it to a terminal state without re-sending.


def test_restart_resolves_in_flight_send_without_blind_resend(conn):
    client = FakeLinkedInClient()
    draft_id = _stage_and_approve(
        conn, client=client, content="How many quotes a week?"
    )
    # Process died with the durable in-flight marker committed and the
    # client call already out — verification never ran.
    conn.execute(
        "UPDATE reply_drafts SET status = 'sending' WHERE id = ?", (draft_id,)
    )
    conn.commit()
    client.send_message("conv-1", "How many quotes a week?")

    run = daily_run_service.run_daily(conn, client=client, model=FakeModel([_batch()]))

    # Resolved to a terminal state — uncertain (delivery never observed) —
    # and never blindly re-sent: still exactly one outbound message.
    assert run["sent"] == []
    assert _status(conn, draft_id) == "uncertain"
    assert len(client._sent_messages) == 1
    assert [u["id"] for u in send_service.list_uncertain(conn)] == [draft_id]
    meta = conn.execute(
        "SELECT metadata FROM audit_events "
        "WHERE entity_id = ? AND action = 'reply_draft_send_uncertain'",
        (draft_id,),
    ).fetchone()["metadata"]
    assert "interrupted" in meta

    # Later restarts keep their hands off it.
    again = daily_run_service.run_daily(conn, client=client, model=FakeModel([_batch()]))
    assert again["sent"] == [] and again["uncertain"] == []
    assert len(client._sent_messages) == 1
