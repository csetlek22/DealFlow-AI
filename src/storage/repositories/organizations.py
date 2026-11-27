"""Organization repository (shared across ideas)."""

from storage.identities import normalize_name
from storage.ids import new_ulid, now_iso


def find_by_domain(conn, domain):
    """Return an organization row for a domain, or ``None``."""
    domain = (domain or "").strip().lower()
    if not domain:
        return None
    return conn.execute(
        "SELECT id, name, name_normalized, domain FROM organizations WHERE domain = ?",
        (domain,),
    ).fetchone()


def find_by_name_without_domain(conn, name_normalized):
    """Return a domain-less organization with the exact normalized name, or ``None``."""
    return conn.execute(
        "SELECT id, name, name_normalized, domain FROM organizations "
        "WHERE name_normalized = ? AND (domain IS NULL OR domain = '')",
        (name_normalized,),
    ).fetchone()


def upsert_organization(
    conn,
    *,
    name,
    domain=None,
    website=None,
    industry=None,
    size_range=None,
    geography=None,
    source_url=None,
    retrieved_at=None,
    now=None,
):
    """Insert an organization, or return the existing one (domain-first hard dedup).

    Returns ``(id, created)``. A present ``domain`` is authoritative; otherwise an
    exact normalized-name match on a domain-less row is treated as the same
    organization. Distinct companies may share a name, so name-only matches are
    never auto-merged across a conflicting domain (see T2).
    """
    name = (name or "").strip()
    name_normalized = normalize_name(name)
    domain = (domain or "").strip().lower() or None

    existing = (
        find_by_domain(conn, domain)
        if domain
        else find_by_name_without_domain(conn, name_normalized)
    )
    if existing is not None:
        return existing["id"], False

    org_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO organizations "
        "(id, name, name_normalized, website, domain, industry, size_range, "
        " geography, source_url, retrieved_at, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (org_id, name, name_normalized, website, domain, industry, size_range,
         geography, source_url, retrieved_at, ts, ts),
    )
    return org_id, True


def list_names_and_domains(conn):
    """Return ``(names, domains)`` sets for dedup reads."""
    names = set()
    domains = set()
    for row in conn.execute("SELECT name, domain FROM organizations"):
        names.add(row["name"])
        if row["domain"]:
            domains.add(row["domain"])
    return names, domains
