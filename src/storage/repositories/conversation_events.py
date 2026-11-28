"""Conversation-event repository (append-only, ordered by ``seq``).

Used by ``connection_service.record_reply`` (T4) to record an inbound reply
without advancing the connection state — a reply is never evidence of
acceptance. The full conversation history UI is T5.
"""

from storage.ids import new_ulid, now_iso


def _next_seq(conn, prospect_id):
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM conversation_events "
        "WHERE prospect_id = ?",
        (prospect_id,),
    ).fetchone()
    return row[0]


def append_event(
    conn, *, prospect_id, direction, content, authored_by, source, now=None
):
    """Append a conversation event and return its id."""
    event_id = new_ulid()
    ts = now or now_iso()
    seq = _next_seq(conn, prospect_id)
    conn.execute(
        "INSERT INTO conversation_events "
        "(id, prospect_id, seq, direction, content, authored_by, source, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (event_id, prospect_id, seq, direction, content, authored_by, source, ts),
    )
    return event_id
