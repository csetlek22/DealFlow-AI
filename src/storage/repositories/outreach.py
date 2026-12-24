"""Outreach repository (one invitation campaign per prospect = one per idea+person).

The ``outreach`` row is created lazily (``get_or_create``) so drafting a note never
duplicates a campaign. ``set_note`` refuses to touch a row whose ``sent_at`` is set
(the service layer surfaces that as a clear error rather than a bare no-op).
"""

from domain.invite_note import char_count
from storage.ids import new_ulid, now_iso

_COLUMNS = (
    "id, prospect_id, note, char_count, language, sent_at, sent_by, "
    "accepted_at, accepted_by, acceptance_method, created_at, updated_at"
)


def find_by_prospect(conn, prospect_id):
    """Return the outreach row for a prospect, or ``None``."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM outreach WHERE prospect_id = ?",
        (prospect_id,),
    ).fetchone()


def get_or_create(conn, prospect_id, now=None):
    """Return ``(row, created)`` for a prospect's outreach campaign.

    Idempotent: at most one outreach row exists per prospect (backed by the
    ``prospect_id`` UNIQUE constraint), so re-drafting never duplicates.
    """
    existing = find_by_prospect(conn, prospect_id)
    if existing is not None:
        return existing, False

    outreach_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO outreach "
        "(id, prospect_id, note, char_count, language, created_at, updated_at) "
        "VALUES (?, ?, '', 0, 'en', ?, ?)",
        (outreach_id, prospect_id, ts, ts),
    )
    return find_by_prospect(conn, prospect_id), True


def set_note(conn, prospect_id, note, language, now=None):
    """Set the draft note/language; returns the number of rows updated (0 = frozen).

    A sent campaign is frozen: the ``sent_at IS NULL`` guard means this is a no-op
    once the invitation has been recorded. ``char_count`` is derived from the note.
    """
    ts = now or now_iso()
    cur = conn.execute(
        "UPDATE outreach SET note = ?, char_count = ?, language = ?, updated_at = ? "
        "WHERE prospect_id = ? AND sent_at IS NULL",
        (note, char_count(note), language, ts, prospect_id),
    )
    return cur.rowcount


def mark_sent(conn, prospect_id, sent_by, now=None):
    """Record ``sent_at``/``sent_by``; returns rows updated (0 = already sent)."""
    ts = now or now_iso()
    cur = conn.execute(
        "UPDATE outreach SET sent_at = ?, sent_by = ?, updated_at = ? "
        "WHERE prospect_id = ? AND sent_at IS NULL",
        (ts, sent_by, ts, prospect_id),
    )
    return cur.rowcount


def mark_accepted(conn, prospect_id, accepted_by, acceptance_method, now=None):
    """Record acceptance (who/when/how); returns rows updated."""
    ts = now or now_iso()
    cur = conn.execute(
        "UPDATE outreach SET accepted_at = ?, accepted_by = ?, "
        "acceptance_method = ?, updated_at = ? WHERE prospect_id = ?",
        (ts, accepted_by, acceptance_method, ts, prospect_id),
    )
    return cur.rowcount


def list_queue(conn):
    """Return the outreach queue: person-scoped prospects joined to their context.

    Includes the outreach row (or ``NULL`` fields before a draft exists) and the
    idea/organization/person context the UI and generator need. The playbook's
    per-idea ``invitation_note_max_chars`` is applied by the service layer.
    """
    return conn.execute(
        "SELECT "
        "  p.id AS prospect_id, p.idea_id, p.organization_id, p.person_id, "
        "  p.state, p.rationale, "
        "  i.name AS idea_name, i.hypothesis AS idea_hypothesis, "
        "  o.name AS organization_name, o.industry AS organization_industry, "
        "  pe.name AS person_name, pe.title AS person_title, "
        "  pe.linkedin_url AS person_linkedin_url, "
        "  pe.do_not_contact AS do_not_contact, pe.dnc_reason AS dnc_reason, "
        "  out.id AS outreach_id, out.note, out.char_count, out.language, "
        "  out.sent_at, out.sent_by, out.accepted_at, out.accepted_by, "
        "  out.acceptance_method "
        "FROM prospects p "
        "JOIN ideas i ON i.id = p.idea_id "
        "JOIN organizations o ON o.id = p.organization_id "
        "LEFT JOIN people pe ON pe.id = p.person_id "
        "LEFT JOIN outreach out ON out.prospect_id = p.id "
        "WHERE p.person_id IS NOT NULL "
        "ORDER BY (out.sent_at IS NOT NULL) ASC, p.updated_at DESC"
    ).fetchall()
