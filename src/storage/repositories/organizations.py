"""Organization repository (shared across ideas; domain-first dedup + review)."""

from typing import NamedTuple

from domain.dedup import (
    MatchDecision,
    ReviewReason,
    classify_organization_match,
    normalize_name,
)
from storage.ids import new_ulid, now_iso
from storage.repositories.dedup_reviews import create_review


class OrganizationMatch(NamedTuple):
    """Result of matching an incoming organization against existing rows."""

    id: str
    created: bool
    decision: MatchDecision
    reason: ReviewReason | None
    candidate_ids: list


def find_by_domain(conn, domain):
    """Return an organization row for a domain, or ``None``."""
    domain = (domain or "").strip().lower()
    if not domain:
        return None
    return conn.execute(
        "SELECT id, name, name_normalized, domain, source_key FROM organizations "
        "WHERE domain = ?",
        (domain,),
    ).fetchone()


def find_by_source_key(conn, source_key):
    """Return an organization row for a stable source identity, or ``None``."""
    source_key = (source_key or "").strip()
    if not source_key:
        return None
    return conn.execute(
        "SELECT id, name, name_normalized, domain, source_key FROM organizations "
        "WHERE source_key = ?",
        (source_key,),
    ).fetchone()


def get_organization(conn, organization_id):
    """Return an organization row by id, or ``None``."""
    return conn.execute(
        "SELECT id, name, name_normalized, domain, industry, source_key "
        "FROM organizations WHERE id = ?",
        (organization_id,),
    ).fetchone()


def list_organizations(conn):
    """Return organizations ordered by display name."""
    return conn.execute(
        "SELECT id, name, domain, source_key FROM organizations ORDER BY name ASC"
    ).fetchall()


def insert_organization(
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
    source_key=None,
    now=None,
):
    """Insert a new organization and return its id."""
    org_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO organizations "
        "(id, name, name_normalized, website, domain, industry, size_range, "
        " geography, source_url, retrieved_at, source_key, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            org_id,
            name,
            normalize_name(name),
            website,
            domain,
            industry,
            size_range,
            geography,
            source_url,
            retrieved_at,
            source_key,
            ts,
            ts,
        ),
    )
    return org_id


def match_organization(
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
    source_key=None,
    now=None,
):
    """Insert or reuse an organization using domain-first dedup (issue #8).

    - A stable ``source_key`` is an idempotent re-import anchor (D2).
    - A ``domain`` match is a hard dedup (same organization).
    - A ``name_normalized`` match with no domain, or a conflicting domain, is
      ambiguous: a new organization is created and flagged in ``dedup_reviews``.
    """
    name = (name or "").strip()
    name_normalized = normalize_name(name)
    domain = (domain or "").strip().lower() or None
    source_key = (source_key or "").strip() or None

    if source_key:
        existing = find_by_source_key(conn, source_key)
        if existing is not None:
            return OrganizationMatch(
                existing["id"], False, MatchDecision.HARD_MATCH, None, []
            )

    if domain:
        rows = conn.execute(
            "SELECT id, name_normalized, domain FROM organizations "
            "WHERE domain = ? OR name_normalized = ?",
            (domain, name_normalized),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, name_normalized, domain FROM organizations "
            "WHERE name_normalized = ?",
            (name_normalized,),
        ).fetchall()

    decision, reason = classify_organization_match(rows, name=name, domain=domain)

    if decision is MatchDecision.HARD_MATCH:
        matched = next(
            r for r in rows if (r["domain"] or "").strip().lower() == domain
        )
        return OrganizationMatch(matched["id"], False, decision, None, [])

    org_id = insert_organization(
        conn,
        name=name,
        domain=domain,
        website=website,
        industry=industry,
        size_range=size_range,
        geography=geography,
        source_url=source_url,
        retrieved_at=retrieved_at,
        source_key=source_key,
        now=now,
    )

    if decision is MatchDecision.REVIEW:
        candidates = [
            r for r in rows if (r["name_normalized"] or "") == name_normalized
        ]
        candidate_ids = []
        for candidate in candidates:
            create_review(
                conn,
                organization_id=org_id,
                candidate_id=candidate["id"],
                reason=reason.value,
                now=now,
            )
            candidate_ids.append(candidate["id"])
        return OrganizationMatch(org_id, True, decision, reason, candidate_ids)

    return OrganizationMatch(org_id, True, decision, None, [])


def upsert_organization(conn, **kwargs):
    """Backward-compatible wrapper: return ``(id, created)`` like TB's upsert."""
    result = match_organization(conn, **kwargs)
    return result.id, result.created


def list_names_and_domains(conn):
    """Return ``(names, domains)`` sets for dedup reads."""
    names = set()
    domains = set()
    for row in conn.execute("SELECT name, domain FROM organizations"):
        names.add(row["name"])
        if row["domain"]:
            domains.add(row["domain"])
    return names, domains


def copy_missing_fields(conn, *, target_id, source_id, now=None):
    """Fill the target's blank ``website``/``domain`` from the source org.

    Existing target values always win; only missing data is carried across a
    dedup merge.
    """
    source = conn.execute(
        "SELECT website, domain FROM organizations WHERE id = ?", (source_id,)
    ).fetchone()
    if source is None:
        return
    ts = now or now_iso()
    conn.execute(
        "UPDATE organizations SET "
        "website = COALESCE(NULLIF(website, ''), ?), "
        "domain = COALESCE(NULLIF(domain, ''), ?), "
        "updated_at = ? WHERE id = ?",
        (source["website"], source["domain"], ts, target_id),
    )


def delete_organization(conn, organization_id):
    """Delete a merged-away organization row.

    Callers must have already reassigned its people and prospects; the schema's
    ``RESTRICT`` foreign key from ``prospects`` enforces that ordering.
    """
    conn.execute("DELETE FROM organizations WHERE id = ?", (organization_id,))
