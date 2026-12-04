"""Prospect repository (person-scoped idea <-> organization <-> person)."""

from domain.connection_state import ACTIVE_OUTREACH_STATES
from storage.ids import new_ulid, now_iso

_ACTIVE_STATES = sorted(ACTIVE_OUTREACH_STATES)


def find_active_outreach_for_person(conn, person_id, *, exclude_idea_id=None):
    """Return any prospect with an active (non-terminal) outreach state.

    Excludes ``exclude_idea_id`` so the caller can check *other* ideas only.
    """
    placeholders = ", ".join("?" for _ in _ACTIVE_STATES)
    sql = (
        "SELECT id, idea_id, state FROM prospects "
        f"WHERE person_id = ? AND state IN ({placeholders})"
    )
    params = [person_id, *_ACTIVE_STATES]
    if exclude_idea_id is not None:
        sql += " AND idea_id != ?"
        params.append(exclude_idea_id)
    return conn.execute(sql, params).fetchone()


def find_by_idea_and_person(conn, idea_id, person_id):
    """Return the person-scoped prospect for an idea, or ``None``."""
    return conn.execute(
        "SELECT id, idea_id, organization_id, person_id, state FROM prospects "
        "WHERE idea_id = ? AND person_id = ?",
        (idea_id, person_id),
    ).fetchone()


def find_by_person(conn, person_id):
    """Return the person's prospect (at most one per person), or ``None``."""
    return conn.execute(
        "SELECT id, idea_id, organization_id, person_id, state FROM prospects "
        "WHERE person_id = ? ORDER BY created_at ASC",
        (person_id,),
    ).fetchone()


def list_by_idea(conn, idea_id):
    """Return every prospect row attached to the idea (oldest first)."""
    return conn.execute(
        "SELECT id, idea_id, organization_id, person_id, state, created_at "
        "FROM prospects WHERE idea_id = ? ORDER BY created_at ASC, id ASC",
        (idea_id,),
    ).fetchall()


def list_by_person(conn, person_id):
    """Return every prospect row for the person across all ideas (oldest first).

    The one-person-one-Idea guard needs the full set: the I6 unique index only
    constrains active-outreach states, so more than one row may exist.
    """
    return conn.execute(
        "SELECT id, idea_id, organization_id, person_id, state FROM prospects "
        "WHERE person_id = ? ORDER BY created_at ASC",
        (person_id,),
    ).fetchall()


def get_prospect(conn, prospect_id):
    """Return a prospect row by id, or ``None``."""
    return conn.execute(
        "SELECT id, idea_id, organization_id, person_id, state, rationale, "
        "review_reason FROM prospects WHERE id = ?",
        (prospect_id,),
    ).fetchone()


def set_state(conn, prospect_id, state, now=None):
    """Set a prospect's state and bump ``updated_at``; returns the updated row."""
    ts = now or now_iso()
    conn.execute(
        "UPDATE prospects SET state = ?, updated_at = ? WHERE id = ?",
        (state, ts, prospect_id),
    )
    return conn.execute(
        "SELECT id, idea_id, organization_id, person_id, state FROM prospects "
        "WHERE id = ?",
        (prospect_id,),
    ).fetchone()


def route_to_review(conn, prospect_id, reason, now=None):
    """Set ``REVIEW_REQUIRED`` + ``review_reason``; returns the updated row.

    This is the exceptional routing for an existing connection that lacks a
    recorded personalized invitation (issue #10). It is not part of the normal
    transition table, so it bypasses ``assert_transition_allowed`` deliberately.
    """
    ts = now or now_iso()
    conn.execute(
        "UPDATE prospects SET state = 'REVIEW_REQUIRED', review_reason = ?, "
        "updated_at = ? WHERE id = ?",
        (reason, ts, prospect_id),
    )
    return conn.execute(
        "SELECT id, idea_id, organization_id, person_id, state, review_reason "
        "FROM prospects WHERE id = ?",
        (prospect_id,),
    ).fetchone()


def find_org_level(conn, idea_id, organization_id):
    """Return the org-level (person not yet chosen) prospect, or ``None``."""
    return conn.execute(
        "SELECT id, state FROM prospects "
        "WHERE idea_id = ? AND organization_id = ? AND person_id IS NULL",
        (idea_id, organization_id),
    ).fetchone()


def insert_prospect(
    conn, *, idea_id, organization_id, person_id, state, now=None
):
    """Insert a prospect row and return its id."""
    prospect_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO prospects "
        "(id, idea_id, organization_id, person_id, state, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (prospect_id, idea_id, organization_id, person_id, state, ts, ts),
    )
    return prospect_id


def attach_person(
    conn, *, idea_id, organization_id, person_id, state, now=None
):
    """Attach a person as a prospect for an idea.

    Reuses an existing person-scoped row (idempotent), or transitions an
    org-level row to person-level, before creating a new row. Returns
    ``{"id", "state", "created"}``.
    """
    existing = find_by_idea_and_person(conn, idea_id, person_id)
    if existing is not None:
        return {"id": existing["id"], "state": existing["state"], "created": False}

    org_level = find_org_level(conn, idea_id, organization_id)
    if org_level is not None:
        ts = now or now_iso()
        conn.execute(
            "UPDATE prospects SET person_id = ?, state = ?, updated_at = ? "
            "WHERE id = ?",
            (person_id, state, ts, org_level["id"]),
        )
        return {"id": org_level["id"], "state": state, "created": False}

    prospect_id = insert_prospect(
        conn,
        idea_id=idea_id,
        organization_id=organization_id,
        person_id=person_id,
        state=state,
        now=now,
    )
    return {"id": prospect_id, "state": state, "created": True}


def reassign_organization(conn, *, from_organization_id, to_organization_id, now=None):
    """Move every prospect from one organization to another.

    Used by dedup-review resolution before the merged-away organization is
    deleted (the ``prospects.organization_id`` foreign key is ``RESTRICT``).
    """
    ts = now or now_iso()
    conn.execute(
        "UPDATE prospects SET organization_id = ?, updated_at = ? "
        "WHERE organization_id = ?",
        (to_organization_id, ts, from_organization_id),
    )
