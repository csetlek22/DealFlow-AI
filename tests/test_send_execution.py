"""Execute-approved-sends tests (T22, issue #22).

The executor seam is ``daily_run_service.run_daily`` with the injected fake
LinkedIn client: an operator-approved draft is sent during a run, one at a
time, and delivery is proven only by reading the conversation back in the
same run. Verified sends land as ``sent``; anything unverified is marked
``uncertain`` and is never retried by any later run (durable state in
``reply_drafts``), so no message can be sent twice — including across a
crash and restart. Tested end-to-end with a temporary file database.
"""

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


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


class FakeChain:
    def __init__(self, results):
        self._results = list(results)
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        if not self._results:
            raise IndexError("no more fake results")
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


def _seed(conn, *, name, profile_url, domain, idea_id=None):
    """Create a prospect attached to an Idea and drive it to MESSAGE_READY."""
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


def _stage_and_approve(conn, *, client, content, profile_url, name, domain):
    """One full run stages a draft; the operator approves it. Returns draft id."""
    _, _, prospect_id = _seed(
        conn, name=name, profile_url=profile_url, domain=domain
    )
    model = FakeModel([_batch((prospect_id, content))])
    daily_run_service.run_daily(conn, client=client, model=model)
    pending = approval_service.list_pending(conn)
    assert len(pending) == 1
    approval_service.approve(conn, pending[0]["id"], actor="operator")
    return pending[0]["id"]


def _audit_actions(conn):
    return [
        row["action"]
        for row in conn.execute(
            "SELECT action FROM audit_events ORDER BY created_at, rowid"
        )
    ]


def _status(conn, draft_id):
    return conn.execute(
        "SELECT status FROM reply_drafts WHERE id = ?", (draft_id,)
    ).fetchone()["status"]


class DropSendClient(FakeLinkedInClient):
    """A client whose send call 'succeeds' but nothing lands in the thread:
    the forced-mismatch case — read-back will not find the text."""

    def send_message(self, conversation_id, text):
        message = super().send_message(conversation_id, text)
        # Remove the persisted copy so the conversation never shows it.
        for conversation in self._conversations:
            if conversation["conversation_id"] == conversation_id:
                conversation["messages"] = [
                    m for m in conversation["messages"]
                    if m["message_id"] != message["message_id"]
                ]
        return message


# --- AC: happy path — approved send executes during a run and is confirmed
# only by reading the conversation back ---


def test_approved_send_executes_in_a_run_and_is_verified_by_read_back(conn):
    client = FakeLinkedInClient()
    draft_id = _stage_and_approve(
        conn,
        client=client,
        content="How many quotes a week?",
        profile_url="https://www.linkedin.com/in/jane-doe",
        name="Jane Doe",
        domain="janedoe.example",
    )

    run = daily_run_service.run_daily(
        conn, client=client, model=FakeModel([_batch()])
    )

    assert run["status"] == "completed"
    assert run["sent"] == [draft_id]
    # Exactly one outbound message went through the client, one at a time.
    assert len(client._sent_messages) == 1
    assert client._sent_messages[0]["content"] == "How many quotes a week?"
    # The read-back observed it: the conversation itself now holds it.
    messages = client.read_messages("conv-1")
    assert any(
        m["direction"] == "outbound" and m["content"] == "How many quotes a week?"
        for m in messages
    )
    # Durable marker: the draft left the executable set for good.
    assert _status(conn, draft_id) == "sent"
    assert approval_service.list_approved(conn) == []
    # The send counted as a write of this run, and it was audited.
    assert run["write_count"] == 1
    actions = _audit_actions(conn)
    assert "reply_draft_sent" in actions
    assert "reply_draft_send_started" in actions


# --- AC: write-then-read-back; a mismatch marks uncertain, lists it for the
# operator, and no later run ever retries it ---


def test_forced_mismatch_marks_uncertain_lists_it_and_never_retries(conn):
    client = DropSendClient()
    draft_id = _stage_and_approve(
        conn,
        client=client,
        content="How many quotes a week?",
        profile_url="https://www.linkedin.com/in/jane-doe",
        name="Jane Doe",
        domain="janedoe.example",
    )

    run = daily_run_service.run_daily(conn, client=client, model=FakeModel([_batch()]))

    assert run["uncertain"] == [draft_id]
    assert run["sent"] == []
    assert _status(conn, draft_id) == "uncertain"
    # The client-side call happened, but nothing was observed: not sent.
    assert len(client._sent_messages) == 1
    # It is listed for the operator with full context...
    uncertain = send_service.list_uncertain(conn)
    assert [u["id"] for u in uncertain] == [draft_id]
    assert uncertain[0]["person_name"] == "Jane Doe"
    assert uncertain[0]["content"] == "How many quotes a week?"
    assert uncertain[0]["idea_name"] == "Idea"
    assert "reply_draft_send_uncertain" in _audit_actions(conn)
    # ...and no later run ever retries it: still uncertain, no second send.
    second = daily_run_service.run_daily(
        conn, client=client, model=FakeModel([_batch()])
    )
    assert second["uncertain"] == []
    assert second["sent"] == []
    assert len(client._sent_messages) == 1
    assert _status(conn, draft_id) == "uncertain"
    # It is out of the executable set, so it can never be picked up again.
    assert approval_service.list_approved(conn) == []


# --- AC: no duplicate sends across crash-and-restart — the durable marker
# is committed before the client call, so a stranded send is recovered as
# uncertain and never executed again ---


