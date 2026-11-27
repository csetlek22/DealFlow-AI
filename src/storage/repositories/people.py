"""Person repository (shared across ideas)."""

from storage.identities import person_dedup_key
from storage.ids import new_ulid, now_iso


def find_by_dedup_key(conn, dedup_key):
    """Return a person row for a dedup key, or ``None``."""
    return conn.execute(
        "SELECT id, name, dedup_key FROM people WHERE dedup_key = ?",
        (dedup_key,),
    ).fetchone()


def upsert_person(
    conn,
    *,
    name,
    organization_id=None,
    title=None,
    linkedin_url=None,
    email=None,
    email_source=None,
    confidence="low",
    source_url=None,
    retrieved_at=None,
    now=None,
):
    """Insert a person, or return the existing one by identity (dedup key).

    Returns ``(id, created)``. Identity is ``linkedin_url`` when present, else a
    computed ``name|org`` key; emails are a hint, never authoritative.
    """
    name = (name or "").strip()
    dedup_key = person_dedup_key(name, organization_id, linkedin_url)

    existing = find_by_dedup_key(conn, dedup_key)
    if existing is not None:
        return existing["id"], False

    person_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO people "
        "(id, organization_id, name, title, linkedin_url, email, email_source, "
        " confidence, source_url, retrieved_at, dedup_key, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (person_id, organization_id, name, title, linkedin_url, email,
         email_source, confidence, source_url, retrieved_at, dedup_key, ts, ts),
    )
    return person_id, True
