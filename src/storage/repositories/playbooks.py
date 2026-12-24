"""Playbook repository (versioned config; a version is immutable once created)."""

from storage.ids import new_ulid, now_iso

_COLUMNS = "id, idea_id, version, config, created_at"


def next_version(conn, idea_id):
    """Return the next version number for an idea (1-based)."""
    row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) AS v FROM playbooks WHERE idea_id = ?",
        (idea_id,),
    ).fetchone()
    return (row["v"] if row else 0) + 1


def insert_playbook(conn, *, idea_id, version, config_json, now=None):
    """Insert a new (immutable) playbook version and return its id."""
    playbook_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO playbooks (id, idea_id, version, config, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (playbook_id, idea_id, version, config_json, ts),
    )
    return playbook_id


def list_playbooks(conn, idea_id):
    """Return all playbook versions for an idea, ascending."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM playbooks WHERE idea_id = ? ORDER BY version ASC",
        (idea_id,),
    ).fetchall()


def latest_playbook(conn, idea_id):
    """Return the highest-version playbook for an idea, or ``None``."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM playbooks WHERE idea_id = ? "
        "ORDER BY version DESC LIMIT 1",
        (idea_id,),
    ).fetchone()
