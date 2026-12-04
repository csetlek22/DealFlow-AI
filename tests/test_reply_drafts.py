"""Daily Run reply-draft staging tests (T20, issue #20).

End-to-end at the ``run_daily`` seam: one run walks Ideas sequentially, makes
ONE structured Copilot call per Idea bundling that Idea's conversations, and
stages versioned, conversation-aware drafts (grouped per Idea in the run's
output) — reads and staging only, never an outbound action. The model and the
LinkedIn client are faked; the database is a temporary file.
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

    def push(self, result):
        """Queue one more batch (for runs executed after setup grows)."""
        self._results.append(result)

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

    def push(self, result):
        self.chain.push(result)


def _seed(conn, *, name, profile_url, domain, idea_name="Idea"):
    idea_id = idea_service.create_idea(
        conn, name=idea_name, hypothesis="kill the spreadsheet"
    )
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
    _to_message_ready(conn, prospect_id)
    return idea_id, prospect_id


def _to_message_ready(conn, prospect_id):
    """Drive a prospect to MESSAGE_READY through the real services.

    The rules gate (T21) only lets a draft become a pending approval where the
    funnel records outbound: note -> invitation -> acceptance -> message-ready.
    """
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


def _batch(*drafts):
    return IdeaReplyDrafts(
        drafts=[
            PersonReplyDraft(prospect_id=pid, message=msg)
            for pid, msg in drafts
        ]
    )


def test_run_stages_a_proposed_draft_grouped_by_idea(conn):
    idea_id, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel([_batch((prospect_id, "How many RFQs a week?"))])

    run = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=model
    )

    assert run["status"] == "completed"
    assert run["phase"] == "complete"
    assert len(model.chain.prompts) == 1  # one call bundles the Idea

    drafts = run["drafts"][idea_id]
    assert len(drafts) == 1
    draft = drafts[0]
    assert draft["prospect_id"] == prospect_id
    assert draft["content"] == "How many RFQs a week?"
    assert draft["status"] == "proposed"
    assert draft["draft_version"] == 1
    assert draft["is_latest"] == 1
    assert draft["run_id"] == run["id"]
    assert draft["idea_id"] == idea_id

    rows = conn.execute("SELECT * FROM reply_drafts").fetchall()
    assert len(rows) == 1
    assert rows[0]["content"] == "How many RFQs a week?"

    # Staged drafts count as the run's writes (2 saved replies + 1 draft).
    assert run["write_count"] == 3

    actions = [
        row["action"]
        for row in conn.execute("SELECT action FROM audit_events")
    ]
    assert "reply_drafts_staged" in actions


def test_one_call_per_idea_bundles_only_that_ideas_conversations(conn):
    alpha_id, jane_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
        idea_name="Alpha",
    )
    beta_id, john_id = _seed(
        conn,
        name="John Smith",
        profile_url="https://www.linkedin.com/in/john-smith",
        domain="johnsmith.example",
        idea_name="Beta",
    )
    model = FakeModel(
        [
            _batch((jane_id, "How many RFQs a week?")),
            _batch((john_id, "How long is your sales cycle?")),
        ]
    )

    # Outbound safety: the run must never touch the send operation.
    client = FakeLinkedInClient()
    sent = []
    client.send_message = lambda *a, **k: sent.append((a, k))

    run = daily_run_service.run_daily(conn, client=client, model=model)

    assert run["status"] == "completed"
    assert len(model.chain.prompts) == 2  # one call per Idea, in order

    alpha_prompt, beta_prompt = model.chain.prompts
    assert "We are five people, all engineers" in alpha_prompt  # Alpha's convo
    assert "Tell me more about what you are building" not in alpha_prompt
    assert "Tell me more about what you are building" in beta_prompt  # Beta's
    assert "We are five people, all engineers" not in beta_prompt

    # Drafts are grouped per Idea in the run's output, ready for rule checking.
    assert [d["prospect_id"] for d in run["drafts"][alpha_id]] == [jane_id]
    assert [d["prospect_id"] for d in run["drafts"][beta_id]] == [john_id]
    assert all(d["idea_id"] == alpha_id for d in run["drafts"][alpha_id])
    assert sent == []  # staging only: no outbound action was ever attempted


def test_malformed_batch_stages_nothing_for_that_idea_and_is_reported(conn):
    alpha_id, _ = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
        idea_name="Alpha",
    )
    beta_id, john_id = _seed(
        conn,
        name="John Smith",
        profile_url="https://www.linkedin.com/in/john-smith",
        domain="johnsmith.example",
        idea_name="Beta",
    )
    model = FakeModel(
        [
            # Alpha's response invents a contact that is not in its batch.
            _batch(("ghost-prospect", "Hello there")),
            _batch((john_id, "What triggered your search?")),
        ]
    )

    run = daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=model)

    assert run["status"] == "completed"
    assert alpha_id not in run["drafts"]  # nothing staged for the broken Idea
    assert run["draft_errors"][alpha_id] == "malformed-output"
    assert [d["prospect_id"] for d in run["drafts"][beta_id]] == [john_id]

    rows = conn.execute(
        "SELECT idea_id FROM reply_drafts"
    ).fetchall()
    assert [r["idea_id"] for r in rows] == [beta_id]  # only Beta staged

    actions = [
        row["action"]
        for row in conn.execute("SELECT action FROM audit_events")
    ]
    assert "reply_draft_staging_failed" in actions


def test_second_run_carries_prior_draft_and_freezes_the_old_version(conn):
    idea_id, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel(
        [
            _batch((prospect_id, "How many quotes a week?")),
            _batch((prospect_id, "And who approves them?")),
        ]
    )

    first = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=model
    )
    second = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=model
    )

    # Continuity: the second run's prompt carries the first run's draft.
    assert len(model.chain.prompts) == 2
    assert "How many quotes a week?" in model.chain.prompts[1]

    assert first["drafts"][idea_id][0]["draft_version"] == 1
    assert second["drafts"][idea_id][0]["draft_version"] == 2

    rows = conn.execute(
        "SELECT draft_version, is_latest, status, content "
        "FROM reply_drafts WHERE prospect_id = ? ORDER BY draft_version",
        (prospect_id,),
    ).fetchall()
    assert len(rows) == 2

    old, new = rows
    # The old version is frozen: content never rewritten, no longer latest.
    assert (old["draft_version"], old["is_latest"], old["status"]) == (1, 0, "replaced")
    assert old["content"] == "How many quotes a week?"
    # The latest version is marked.
    assert (new["draft_version"], new["is_latest"], new["status"]) == (2, 1, "proposed")
    assert new["content"] == "And who approves them?"


def test_pricing_question_is_staged_as_escalated_not_as_a_message(conn):
    idea_id, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="How much would it cost for 10 users?",
        source="manual-entry",
        source_event_key="manual:pricing-1",
    )
    conn.commit()
    model = FakeModel([_batch((prospect_id, "What does your team look like?"))])

    run = daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=model)

    draft = run["drafts"][idea_id][0]
    assert draft["status"] == "escalated"
    assert draft["escalation_reason"] == "pricing"
    assert draft["content"] == ""  # the model's message is discarded, not staged

    row = conn.execute(
        "SELECT status, escalation_reason, content FROM reply_drafts "
        "WHERE prospect_id = ?",
        (prospect_id,),
    ).fetchone()
    assert (row["status"], row["escalation_reason"], row["content"]) == (
        "escalated",
        "pricing",
        "",
    )


def test_new_person_attached_between_runs_is_picked_up_next_run(conn):
    idea_id, jane_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    model = FakeModel([_batch((jane_id, "How many quotes a week?"))])

    first = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=model
    )
    assert [d["prospect_id"] for d in first["drafts"][idea_id]] == [jane_id]

    # A new person joins the SAME Idea after the first run, with a
    # conversation the next run will read (conv-2 matches John's URL).
    org = identity_service.add_organization(
        conn, name="Smith Logistics Inc", domain="smithlog.example"
    )
    person_id, _ = identity_service.add_person(
        conn,
        name="John Smith",
        organization_id=org.id,
        linkedin_url="https://www.linkedin.com/in/john-smith",
    )
    identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="INVITE_READY",
    )
    john_prospect = conn.execute(
        "SELECT id FROM prospects WHERE person_id = ?", (person_id,)
    ).fetchone()["id"]
    _to_message_ready(conn, john_prospect)
    model.push(_batch((john_prospect, "What prompted you to look?")))

    second = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=model
    )

    # The next run's prompt includes the new person's stored conversation...
    assert "Tell me more about what you are building" in model.chain.prompts[1]
    # ...and only the new person is staged (Jane's draft stays untouched).
    assert [d["prospect_id"] for d in second["drafts"][idea_id]] == [
        john_prospect
    ]
    jane_rows = conn.execute(
        "SELECT COUNT(*) AS c FROM reply_drafts WHERE prospect_id = ?",
        (jane_id,),
    ).fetchone()
    assert jane_rows["c"] == 1


def test_missing_llm_credentials_skip_staging_but_the_run_completes(
    conn, monkeypatch
):
    from agents import conversation_copilot
    from config import ConfigError

    def _no_credentials():
        raise ConfigError("missing DEEPSEEK_API_KEY")

    monkeypatch.setattr(conversation_copilot, "get_chat_model", _no_credentials)
    _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )

    run = daily_run_service.run_daily(conn, client=FakeLinkedInClient())

    assert run["status"] == "completed"  # graceful, never a crash
    assert run["draft_error"] == "missing-credentials"
    assert run["drafts"] == {}
    assert run["draft_errors"] == {}
    count = conn.execute("SELECT COUNT(*) AS c FROM reply_drafts").fetchone()
    assert count["c"] == 0
