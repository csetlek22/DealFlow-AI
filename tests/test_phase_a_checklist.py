"""Phase-A pass checklist suite (T25, issue #25; spec #17 checklist).

One place that proves the Phase-A boundary end-to-end: a full Daily Run
against the in-process fake client and a temporary database, asserting the
spec invariants — evidence with dedup/provenance, run lifecycle audit,
and the six manual-checklist criteria that are automatable here. The
browser-run half of the checklist (two consecutive manual runs, recorded
on the spec issue) lives in ``docs/specs/PHASE_A_CHECKLIST.md``.
"""

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from linkedin.fake import FakeLinkedInClient
from schemas import (
    EvidenceExtraction,
    ExtractedClaim,
    IdeaReplyDrafts,
    PersonReplyDraft,
)
from services import (
    approval_service,
    conversation_service,
    daily_run_service,
    idea_service,
    identity_service,
    metrics_service,
)
from storage.db import connect
from storage.repositories import daily_runs as daily_runs_repo
from storage.repositories import evidence as evidence_repo
from storage.repositories import people as people_repo
from storage.repositories import prospects as prospects_repo

CUSTOMER_STATEMENT = "customer_statement"
LLM_STRUCTURED = "llm-structured"


class _RunModel:
    """Fake model seam: canned evidence claims; settable draft batches.

    Draft prompts are captured on ``draft_prompts`` so tests can assert
    Copilot continuity (what the drafter was given, across calls and runs).
    """

    def __init__(self, drafts=None, draft_batches=None):
        self.drafts = drafts or IdeaReplyDrafts()
        self.draft_batches = list(draft_batches or [])
        self.draft_prompts = []

    def with_structured_output(self, schema):
        return _RunChain(schema, self)


class _RunChain:
    def __init__(self, schema, model):
        self._schema = schema
        self._model = model

    def invoke(self, prompt):
        if self._schema is EvidenceExtraction:
            return EvidenceExtraction(
                claims=[
                    ExtractedClaim(
                        text="Team of five engineers.",
                        kind="statement",
                        category="problem",
                    )
                ]
            )
        # Reply drafting (and anything else): the configured batch.
        self._model.draft_prompts.append(prompt)
        if self._model.draft_batches:
            return self._model.draft_batches.pop(0)
        return self._model.drafts


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _seed_matched_prospect(
    conn,
    *,
    state="AWAITING_REPLY",
    idea_id=None,
    name="Jane Doe",
    profile_url="https://www.linkedin.com/in/jane-doe",
    domain="acme.com",
):
    """A prospect on ``profile_url`` (matched by the fake client), driven to
    ``state``; reuses ``idea_id`` so several people share one Idea."""
    if idea_id is None:
        idea_id = idea_service.create_idea(conn, name="Idea")
    org = identity_service.add_organization(conn, name=f"{name} Org", domain=domain)
    person_id, _ = identity_service.add_person(
        conn,
        name=name,
        organization_id=org.id,
        linkedin_url=profile_url,
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="INVITE_READY",
    )
    prospect_id = result["id"]
    if state == "INVITE_READY":
        return prospect_id
    from services import connection_service, outreach_service

    outreach_service.save_note(conn, prospect_id=prospect_id, note="Hi", language="en")
    outreach_service.record_invitation_sent(conn, prospect_id=prospect_id, sent_by="alice")
    connection_service.record_acceptance(
        conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
    )
    connection_service.mark_message_ready(conn, prospect_id=prospect_id)
    if state == "MESSAGE_READY":
        return prospect_id
    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="outbound",
        content="Hi Jane, quick question about your workflow.",
        source_event_key="drive-out",
    )
    return prospect_id


def _claim_rows(conn, prospect_id):
    return [
        dict(row)
        for row in evidence_repo.list_evidence(conn, prospect_id)
        if row["class"] == CUSTOMER_STATEMENT
    ]


