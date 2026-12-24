"""Person repository (shared across ideas)."""

from domain.dedup import normalize_linkedin_url, person_dedup_key
from storage.ids import new_ulid, now_iso


def find_by_dedup_key(conn, dedup_key):
    """Return a person row for a dedup key, or ``None``."""
    return conn.execute(
        "SELECT id, name, dedup_key FROM people WHERE dedup_key = ?",
        (dedup_key,),
    ).fetchone()


def find_by_linkedin_url(conn, url):
    """Return a person for an exact (normalized) LinkedIn profile URL, or ``None``."""
    normalized = normalize_linkedin_url(url)
    if not normalized:
        return None
    return conn.execute(
        "SELECT id, name FROM people WHERE linkedin_url_normalized = ?",
        (normalized,),
    ).fetchone()


def find_dnc_by_email(conn, email):
    """Return people with this email who are flagged Do Not Contact.

    Email is only an identity *hint* (never authoritative), so callers use this
    solely to honor an existing DNC flag — they must not merge on it.
    """
    email = (email or "").strip().lower()
    if not email:
        return []
    return conn.execute(
        "SELECT id, name, email FROM people "
        "WHERE do_not_contact = 1 AND lower(email) = ?",
        (email,),
    ).fetchall()


def get_person(conn, person_id):
    """Return a person row, or ``None``."""
    return conn.execute(
        "SELECT id, organization_id, name, title, linkedin_url, "
        "       linkedin_url_normalized, email, dedup_key, "
        "       do_not_contact, dnc_reason, dnc_at, dnc_actor "
        "FROM people WHERE id = ?",
        (person_id,),
    ).fetchone()


def list_people(conn):
    """Return people ordered by display name."""
    return conn.execute(
        "SELECT id, organization_id, name, title, linkedin_url, email, "
        "       do_not_contact, dnc_reason "
        "FROM people ORDER BY name ASC"
    ).fetchall()


def set_dnc(conn, person_id, *, reason, actor, now=None):
    """Turn on a person's global do-not-contact flag and return the row.

    Forward-only in T4 (no reversal): sets ``do_not_contact = 1`` and records
    who/when/why. The reason must be one of ``DNC_REASONS`` (enforced by the
    service layer); here we persist whatever is given.
    """
    ts = now or now_iso()
    conn.execute(
        "UPDATE people SET do_not_contact = 1, dnc_reason = ?, dnc_at = ?, "
        "dnc_actor = ?, updated_at = ? WHERE id = ?",
        (reason, ts, actor, ts, person_id),
    )
    return conn.execute(
        "SELECT id, organization_id, name, title, linkedin_url, "
        "       linkedin_url_normalized, email, dedup_key, "
        "       do_not_contact, dnc_reason, dnc_at, dnc_actor "
        "FROM people WHERE id = ?",
        (person_id,),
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

    Returns ``(id, created)``. Identity is the normalized LinkedIn profile URL
    when present, else a computed ``name|org`` key; emails are a hint, never
    authoritative. The original LinkedIn URL is preserved in ``linkedin_url``;
    the canonical identity form is stored in ``linkedin_url_normalized`` (D3).
    """
    name = (name or "").strip()
    raw_linkedin = (linkedin_url or "").strip() or None
    linkedin_normalized = (
        normalize_linkedin_url(raw_linkedin) if raw_linkedin else None
    )
    dedup_key = person_dedup_key(name, organization_id, raw_linkedin)

    existing = find_by_dedup_key(conn, dedup_key)
    if existing is not None:
        return existing["id"], False

    person_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO people "
        "(id, organization_id, name, title, linkedin_url, linkedin_url_normalized, "
        " email, email_source, confidence, source_url, retrieved_at, dedup_key, "
        " created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            person_id,
            organization_id,
            name,
            title,
            raw_linkedin,
            linkedin_normalized,
            email,
            email_source,
            confidence,
            source_url,
            retrieved_at,
            dedup_key,
            ts,
            ts,
        ),
    )
    return person_id, True


def list_by_organization(conn, organization_id):
    """Return people belonging to an organization (identity fields only)."""
    return conn.execute(
        "SELECT id, name, linkedin_url FROM people WHERE organization_id = ?",
        (organization_id,),
    ).fetchall()


def move_to_organization(conn, person_id, *, organization_id, dedup_key, now=None):
    """Reassign a person to another organization and refresh its dedup key.

    Used by dedup-review resolution when merging a duplicate organization into a
    canonical one. Callers are responsible for keeping the operation inside a
    transaction.
    """
    ts = now or now_iso()
    conn.execute(
        "UPDATE people SET organization_id = ?, dedup_key = ?, updated_at = ? "
        "WHERE id = ?",
        (organization_id, dedup_key, ts, person_id),
    )
