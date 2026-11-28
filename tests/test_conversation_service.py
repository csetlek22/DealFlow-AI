"""Service-level tests for conversation history + manual message recording (T5).

Covers: ordered persistence, ``authored_by``/``direction``/``source``
preservation, outbound delivery advancing ``MESSAGE_READY``/``DISCOVERY_ACTIVE``
to ``AWAITING_REPLY``, inbound reply advancing ``AWAITING_REPLY`` to
``DISCOVERY_ACTIVE`` (never implying acceptance), the strict acceptance gate and
DNC on outbound, source-aware idempotency (duplicate retry vs. repeated content),
audit events, and the absence of any automated send path.
"""

import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain.connection_state import (
    AWAITING_REPLY,
    DISCOVERY_ACTIVE,
    INVITE_SENT,
    MESSAGE_READY,
    DoNotContactError,
    InvalidTransition,
    UnresolvedReviewError,
)
from services import (
    connection_service,
    conversation_service,
    identity_service,
    idea_service,
    outreach_service,
)
from storage.db import connect
from storage.repositories import dedup_reviews as dedup_reviews_repo
from storage.repositories import prospects as prospects_repo


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _make_prospect(conn, state="INVITE_READY"):
    idea_id = idea_service.create_idea(conn, name="Idea")
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(
        conn, name="Jane Doe", organization_id=org.id
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state=state,
    )
    return result["id"]


def _person_id(conn, prospect_id):
    return prospects_repo.get_prospect(conn, prospect_id)["person_id"]


def _org_id(conn, prospect_id):
    return prospects_repo.get_prospect(conn, prospect_id)["organization_id"]


def _state(conn, prospect_id):
    return prospects_repo.get_prospect(conn, prospect_id)["state"]


def _to_invite_sent(conn, prospect_id):
    outreach_service.save_note(
        conn, prospect_id=prospect_id, note="Hello Jane", language="en"
    )
    outreach_service.record_invitation_sent(
        conn, prospect_id=prospect_id, sent_by="alice"
    )


def _prospect_in_state(conn, state):
    """Create a prospect and drive it to ``state``; return its id."""
    prospect_id = _make_prospect(conn, state="INVITE_READY")
    _to_invite_sent(conn, prospect_id)
    if state == INVITE_SENT:
        return prospect_id

    connection_service.record_acceptance(
        conn, prospect_id=prospect_id, accepted_by="user", acceptance_method="manual"
    )
    connection_service.mark_message_ready(conn, prospect_id=prospect_id)
    if state == MESSAGE_READY:
        return prospect_id

    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="outbound",
        content="Hi Jane, quick question about your workflow.",
        source_event_key="drive-out",
    )
    if state == AWAITING_REPLY:
        return prospect_id

    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="Yes, we struggle with exactly that.",
        source_event_key="drive-in",
    )
    if state == DISCOVERY_ACTIVE:
        return prospect_id

    raise ValueError(f"Unsupported drive state: {state}")


def _events(conn, prospect_id):
    return conn.execute(
        "SELECT * FROM conversation_events WHERE prospect_id = ? ORDER BY seq",
        (prospect_id,),
    ).fetchall()


def _audit_actions(conn, prospect_id):
    return [
        a["action"]
        for a in conn.execute(
            "SELECT action FROM audit_events WHERE entity_id = ? ORDER BY created_at",
            (prospect_id,),
        ).fetchall()
    ]


# --- ordered persistence + field preservation ---


def test_ordered_events_persist_with_unique_sequence(conn):
    prospect_id = _prospect_in_state(conn, DISCOVERY_ACTIVE)

    events = conversation_service.list_events(conn, prospect_id)

    assert [e["direction"] for e in events] == ["outbound", "inbound"]
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs)


def test_authored_by_direction_source_preserved(conn):
    prospect_id = _prospect_in_state(conn, MESSAGE_READY)

    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="outbound",
        content="Drafted by the assistant.",
        authored_by="ai",
        source="manual-entry",
        source_event_key="out-ai-1",
    )

    event = _events(conn, prospect_id)[0]
    assert event["authored_by"] == "ai"
    assert event["direction"] == "outbound"
    assert event["source"] == "manual-entry"
    assert event["content"] == "Drafted by the assistant."
    assert event["created_at"] is not None


# --- outbound: manual delivery records + state wiring ---


def test_outbound_delivery_advances_message_ready_to_awaiting_reply(conn):
    prospect_id = _prospect_in_state(conn, MESSAGE_READY)

    result = conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="outbound",
        content="First follow-up.",
        source_event_key="out-1",
    )

    assert result["created"] is True
    assert _state(conn, prospect_id) == AWAITING_REPLY
    assert _events(conn, prospect_id)[0]["direction"] == "outbound"
    assert "outbound_message_delivered" in _audit_actions(conn, prospect_id)


def test_outbound_followup_from_discovery_active(conn):
    prospect_id = _prospect_in_state(conn, DISCOVERY_ACTIVE)
    assert _state(conn, prospect_id) == DISCOVERY_ACTIVE

    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="outbound",
        content="Follow-up after their reply.",
        source_event_key="out-2",
    )

    assert _state(conn, prospect_id) == AWAITING_REPLY