def test_evidence_from_new_replies_lands_with_dedup_and_provenance(conn):
    """AC1: run-recorded replies yield evidence with provenance, deduped."""
    prospect_id = _seed_matched_prospect(conn, state="AWAITING_REPLY")

    first = daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=_RunModel())
    assert first["status"] == "completed"

    claims = _claim_rows(conn, prospect_id)
    assert claims, "evidence from new replies must land after a run"
    inbound = [
        e
        for e in conversation_service.list_events(conn, prospect_id)
        if e["direction"] == "inbound" and e["source"] == "daily-run"
    ]
    assert inbound, "the run must have saved the fake client's replies"
    # Provenance: each claim points at the conversation event it came from,
    # via the canonical extraction method and class.
    assert {c["source"] for c in claims} <= {e["id"] for e in inbound}
    assert all(c["extraction_method"] == LLM_STRUCTURED for c in claims)

    # Dedup: re-running over the same replies claims nothing new.
    second = daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=_RunModel())
    assert second["status"] == "completed"
    assert {c["id"] for c in _claim_rows(conn, prospect_id)} == {c["id"] for c in claims}


def test_validation_metrics_reflect_the_latest_run_without_manual_entry(conn):
    """AC2 / checklist criterion 6: dashboard metrics update from the run."""
    prospect_id = _seed_matched_prospect(conn, state="AWAITING_REPLY")
    idea_id = prospects_repo.get_prospect(conn, prospect_id)["idea_id"]

    before = metrics_service.compute_idea_metrics(conn, idea_id)
    assert before["funnel"]["responses"] == 0
    assert before["evidence"]["by_category"]["problem"] == 0

    run = daily_run_service.run_daily(conn, client=FakeLinkedInClient(), model=_RunModel())
    assert run["status"] == "completed"

    after = metrics_service.compute_idea_metrics(conn, idea_id)
    # The run's saved replies count as responses without any manual entry.
    assert after["funnel"]["responses"] == 1
    # The run's extracted evidence shows up in the category breakdown and
    # in the grouped customer problems.
    assert after["evidence"]["by_category"]["problem"] >= 1
    assert any(
        row["claim"] == "Team of five engineers."
        for row in after["recurring_problems"]
    )


def _audit_rows(conn, *, entity_type, entity_id):
    rows = conn.execute(
        "SELECT action, metadata FROM audit_events "
        "WHERE entity_type = ? AND entity_id = ? ORDER BY created_at, id",
        (entity_type, entity_id),
    ).fetchall()
    return [(r["action"], json.loads(r["metadata"] or "{}")) for r in rows]


def test_run_lifecycle_audit_explains_start_phases_stop_and_actions(conn):
    """AC3: start, phase reached, stop reason/time, and each action."""
    prospect_id = _seed_matched_prospect(conn, state="AWAITING_REPLY")
    idea_id = prospects_repo.get_prospect(conn, prospect_id)["idea_id"]

    run = daily_run_service.run_daily(
        conn,
        client=FakeLinkedInClient(),
        model=_RunModel(
            drafts=IdeaReplyDrafts(
                drafts=[
                    PersonReplyDraft(
                        prospect_id=prospect_id,
                        message="Thanks for sharing, Jane — how many quotes a week?",
                    )
                ]
            )
        ),
    )
    assert run["status"] == "completed"

    run_audit = _audit_rows(conn, entity_type="daily_run", entity_id=run["id"])
    actions = [a for a, _ in run_audit]
    assert actions[0] == "daily_run_started"
    assert actions[-1] == "daily_run_completed"
    completed = run_audit[-1][1]
    # The phase reached, the wall-clock time, and the run's counts are on
    # the record; a stop would carry ``stop_reason`` instead.
    assert completed["phase"] == "complete"
    assert completed["at"]
    assert completed["reason"] is None
    assert completed["read_count"] >= 1
    assert completed["write_count"] >= 1

    # Per-action audits: evidence extracted for the reply's prospect and
    # drafts staged for the Idea.
    evidence_audit = _audit_rows(conn, entity_type="prospect", entity_id=prospect_id)
    assert any(a == "evidence_extracted" for a, _ in evidence_audit)
    draft_audit = _audit_rows(conn, entity_type="idea", entity_id=idea_id)
    assert any(a == "reply_drafts_staged" for a, _ in draft_audit)

    # A hard stop records phase, reason, and time on the run's audit row.
    stopped = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(authenticated=False), model=_RunModel()
    )
    assert stopped["status"] == "stopped"
    stop_audit = _audit_rows(conn, entity_type="daily_run", entity_id=stopped["id"])
    stop_meta = dict((a, m) for a, m in stop_audit)["daily_run_stopped"]
    assert stop_meta["phase"] == "session"
    assert stop_meta["reason"] == "session-not-authenticated"
    assert stop_meta["at"]


