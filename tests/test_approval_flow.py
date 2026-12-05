"""Rules gate + approval flow tests (T21, issue #21).

The operator holds the single gate: only rule-passing drafts become pending
approvals, every decision is audited append-only, approvals persist in SQLite
and execute nothing (no outbound send exists in this ticket). Tested
end-to-end at the ``daily_run_service.run_daily`` / ``approval_service``
seams with the fake LinkedIn client, a fake structured-output model, and a
temporary file database.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from linkedin.fake import FakeLinkedInClient
from domain.connection_state import InvalidTransition
from schemas import IdeaReplyDrafts, PersonReplyDraft
from services import (
    approval_service,
    connection_service,
    conversation_service,
    daily_run_service,
    idea_service,
    identity_service,
    outreach_service,
)
from storage.db import connect


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


class FakeChain:
    """Returns canned batches in order; each result may be an exception."""

    def __init__(self, results):
        self._results = list(results)
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        if not self._results:
            raise IndexError("no more fake results")
        item = self._results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeModel:
    """A fake chat model exposing ``with_structured_output(...).invoke(...)``."""

    def __init__(self, results=None):
        self.chain = FakeChain(list(results or []))

    def with_structured_output(self, schema):
        assert schema is IdeaReplyDrafts
        return self.chain


def _batch(*drafts):
    return IdeaReplyDrafts(
        drafts=[
            PersonReplyDraft(prospect_id=pid, message=msg) for pid, msg in drafts
        ]
    )


def _seed(
    conn, *, name, profile_url, domain, idea_name="Idea", state="MESSAGE_READY",
    idea_id=None,
):
    """Create a prospect attached to an Idea and drive it to ``state``.

    ``MESSAGE_READY`` is the earliest state where the funnel allows an outbound
    reply (the staging/approval gate reuses that guard), reached through the
    real services: note -> invitation -> acceptance -> message-ready.
    """
    if idea_id is None:
        idea_id = idea_service.create_idea(conn, name=idea_name, hypothesis="kill it")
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
    if state == "MESSAGE_READY":
        return idea_id, person_id, prospect_id
    # Any later state starts from an outbound message + their reply.
    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="outbound",
        content="Hi, quick question about your workflow.",
        source_event_key=f"drive-out:{prospect_id}",
    )
    if state == "AWAITING_REPLY":
        return idea_id, person_id, prospect_id
    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="Yes, we struggle with exactly that.",
        source_event_key=f"drive-in:{prospect_id}",
    )
    assert state == "DISCOVERY_ACTIVE"
    return idea_id, person_id, prospect_id


def _audit_actions(conn):
    return [
        row["action"]
        for row in conn.execute("SELECT action FROM audit_events ORDER BY created_at")
    ]


# --- AC: DNC-blocked and escalated people never reach the approval stage ---


def test_dnc_person_is_never_staged_as_a_pending_approval(conn):
    idea_id, person_id, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    identity_service.block_person(conn, person_id=person_id)
    model = FakeModel([_batch((prospect_id, "How many quotes a week?"))])

    run = daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=model)

    assert run["status"] == "completed"
    # Nothing staged for the blocked person: no proposed row, no approval.
    rows = conn.execute(
        "SELECT status FROM reply_drafts WHERE prospect_id = ?", (prospect_id,)
    ).fetchall()
    assert rows == []
    assert approval_service.list_pending(conn) == []
    # Never silently skipped: the refusal is recorded for operator review.
    assert "reply_draft_blocked" in _audit_actions(conn)


def test_funnel_state_machine_blocks_staging_for_non_outbound_states(conn):
    # INVITE_READY: the funnel does not record outbound from here, so no draft
    # may become a pending approval (existing guard, reused).
    idea_id = idea_service.create_idea(conn, name="Idea", hypothesis="kill it")
    org = identity_service.add_organization(conn, name="Acme Inc", domain="acme.example")
    person_id, _ = identity_service.add_person(
        conn, name="Jane Doe", organization_id=org.id,
        linkedin_url="https://www.linkedin.com/in/jane-doe",
    )
    result = identity_service.attach_person_to_idea(
        conn, idea_id=idea_id, organization_id=org.id,
        person_id=person_id, state="INVITE_READY",
    )
    prospect_id = result["id"]
    model = FakeModel([_batch((prospect_id, "Hello there"))])

    run = daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=model)

    assert run["status"] == "completed"
    assert run["drafts"].get(idea_id, []) == []
    assert approval_service.list_pending(conn) == []
    assert "reply_draft_blocked" in _audit_actions(conn)


def test_escalated_conversation_never_reaches_the_approval_stage(conn):
    idea_id, person_id, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="Can you please give me a price for 3 hours?",
        source_event_key="escalate-in",
    )
    model = FakeModel([_batch((prospect_id, "Sure — what's your budget?"))])

    run = daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=model)

    assert run["status"] == "completed"
    row = conn.execute(
        "SELECT id, status, escalation_reason FROM reply_drafts "
        "WHERE prospect_id = ?",
        (prospect_id,),
    ).fetchone()
    assert row["status"] == "escalated"
    # It is not an approval: it never shows up as pending, and cannot be approved.
    assert approval_service.list_pending(conn) == []
    with pytest.raises(InvalidTransition):
        approval_service.approve(conn, row["id"])


def test_approval_persists_across_restart_and_sends_nothing(conn, tmp_path):
    db_path = str(tmp_path / "dealflow.db")
    _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel(
        [
            _batch(
                (
                    conn.execute("SELECT id FROM prospects").fetchone()["id"],
                    "How many quotes a week?",
                )
            )
        ]
    )
    client = FakeLinkedInClient()
    daily_run_service.run_daily(conn, client=client, model=model)

    pending = approval_service.list_pending(conn)
    assert len(pending) == 1
    assert pending[0]["person_name"] == "Jane Doe"
    assert pending[0]["content"] == "How many quotes a week?"

    approved = approval_service.approve(conn, pending[0]["id"], actor="operator")
    assert approved["status"] == "approved"
    assert approved["approved_at"]
    assert client._sent_messages == []  # no outbound action exists in this ticket

    # Restart the process: the decision lives in SQLite, not in memory.
    conn.close()
    conn2 = connect(db_path)
    try:
        row = conn2.execute(
            "SELECT status, approved_at FROM reply_drafts WHERE id = ?",
            (pending[0]["id"],),
        ).fetchone()
        assert row["status"] == "approved"
        assert row["approved_at"]
        decided = conn2.execute(
            "SELECT actor, action, metadata FROM audit_events "
            "WHERE entity_id = ? ORDER BY created_at",
            (pending[0]["id"],),
        ).fetchall()
        assert [r["action"] for r in decided] == ["reply_draft_approved"]
        assert decided[0]["actor"] == "operator"
        # Only approved, non-stale drafts are executable — and only a later
        # run would consume them; nothing ran on approval.
        assert [d["id"] for d in approval_service.list_approved(conn2)] == [
            pending[0]["id"]
        ]
        assert conn2.execute(
            "SELECT COUNT(*) AS c FROM conversation_events"
        ).fetchone()["c"] > 0  # baseline: reads happened during the run only
    finally:
        conn2.close()


def test_approve_is_refused_when_the_person_becomes_blocked_after_staging(conn):
    _, person_id, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel([_batch((prospect_id, "How many quotes a week?"))])
    daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=model)
    pending = approval_service.list_pending(conn)
    assert len(pending) == 1

    # The operator blocks the person between staging and approval.
    identity_service.block_person(conn, person_id=person_id)

    with pytest.raises(approval_service.ApprovalBlocked):
        approval_service.approve(conn, pending[0]["id"], actor="operator")

    row = conn.execute(
        "SELECT status FROM reply_drafts WHERE id = ?", (pending[0]["id"],)
    ).fetchone()
    assert row["status"] == "proposed"  # never approved, still visible as pending
    assert approval_service.list_pending(conn)
    assert "reply_draft_approval_blocked" in _audit_actions(conn)


# --- per-message decisions: edit / reject / expire, each audited ---


def test_edit_replaces_the_pending_draft_and_still_needs_approval(conn):
    _, _, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel([_batch((prospect_id, "How many quotes a week?"))])
    daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=model)
    pending = approval_service.list_pending(conn)
    assert len(pending) == 1
    first_id = pending[0]["id"]

    edited = approval_service.edit(
        conn, first_id, content="Hand-rewritten ask", actor="operator"
    )

    assert edited["status"] == "proposed"
    assert edited["draft_version"] == 2
    assert edited["content"] == "Hand-rewritten ask"
    old = conn.execute(
        "SELECT status, content FROM reply_drafts WHERE id = ?", (first_id,)
    ).fetchone()
    assert old["status"] == "replaced"  # content is never rewritten in place
    assert old["content"] == "How many quotes a week?"
    queue = approval_service.list_pending(conn)
    assert [q["content"] for q in queue] == ["Hand-rewritten ask"]
    assert "reply_draft_edited" in _audit_actions(conn)

    approved = approval_service.approve(conn, edited["id"], actor="operator")
    assert approved["status"] == "approved"


def test_reject_records_one_visible_decision_and_ends_the_review(conn):
    _, _, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel([_batch((prospect_id, "How many quotes a week?"))])
    daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=model)
    draft_id = approval_service.list_pending(conn)[0]["id"]

    rejected = approval_service.reject(conn, draft_id, actor="operator")

    assert rejected["status"] == "rejected"
    assert approval_service.list_pending(conn) == []
    assert approval_service.list_approved(conn) == []
    with pytest.raises(InvalidTransition):
        approval_service.approve(conn, draft_id, actor="operator")
    actions = _audit_actions(conn)
    assert "reply_draft_rejected" in actions
    assert actions.count("reply_draft_rejected") == 1


def test_operator_can_expire_a_pending_draft(conn):
    _, _, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel([_batch((prospect_id, "How many quotes a week?"))])
    daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=model)
    draft_id = approval_service.list_pending(conn)[0]["id"]

    expired = approval_service.expire(conn, draft_id, actor="operator")

    assert expired["status"] == "expired"
    assert approval_service.list_pending(conn) == []
    assert "reply_draft_expired" in _audit_actions(conn)


def test_bulk_approve_skips_nothing_silently(conn):
    idea_id, person_a, prospect_a = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    _, _, prospect_b = _seed(
        conn,
        name="John Smith",
        profile_url="https://www.linkedin.com/in/john-smith",
        domain="smithlog.example",
        idea_id=idea_id,
    )
    model = FakeModel(
        [
            _batch(
                (prospect_a, "How many quotes a week?"),
                (prospect_b, "What prompted you to look?"),
            )
        ]
    )
    daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=model)
    queue = approval_service.list_pending(conn)
    assert len(queue) == 2
    by_prospect = {q["prospect_id"]: q["id"] for q in queue}

    # One of the two becomes blocked between staging and the bulk decision.
    identity_service.block_person(conn, person_id=person_a)

    result = approval_service.bulk_approve(
        conn, [by_prospect[prospect_a], by_prospect[prospect_b]], actor="operator"
    )

    assert result["approved"] == [by_prospect[prospect_b]]
    assert [b["draft_id"] for b in result["blocked"]] == [by_prospect[prospect_a]]
    assert result["blocked"][0]["reason"]
    # The refused one is still pending and visibly audited, never skipped.
    statuses = dict(
        conn.execute("SELECT id, status FROM reply_drafts").fetchall()
    )
    assert statuses[by_prospect[prospect_a]] == "proposed"
    assert statuses[by_prospect[prospect_b]] == "approved"
    assert "reply_draft_approval_blocked" in _audit_actions(conn)
    assert "reply_draft_approved" in _audit_actions(conn)


# --- AC: approvals older than 7 days revert to pending and cannot execute ---


def test_approval_expires_after_seven_days_back_to_pending(conn):
    _, _, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel([_batch((prospect_id, "How many quotes a week?"))])
    daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=model)
    draft_id = approval_service.list_pending(conn)[0]["id"]

    decided_at = "2026-12-04T12:00:00+00:00"
    approval_service.approve(conn, draft_id, actor="operator", now=decided_at)

    # Fresh at day 6: still the single executable draft.
    day6 = "2026-12-10T12:00:00+00:00"
    assert [d["id"] for d in approval_service.list_approved(conn, now=day6)] == [
        draft_id
    ]

    # Day 8: the approval can no longer execute, even before it is reverted.
    day8 = "2026-12-12T12:00:00+00:00"
    assert approval_service.list_approved(conn, now=day8) == []

    reverted = approval_service.expire_stale(conn, now=day8, actor="system")
    assert reverted == 1

    row = conn.execute(
        "SELECT status, approved_at FROM reply_drafts WHERE id = ?",
        (draft_id,),
    ).fetchone()
    assert row["status"] == "proposed"  # back to pending
    assert row["approved_at"] is None
    # It is pending again — the operator must re-approve before anything runs.
    assert [q["id"] for q in approval_service.list_pending(conn)] == [draft_id]
    assert approval_service.list_approved(conn, now=day8) == []
    assert "reply_draft_approval_expired" in _audit_actions(conn)

    # Idempotent: a second sweep finds nothing stale.
    assert approval_service.expire_stale(conn, now=day8, actor="system") == 0


def test_a_new_run_reverts_stale_approvals_before_treating_them_as_executable(
    conn,
):
    _, _, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel([_batch((prospect_id, "How many quotes a week?"))])
    daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=model)
    draft_id = approval_service.list_pending(conn)[0]["id"]
    # Approved two weeks ago: long past the 7-day TTL.
    approval_service.approve(
        conn, draft_id, actor="operator", now="2026-11-20T12:00:00+00:00"
    )
    assert [d["id"] for d in approval_service.list_approved(conn)] == []

    daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=FakeModel([IdeaReplyDrafts()])
    )

    row = conn.execute(
        "SELECT status, approved_at FROM reply_drafts WHERE id = ?",
        (draft_id,),
    ).fetchone()
    assert row["status"] == "proposed"  # back to pending, awaiting re-approval
    assert row["approved_at"] is None
    assert [q["id"] for q in approval_service.list_pending(conn)] == [draft_id]
    assert "reply_draft_approval_expired" in _audit_actions(conn)


# --- AC: write cap enforced (the browser-side mutation caps stay a
# configuration backstop for the browser-backed client, not this gate) ---


def test_write_cap_hard_stops_the_run_before_anything_more_is_written(conn):
    _, _, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel([_batch((prospect_id, "How many quotes a week?"))])

    # Jane's seeded conversation has exactly two inbound replies.
    run = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=model, write_cap=2
    )

    assert run["status"] == "stopped"
    assert run["stop_reason"] == "write-cap-reached"
    assert run["write_count"] == 2
    assert run["drafts"] == {}  # a stopped run stages nothing
    assert approval_service.list_pending(conn) == []
    record = conn.execute(
        "SELECT status, stop_reason, phase FROM daily_runs"
    ).fetchone()
    assert record["status"] == "stopped"
    assert record["stop_reason"] == "write-cap-reached"


def test_drafts_count_toward_the_write_cap(conn):
    _, _, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel([_batch((prospect_id, "How many quotes a week?"))])

    # Two saved replies + one staged draft = exactly the budget of three.
    run = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=model, write_cap=3
    )

    assert run["status"] == "completed"
    assert run["write_count"] == 3
    assert len(approval_service.list_pending(conn)) == 1


def test_one_ideas_batch_cannot_overshoot_the_write_cap(conn):
    """The cap is enforced inside the staging loop, not just between Ideas."""
    idea_id, _, jane = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    _, _, john = _seed(
        conn,
        name="John Smith",
        idea_id=idea_id,
        profile_url="https://www.linkedin.com/in/john-smith",
        domain="johnsmith.example",
    )
    model = FakeModel(
        [_batch((jane, "How many quotes a week?"), (john, "What does your team use?"))]
    )

    # Jane's conversation saves two replies, John's one: three of the four
    # writes are spent on reads, so only one draft fits in this Idea's batch
    # of two. The second draft must not push the run past the cap.
    run = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=model, write_cap=4
    )

    assert run["status"] == "stopped"
    assert run["stop_reason"] == "write-cap-reached"
    assert run["phase"] == "draft"
    assert run["write_count"] == 4  # 3 saved replies + 1 staged draft
    assert len(approval_service.list_pending(conn)) == 1
    record = conn.execute(
        "SELECT status, stop_reason, phase, write_count FROM daily_runs"
    ).fetchone()
    assert record["status"] == "stopped"
    assert record["stop_reason"] == "write-cap-reached"
    assert record["phase"] == "draft"
    assert record["write_count"] == 4


def test_write_cap_must_be_positive(conn):
    with pytest.raises(ValueError):
        daily_run_service.run_daily(
            conn, client=FakeLinkedInClient(), model=None, write_cap=0
        )


# --- AC: pending approvals are visible on the Daily Run page with
# per-message approve/edit (plus reject/expire) actions ---


def test_daily_run_page_shows_pending_approvals_and_approves_from_there(
    tmp_path, monkeypatch
):
    db_path = str(tmp_path / "dealflow.db")
    seed_conn = connect(db_path)
    try:
        _, _, prospect_id = _seed(
            seed_conn,
            name="Jane Doe",
            profile_url="https://www.linkedin.com/in/jane-doe",
            domain="janedoe.example",
        )
        model = FakeModel([_batch((prospect_id, "How many quotes a week?"))])
        daily_run_service.run_daily(
            seed_conn, client=FakeLinkedInClient(), model=model
        )
    finally:
        seed_conn.close()

    import storage.db as db_module

    import ui.daily_run as page

    monkeypatch.setattr(page, "connect", lambda: db_module.connect(db_path))

    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(SRC / "pages" / "7_Daily_Run.py"))
    at.run()

    assert not at.exception
    assert any("Pending approvals" in h.value for h in at.subheader)
    labels = [b.label for b in at.button]
    assert "Approve" in labels
    assert "Save edit" in labels
    assert "Reject" in labels
    # Full per-person context is on screen: who, what, and the message.
    shown = " ".join(
        [m.value for m in at.markdown] + [t.value for t in at.text]
    )
    assert "Jane Doe" in shown
    assert "How many quotes a week?" in shown

    # The operator approves from the page; the decision lands in SQLite.
    [b for b in at.button if b.label == "Approve"][0].click().run()
    assert not at.exception
    conn = db_module.connect(db_path)
    try:
        row = conn.execute(
            "SELECT status, approved_at FROM reply_drafts"
        ).fetchone()
        actions = [
            r["action"]
            for r in conn.execute(
                "SELECT action FROM audit_events WHERE entity_type = 'reply_draft'"
            )
        ]
    finally:
        conn.close()
    assert row["status"] == "approved"
    assert row["approved_at"]
    assert actions == ["reply_draft_approved"]


def test_daily_run_page_renders_empty_approval_queue(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    connect(db_path).close()

    import storage.db as db_module

    import ui.daily_run as page

    monkeypatch.setattr(page, "connect", lambda: db_module.connect(db_path))

    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(SRC / "pages" / "7_Daily_Run.py"))
    at.run()

    assert not at.exception
    assert any("Pending approvals" in h.value for h in at.subheader)
    assert not [b for b in at.button if b.label == "Approve"]
