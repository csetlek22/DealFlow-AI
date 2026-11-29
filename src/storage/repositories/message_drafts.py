"""Message-draft repository (never auto-sent).

A draft is AI-generated, human-edited text. It is persisted so the human can
review/edit it on the Conversations page and, only later, record it as manually
delivered through ``conversation_service``. No code path here (or anywhere)
sends a draft.
"""

from storage.ids import new_ulid, now_iso

_COLUMNS = "id, prospect_id, content, language, created_at, updated_at"


def insert_draft(conn, *, prospect_id, content, language="en", now=None):
    """Insert a message draft and return its id."""
    draft_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO message_drafts "
        "(id, prospect_id, content, language, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (draft_id, prospect_id, content, language, ts, ts),
    )
    return draft_id


def list_drafts(conn, prospect_id):
    """Return a prospect's drafts ordered by creation time."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM message_drafts WHERE prospect_id = ? "
        "ORDER BY created_at ASC, id ASC",
        (prospect_id,),
    ).fetchall()
