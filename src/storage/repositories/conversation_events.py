"""Conversation-event repository (append-only, ordered by ``seq``).

Used by ``connection_service.record_reply`` (T4) to record an inbound reply
without advancing state, and by ``conversation_service`` (T5) to record inbound
and outbound messages. Events carry an optional ``source_event_key`` for
source-aware idempotency: a repeated entry/import of the same message is a
no-op. Content is never used to dedupe.
"""

from domain.connection_state import POST_ACCEPTANCE_STATES
from storage.ids import new_ulid, now_iso

_EVENT_COLUMNS = (
    "id, prospect_id, seq, direction, content, authored_by, source, "
    "source_event_key, created_at"
)

_POST_ACCEPTANCE = ", ".join(f"'{s}'" for s in sorted(POST_ACCEPTANCE_STATES))


def _next_seq(conn, prospect_id):
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM conversation_events "
        "WHERE prospect_id = ?",
        (prospect_id,),
    ).fetchone()
    return row[0]


def list_events(conn, prospect_id):
    """Return a prospect's events ordered by ``seq`` (chronology)."""
    return conn.execute(
        f"SELECT {_EVENT_COLUMNS} FROM conversation_events "
        "WHERE prospect_id = ? ORDER BY seq ASC",
        (prospect_id,),
    ).fetchall()


def list_conversations(conn, *, include_imports=False):
    """Return accepted contacts (post-acceptance states) with their context.

    A contact appears once it has cleared the acceptance gate, whether or not
    any message has been recorded yet, so the first message can be entered.
    """
    imported = (
        "OR EXISTS (SELECT 1 FROM conversation_sync_state s WHERE s.prospect_id=p.id) "
        if include_imports else ""
    )
    return conn.execute(
        "SELECT "
        "  p.id AS prospect_id, p.idea_id, p.organization_id, p.person_id, "
        "  p.state, "
        "  i.name AS idea_name, "
        "  o.name AS organization_name, "
        "  pe.name AS person_name, pe.title AS person_title, "
        "  pe.do_not_contact AS do_not_contact, pe.dnc_reason AS dnc_reason "
        "FROM prospects p "
        "JOIN ideas i ON i.id = p.idea_id "
        "JOIN organizations o ON o.id = p.organization_id "
        "LEFT JOIN people pe ON pe.id = p.person_id "
        f"WHERE p.state IN ({_POST_ACCEPTANCE}) {imported}"
        "ORDER BY p.updated_at DESC"
    ).fetchall()


def find_by_source_key(conn, prospect_id, source, source_event_key):
    """Return the event already recorded for ``(prospect, source, key)``."""
    return conn.execute(
        f"SELECT {_EVENT_COLUMNS} FROM conversation_events "
        "WHERE prospect_id = ? AND source = ? AND source_event_key = ?",
        (prospect_id, source, source_event_key),
    ).fetchone()


def append_event(
    conn,
    *,
    prospect_id,
    direction,
    content,
    authored_by,
    source,
    source_event_key=None,
    now=None,
):
    """Append a conversation event; return ``{"id", "created"}``.

    Idempotent when ``source_event_key`` is set: an existing event for the same
    ``(prospect, source, key)`` is returned unchanged instead of a duplicate.
    """
    if source_event_key:
        existing = find_by_source_key(conn, prospect_id, source, source_event_key)
        if existing is not None:
            return {"id": existing["id"], "created": False}

    event_id = new_ulid()
    ts = now or now_iso()
    seq = _next_seq(conn, prospect_id)
    conn.execute(
        "INSERT INTO conversation_events "
        "(id, prospect_id, seq, direction, content, authored_by, source, "
        " source_event_key, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            event_id,
            prospect_id,
            seq,
            direction,
            content,
            authored_by,
            source,
            source_event_key,
            ts,
        ),
    )
    return {"id": event_id, "created": True}
