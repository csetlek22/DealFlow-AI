"""Idea repository (idea workspaces; status: ``active`` | ``archived``)."""

from storage.ids import new_ulid, now_iso

_COLUMNS = "id, name, status, hypothesis, created_at, updated_at, archived_at"


def insert_idea(conn, *, name, hypothesis="", now=None):
    """Insert an active idea and return its id."""
    idea_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO ideas (id, name, status, hypothesis, created_at, updated_at) "
        "VALUES (?, ?, 'active', ?, ?, ?)",
        (idea_id, name, hypothesis, ts, ts),
    )
    return idea_id


def get_idea(conn, idea_id):
    """Return an idea row, or ``None``."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM ideas WHERE id = ?",
        (idea_id,),
    ).fetchone()


def find_idea_by_name(conn, name):
    """Return the first idea with the exact name, or ``None``."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM ideas WHERE name = ?",
        (name,),
    ).fetchone()


def list_ideas(conn, *, include_archived=False):
    """Return ideas ordered by creation time (active only by default)."""
    if include_archived:
        return conn.execute(
            f"SELECT {_COLUMNS} FROM ideas ORDER BY created_at ASC"
        ).fetchall()
    return conn.execute(
        f"SELECT {_COLUMNS} FROM ideas WHERE status = 'active' "
        "ORDER BY created_at ASC"
    ).fetchall()


def update_idea(conn, idea_id, *, name=None, hypothesis=None, now=None):
    """Update name/hypothesis (``None`` leaves a field unchanged)."""
    current = get_idea(conn, idea_id)
    if current is None:
        raise ValueError(f"Idea not found: {idea_id}")

    new_name = current["name"] if name is None else name
    new_hypothesis = current["hypothesis"] if hypothesis is None else hypothesis
    ts = now or now_iso()
    conn.execute(
        "UPDATE ideas SET name = ?, hypothesis = ?, updated_at = ? WHERE id = ?",
        (new_name, new_hypothesis, ts, idea_id),
    )
    return get_idea(conn, idea_id)


def set_idea_status(conn, idea_id, *, status, archived_at, now=None):
    """Set status and archived_at, bumping updated_at."""
    ts = now or now_iso()
    conn.execute(
        "UPDATE ideas SET status = ?, archived_at = ?, updated_at = ? WHERE id = ?",
        (status, archived_at, ts, idea_id),
    )
    return get_idea(conn, idea_id)