def test_crash_between_send_and_verification_never_resends(conn):
    client = FakeLinkedInClient()
    draft_id = _stage_and_approve(
        conn,
        client=client,
        content="How many quotes a week?",
        profile_url="https://www.linkedin.com/in/jane-doe",
        name="Jane Doe",
        domain="janedoe.example",
    )
    # Simulate the crash: the `sending` marker was committed and the client
    # call went out, but verification never ran (process died in between).
    conn.execute(
        "UPDATE reply_drafts SET status = 'sending' WHERE id = ?", (draft_id,)
    )
    conn.commit()
    client.send_message("conv-1", "How many quotes a week?")

    run = daily_run_service.run_daily(conn, client=client, model=FakeModel([_batch()]))

    # Recovered for the operator, not re-executed: still exactly one send.
    assert run["sent"] == []
    assert _status(conn, draft_id) == "uncertain"
    assert len(client._sent_messages) == 1
    assert [u["id"] for u in send_service.list_uncertain(conn)] == [draft_id]
    assert "interrupted" in str(
        conn.execute(
            "SELECT metadata FROM audit_events "
            "WHERE entity_id = ? AND action = 'reply_draft_send_uncertain'",
            (draft_id,),
        ).fetchone()["metadata"]
    )
    # Later runs keep their hands off it.
    again = daily_run_service.run_daily(
        conn, client=client, model=FakeModel([_batch()])
    )
    assert again["sent"] == [] and again["uncertain"] == []
    assert len(client._sent_messages) == 1


# --- AC: the write cap is enforced during execution — a hard stop with
# phase and reason, remaining approved drafts untouched ---


def test_write_cap_hard_stops_the_send_phase_with_phase_and_reason(conn):
    client = FakeLinkedInClient()
    idea_id = idea_service.create_idea(conn, name="Idea", hypothesis="kill it")
    _, _, jane = _seed(
        conn, name="Jane Doe", idea_id=idea_id,
        profile_url="https://www.linkedin.com/in/jane-doe", domain="janedoe.example",
    )
    _, _, john = _seed(
        conn, name="John Smith", idea_id=idea_id,
        profile_url="https://www.linkedin.com/in/john-smith", domain="johnsmith.example",
    )
    model = FakeModel(
        [_batch((jane, "First message for Jane"), (john, "First message for John"))]
    )
    daily_run_service.run_daily(conn, client=client, model=model)
    pending = {p["prospect_id"]: p["id"] for p in approval_service.list_pending(conn)}
    # Deterministic execution order: Jane's approval is the older one.
    approval_service.approve(
        conn, pending[jane], actor="operator", now="2026-12-04T10:00:00+00:00"
    )
    approval_service.approve(
        conn, pending[john], actor="operator", now="2026-12-04T10:00:01+00:00"
    )

    # One write of budget: the first send consumes it, the second is pending.
    run = daily_run_service.run_daily(
        conn, client=client, model=FakeModel([_batch()]), write_cap=1
    )

    assert run["status"] == "stopped"
    assert run["phase"] == "send"
    assert run["stop_reason"] == "write-cap-reached"
    assert run["sent"] == [pending[jane]]
    # Exactly one message went out — the cap stopped the second, which is
    # still approved (durable) and executes in a later run within its cap.
    assert len(client._sent_messages) == 1
    assert _status(conn, pending[jane]) == "sent"
    assert _status(conn, pending[john]) == "approved"
    assert [a["id"] for a in approval_service.list_approved(conn)] == [pending[john]]


# --- AC: only approved drafts reach execution — pending and rejected
# drafts stay blocked ---


def test_only_approved_drafts_execute_pending_and_rejected_stay_blocked(conn):
    from linkedin.fake import default_conversations

    conversations = list(default_conversations()) + [
        {
            "conversation_id": "conv-3",
            "participant_name": "Mary Roe",
            "profile_url": "https://www.linkedin.com/in/mary-roe",
            "messages": [
                {
                    "message_id": "m-3-1",
                    "direction": "inbound",
                    "content": "Sure, tell me more.",
                    "sent_at": "2026-12-02T15:00:00+00:00",
                }
            ],
        }
    ]
    client = FakeLinkedInClient(conversations=conversations)
    idea_id = idea_service.create_idea(conn, name="Idea", hypothesis="kill it")
    _, _, jane = _seed(
        conn, name="Jane Doe", idea_id=idea_id,
        profile_url="https://www.linkedin.com/in/jane-doe", domain="janedoe.example",
    )
    _, _, john = _seed(
        conn, name="John Smith", idea_id=idea_id,
        profile_url="https://www.linkedin.com/in/john-smith", domain="johnsmith.example",
    )
    _, _, mary = _seed(
        conn, name="Mary Roe", idea_id=idea_id,
        profile_url="https://www.linkedin.com/in/mary-roe", domain="maryroe.example",
    )
    model = FakeModel(
        [
            _batch(
                (jane, "Approved for Jane"),
                (john, "Rejected for John"),
                (mary, "Pending for Mary"),
            )
        ]
    )
    daily_run_service.run_daily(conn, client=client, model=model)
    pending = {p["prospect_id"]: p["id"] for p in approval_service.list_pending(conn)}
    approval_service.approve(conn, pending[jane], actor="operator")
    approval_service.reject(conn, pending[john], actor="operator")

    run = daily_run_service.run_daily(conn, client=client, model=FakeModel([_batch()]))

    assert run["sent"] == [pending[jane]]
    assert run["uncertain"] == []
    assert [m["content"] for m in client._sent_messages] == ["Approved for Jane"]
    assert _status(conn, pending[jane]) == "sent"
    assert _status(conn, pending[john]) == "rejected"
    assert _status(conn, pending[mary]) == "proposed"
    # Nothing else became executable either.
    assert approval_service.list_approved(conn) == []
