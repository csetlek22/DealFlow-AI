"""Reply-draft repository (staged, versioned, never auto-sent; T20 #20).

A reply draft is the Copilot's proposed next message for one person under one
Idea, staged by a Daily Run for the operator's review. Drafts are versioned
per prospect: a new run freezes the previous ``is_latest`` row (content is
never rewritten) and marks the fresh row latest. ``status`` starts at
``proposed`` (or ``escalated`` for operator-judgment triggers); the approval
flow (#21) owns later transitions. No code path here sends anything.
"""

from storage.ids import new_ulid, now_iso

_COLUMNS = (
    "id, run_id, idea_id, prospect_id, content, language, draft_version, "
    "is_latest, status, escalation_reason, approved_at, created_at, updated_at"
)


def insert_draft(
    conn,
    *,
    run_id,
    idea_id,
    prospect_id,
    content,
    draft_version,
    status,
    language="en",
    escalation_reason=None,
    now=None,
):
    """Insert one staged draft version and return its id."""
    draft_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO reply_drafts "
        "(id, run_id, idea_id, prospect_id, content, language, draft_version, "
        " is_latest, status, escalation_reason, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
        (
            draft_id,
            run_id,
            idea_id,
            prospect_id,
            content,
            language,
            draft_version,
            status,
            escalation_reason,
            ts,
            ts,
        ),
    )
    return draft_id


def latest(conn, prospect_id):
    """Return the person's current ``is_latest`` draft, or ``None``."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM reply_drafts "
        "WHERE prospect_id = ? AND is_latest = 1 "
        "ORDER BY draft_version DESC LIMIT 1",
        (prospect_id,),
    ).fetchone()


def supersede_and_mark(conn, prospect_id, *, status, now=None):
    """Freeze the current latest draft: ``is_latest = 0`` + status transition.

    Called just before inserting the next version. ``status`` is the frozen
    row's new lifecycle state (``replaced`` for a still-``proposed`` draft;
    approval/escalation states are preserved as history).
    """
    conn.execute(
        "UPDATE reply_drafts SET is_latest = 0, status = ?, updated_at = ? "
        "WHERE prospect_id = ? AND is_latest = 1",
        (status, now or now_iso(), prospect_id),
    )


def list_by_run(conn, run_id):
    """Return a run's staged drafts in insertion order."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM reply_drafts WHERE run_id = ? "
        "ORDER BY created_at ASC, id ASC",
        (run_id,),
    ).fetchall()


def get_draft(conn, draft_id):
    """Return one draft by id, or ``None``."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM reply_drafts WHERE id = ?", (draft_id,)
    ).fetchone()


def set_status(conn, draft_id, *, status, now=None, approved_at=None):
    """Transition a draft's lifecycle status (T21 approval flow).

    ``approved_at`` stamps the approval instant (``None`` clears it, e.g. an
    approval reverting to pending after its TTL). ``updated_at`` always moves.
    """
    conn.execute(
        "UPDATE reply_drafts SET status = ?, approved_at = ?, updated_at = ? "
        "WHERE id = ?",
        (status, approved_at, now or now_iso(), draft_id),
    )


def list_latest(conn):
    """Return every prospect's current draft (the operator-facing staging set)."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM reply_drafts WHERE is_latest = 1 "
        "ORDER BY created_at ASC, id ASC"
    ).fetchall()
