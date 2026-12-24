"""Reply-draft repository (staged, versioned, never auto-sent; T20 #20).

A reply draft is the Copilot's proposed next message for one person under one
Idea, staged by a Daily Run for the operator's review. Drafts are versioned
per prospect: a new run freezes the previous ``is_latest`` row (content is
never rewritten) and marks the fresh row latest. ``status`` starts at
``proposed`` (or ``escalated`` for operator-judgment triggers); the approval
flow (#21) owns later transitions. No code path here sends anything.

The lifecycle ``status`` values (the table's CHECK constraint) live here as
the single import source for the staging (#20), approval (#21), and send (#22)
services, as does the one context JOIN every review queue shares.
"""

from storage.ids import new_ulid, now_iso

# Lifecycle statuses — one source for every service that reads or writes them.
STATUS_PROPOSED = "proposed"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_EXPIRED = "expired"
STATUS_ESCALATED = "escalated"
STATUS_REPLACED = "replaced"
STATUS_SENDING = "sending"
STATUS_SENT = "sent"
STATUS_UNCERTAIN = "uncertain"

_COLUMNS = (
    "id, run_id, idea_id, prospect_id, content, language, draft_version, "
    "is_latest, status, escalation_reason, approved_at, created_at, updated_at"
)

# Queue orderings callers may ask for (whitelisted: a caller string never
# reaches SQL unvalidated).
_QUEUE_ORDERS = {
    "created_at": "d.created_at",
    "approved_at": "d.approved_at",
    "updated_at": "d.updated_at",
}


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


def list_queue(conn, *, status, order_by="created_at", approved_after=None):
    """Return queue rows with full review context (the shared context JOIN).

    One place for the draft + prospect + idea + person join that the pending
    approval queue, the approved execution queue, and the uncertain-send work
    list all need — callers differ only in status, ordering, and the
    approval-TTL cutoff. Rows are the latest version of each draft.
    """
    sql = (
        "SELECT d.id, d.run_id, d.idea_id, d.prospect_id, d.content, "
        "       d.language, d.draft_version, d.escalation_reason, "
        "       d.approved_at, d.created_at, d.updated_at, "
        "       p.state AS prospect_state, pp.name AS person_name, "
        "       pp.linkedin_url AS person_linkedin_url, "
        "       i.name AS idea_name "
        "FROM reply_drafts d "
        "JOIN prospects p ON p.id = d.prospect_id "
        "JOIN ideas i ON i.id = d.idea_id "
        "LEFT JOIN people pp ON pp.id = p.person_id "
        "WHERE d.is_latest = 1 AND d.status = ? "
    )
    params = [status]
    if approved_after is not None:
        sql += "AND d.approved_at >= ? "
        params.append(approved_after)
    sql += f"ORDER BY {_QUEUE_ORDERS[order_by]} ASC, d.id ASC"
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def list_pending(conn):
    """The review queue: latest drafts awaiting an operator decision."""
    return list_queue(conn, status=STATUS_PROPOSED, order_by="created_at")


def list_approved(conn, *, approved_after):
    """Approved drafts still inside their TTL: the only executable set."""
    return list_queue(
        conn,
        status=STATUS_APPROVED,
        order_by="approved_at",
        approved_after=approved_after,
    )


def list_uncertain(conn):
    """Sends awaiting operator resolution (never retried automatically)."""
    return list_queue(conn, status=STATUS_UNCERTAIN, order_by="updated_at")


def list_by_status(conn, status):
    """Return ``id, prospect_id, approved_at`` for every draft in ``status``."""
    return conn.execute(
        "SELECT id, prospect_id, approved_at FROM reply_drafts WHERE status = ?",
        (status,),
    ).fetchall()


def list_stale_approvals(conn, *, approved_before):
    """Latest approved drafts whose approval TTL has passed (expiry sweep)."""
    return conn.execute(
        "SELECT id, prospect_id, approved_at FROM reply_drafts "
        "WHERE is_latest = 1 AND status = ? AND approved_at < ?",
        (STATUS_APPROVED, approved_before),
    ).fetchall()


def has_staging_work(conn):
    """True when any active Idea has a stored person-level conversation."""
    row = conn.execute(
        "SELECT 1 FROM conversation_events e "
        "JOIN prospects p ON p.id = e.prospect_id "
        "JOIN ideas i ON i.id = p.idea_id "
        "WHERE p.person_id IS NOT NULL AND i.status = 'active' LIMIT 1"
    ).fetchone()
    return row is not None