def _draft_status(conn, draft_id):
    row = conn.execute(
        "SELECT status FROM reply_drafts WHERE id = ?", (draft_id,)
    ).fetchone()
    return row["status"]


class _DropSendClient(FakeLinkedInClient):
    """A send that 'succeeds' but never lands in the thread (forced
    read-back mismatch) — the uncertain-delivery case."""

    def send_message(self, conversation_id, text):
        message = super().send_message(conversation_id, text)
        for conversation in self._conversations:
            if conversation["conversation_id"] == conversation_id:
                conversation["messages"] = [
                    m
                    for m in conversation["messages"]
                    if m["message_id"] != message["message_id"]
                ]
        return message


def test_criterion_1_zero_duplicate_sends(conn):
    """Checklist criterion 1: one approval, one send — ever."""
    prospect_id = _seed_matched_prospect(conn, state="AWAITING_REPLY")
    client = FakeLinkedInClient()
    model = _RunModel(
        drafts=IdeaReplyDrafts(
            drafts=[
                PersonReplyDraft(prospect_id=prospect_id, message="How many quotes a week?")
            ]
        )
    )

    # An unapproved draft never leaves the system.
    first = daily_run_service.run_daily(conn, client=client, model=model)
    assert first["sent"] == []
    assert client._sent_messages == []

    pending = approval_service.list_pending(conn)
    assert len(pending) == 1
    draft_id = pending[0]["id"]
    approval_service.approve(conn, draft_id, actor="operator")

    # The approved draft executes exactly once, verified by read-back.
    second = daily_run_service.run_daily(conn, client=client, model=model)
    assert second["sent"] == [draft_id]
    assert len(client._sent_messages) == 1

    # Later runs never send it again: zero duplicate sends.
    third = daily_run_service.run_daily(conn, client=client, model=model)
    assert third["sent"] == []
    assert third["uncertain"] == []
    assert len(client._sent_messages) == 1
    assert _draft_status(conn, draft_id) == "sent"


def test_criterion_2_conversation_to_prospect_matching(conn):
    """Checklist criterion 2: exact-URL matching, nothing created for
    people we do not know."""
    jane = _seed_matched_prospect(conn, state="AWAITING_REPLY")
    idea_id = prospects_repo.get_prospect(conn, jane)["idea_id"]
    people_before = conn.execute("SELECT COUNT(*) AS n FROM people").fetchone()["n"]

    run = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=_RunModel()
    )
    assert run["status"] == "completed"

    # Every conversation the run saved belongs to the exact-URL match.
    run_events = conn.execute(
        "SELECT prospect_id, direction FROM conversation_events "
        "WHERE source = 'daily-run'"
    ).fetchall()
    assert run_events
    assert {e["prospect_id"] for e in run_events} == {jane}
    assert {e["direction"] for e in run_events} == {"inbound"}

    # The fake inbox's other person (john-smith) created nothing at all.
    assert (
        people_repo.find_by_linkedin_url(conn, "https://www.linkedin.com/in/john-smith")
        is None
    )
    assert conn.execute("SELECT COUNT(*) AS n FROM people").fetchone()["n"] == people_before
    assert (
        conn.execute(
            "SELECT COUNT(*) AS n FROM prospects WHERE idea_id = ?", (idea_id,)
        ).fetchone()["n"]
        == 1
    )