# --- inbound: never implies acceptance ---


def test_inbound_reply_advances_awaiting_reply_to_discovery_active(conn):
    prospect_id = _prospect_in_state(conn, AWAITING_REPLY)
    assert _state(conn, prospect_id) == AWAITING_REPLY

    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="Thanks for reaching out!",
        source_event_key="in-1",
    )

    assert _state(conn, prospect_id) == DISCOVERY_ACTIVE
    assert "inbound_message_recorded" in _audit_actions(conn, prospect_id)


def test_inbound_reply_before_acceptance_does_not_advance(conn):
    prospect_id = _prospect_in_state(conn, INVITE_SENT)

    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="Thanks for the invite.",
        source_event_key="in-early-1",
    )

    assert _state(conn, prospect_id) == INVITE_SENT
    assert "acceptance_verified" not in _audit_actions(conn, prospect_id)


# --- gate + DNC on outbound ---


def test_outbound_requires_post_acceptance(conn):
    prospect_id = _prospect_in_state(conn, INVITE_SENT)

    with pytest.raises(InvalidTransition):
        conversation_service.record_message(
            conn,
            prospect_id=prospect_id,
            direction="outbound",
            content="Trying to message before acceptance.",
            source_event_key="out-early",
        )

    assert _state(conn, prospect_id) == INVITE_SENT
    assert _events(conn, prospect_id) == []


def test_outbound_blocked_by_dnc_but_inbound_allowed(conn):
    prospect_id = _prospect_in_state(conn, MESSAGE_READY)
    identity_service.block_person(conn, person_id=_person_id(conn, prospect_id))

    with pytest.raises(DoNotContactError):
        conversation_service.record_message(
            conn,
            prospect_id=prospect_id,
            direction="outbound",
            content="Should be blocked.",
            source_event_key="out-dnc",
        )

    # Inbound recording is evidence, not outreach: still allowed under DNC.
    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="Please stop contacting me.",
        source_event_key="in-dnc",
    )
    assert len(_events(conn, prospect_id)) == 1


def test_outbound_blocked_by_pending_review(conn):
    prospect_id = _prospect_in_state(conn, MESSAGE_READY)
    org_id = _org_id(conn, prospect_id)
    candidate = identity_service.add_organization(
        conn, name="Acme Duplicate", domain="acmedup.com"
    )
    dedup_reviews_repo.create_review(
        conn, organization_id=org_id, candidate_id=candidate.id, reason="dup"
    )

    with pytest.raises(UnresolvedReviewError):
        conversation_service.record_message(
            conn,
            prospect_id=prospect_id,
            direction="outbound",
            content="Blocked by review.",
            source_event_key="out-review",
        )


# --- source-aware idempotency ---


def test_duplicate_retry_is_idempotent(conn):
    prospect_id = _prospect_in_state(conn, MESSAGE_READY)

    first = conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="outbound",
        content="A message.",
        source_event_key="same-key",
    )
    second = conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="outbound",
        content="A message.",
        source_event_key="same-key",
    )

    assert first["created"] is True
    assert second["created"] is False
    assert second["event_id"] == first["event_id"]
    assert len(_events(conn, prospect_id)) == 1
    # The retry must not advance state again or double-write the audit.
    assert _state(conn, prospect_id) == AWAITING_REPLY
    assert _audit_actions(conn, prospect_id).count("outbound_message_delivered") == 1


def test_identical_content_different_keys_remain_separate(conn):
    prospect_id = _prospect_in_state(conn, MESSAGE_READY)

    # Inbound is record-only in MESSAGE_READY, so two genuinely separate
    # "Thanks!" messages with different keys stay two distinct events.
    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="Thanks!",
        source_event_key="k1",
    )
    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="Thanks!",
        source_event_key="k2",
    )

    assert len(_events(conn, prospect_id)) == 2


def test_unique_constraint_backstops_concurrent_duplicate(conn):
    prospect_id = _prospect_in_state(conn, MESSAGE_READY)
    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="outbound",
        content="Once.",
        source_event_key="concurrent-key",
    )

    # A second write with the same (prospect, source, key) is rejected by the
    # partial UNIQUE index even if it bypasses the service's idempotency check.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO conversation_events "
            "(id, prospect_id, seq, direction, content, authored_by, source, "
            " source_event_key, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "manual-duplicate",
                prospect_id,
                99,
                "outbound",
                "Once.",
                "user",
                "manual-entry",
                "concurrent-key",
                "2026-01-01T00:00:00+00:00",
            ),
        )


# --- validation + no automated send ---


def test_record_message_validates_fields(conn):
    prospect_id = _prospect_in_state(conn, MESSAGE_READY)

    with pytest.raises(ValueError):
        conversation_service.record_message(
            conn, prospect_id=prospect_id, direction="sideways", content="x"
        )
    with pytest.raises(ValueError):
        conversation_service.record_message(
            conn, prospect_id=prospect_id, direction="outbound", content="   "
        )


def test_no_automated_send_path():
    public = [name for name in dir(conversation_service) if not name.startswith("_")]
    assert "record_message" in public
    assert "list_events" in public
    for forbidden in ("send", "send_message", "send_all", "auto_send", "deliver"):
        assert forbidden not in public