def test_criterion_3_interrupted_run_resumes_with_phase_and_reason_logged(conn):
    """Checklist criterion 3: a crashed run stops; the next run recovers it
    with phase, reason, and time on the audit trail."""
    _seed_matched_prospect(conn, state="AWAITING_REPLY")
    stuck = daily_runs_repo.create(conn, phase="save")

    run = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=_RunModel()
    )
    assert run["status"] == "completed"

    audit = _audit_rows(conn, entity_type="daily_run", entity_id=stuck["id"])
    interrupted = dict(audit)["daily_run_interrupted"]
    assert interrupted["phase"] == "save"
    assert interrupted["reason"] == daily_run_service.REASON_INTERRUPTED
    assert interrupted["at"]
    # The stuck record is no longer corrupt.
    assert daily_runs_repo.get_run(conn, stuck["id"])["status"] == "stopped"


def test_criterion_4_uncertain_delivery_never_auto_retried(conn):
    """Checklist criterion 4: unverified send → uncertain, listed, never
    retried automatically — duplicates stay impossible."""
    prospect_id = _seed_matched_prospect(conn, state="AWAITING_REPLY")
    client = _DropSendClient()
    model = _RunModel(
        drafts=IdeaReplyDrafts(
            drafts=[
                PersonReplyDraft(prospect_id=prospect_id, message="How many quotes a week?")
            ]
        )
    )

    daily_run_service.run_daily(conn, client=client, model=model)
    pending = approval_service.list_pending(conn)
    assert len(pending) == 1
    draft_id = pending[0]["id"]
    approval_service.approve(conn, draft_id, actor="operator")

    second = daily_run_service.run_daily(conn, client=client, model=model)
    assert second["uncertain"] == [draft_id]
    assert _draft_status(conn, draft_id) == "uncertain"
    assert len(client._sent_messages) == 1  # attempted exactly once

    # Subsequent runs neither resend nor re-mark it: the operator decides.
    third = daily_run_service.run_daily(conn, client=client, model=model)
    assert third["sent"] == []
    assert third["uncertain"] == []
    assert len(client._sent_messages) == 1
    assert _draft_status(conn, draft_id) == "uncertain"


def test_criterion_5_copilot_continuity_across_conversations_and_runs(conn):
    """Checklist criterion 5: one Idea = one batched call carrying both
    conversations, and the next run carries the prior staged draft."""
    idea_id = idea_service.create_idea(conn, name="Idea")
    jane = _seed_matched_prospect(
        conn,
        idea_id=idea_id,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="jane.com",
    )
    _seed_matched_prospect(
        conn,
        idea_id=idea_id,
        name="John Smith",
        profile_url="https://www.linkedin.com/in/john-smith",
        domain="john.com",
    )
    model = _RunModel(
        draft_batches=[
            IdeaReplyDrafts(
                drafts=[
                    PersonReplyDraft(prospect_id=jane, message="How many quotes a week?")
                ]
            ),
            IdeaReplyDrafts(
                drafts=[
                    PersonReplyDraft(prospect_id=jane, message="And who signs off on pricing?")
                ]
            ),
        ]
    )

    run1 = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=model
    )
    assert run1["status"] == "completed"
    # One call per Idea bundles both people's conversations.
    first_prompt = model.draft_prompts[0]
    assert "Thanks for the invite — happy to chat." in first_prompt
    assert "Tell me more about what you are building." in first_prompt

    # The next run's call carries the previously staged draft forward.
    run2 = daily_run_service.run_daily(
        conn, client=FakeLinkedInClient(), model=model
    )
    assert run2["status"] == "completed"
    assert "How many quotes a week?" in model.draft_prompts[1]
