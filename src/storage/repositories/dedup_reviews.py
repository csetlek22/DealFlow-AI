"""Deduplication review-queue repository (T2)."""

from storage.ids import new_ulid, now_iso


def create_review(conn, *, organization_id, candidate_id, reason, now=None):
    """Flag an uncertain organization match (a ``pending`` review row)."""
    review_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO dedup_reviews "
        "(id, organization_id, candidate_id, reason, status, created_at) "
        "VALUES (?, ?, ?, ?, 'pending', ?)",
        (review_id, organization_id, candidate_id, reason, ts),
    )
    return review_id


def list_pending_reviews(conn):
    """Return pending review-queue rows joined with both organization names."""
    return conn.execute(
        "SELECT r.id, r.organization_id, r.candidate_id, r.reason, r.status, "
        "       r.created_at, "
        "       o.name AS org_name, o.domain AS org_domain, "
        "       c.name AS candidate_name, c.domain AS candidate_domain "
        "FROM dedup_reviews r "
        "JOIN organizations o ON o.id = r.organization_id "
        "JOIN organizations c ON c.id = r.candidate_id "
        "WHERE r.status = 'pending' "
        "ORDER BY r.created_at ASC"
    ).fetchall()


def find_pending_for_org(conn, organization_id):
    """Return the pending review rows that flag a given organization."""
    return conn.execute(
        "SELECT r.id, r.candidate_id, r.reason, r.status, r.created_at, "
        "       c.name AS candidate_name, c.domain AS candidate_domain "
        "FROM dedup_reviews r "
        "JOIN organizations c ON c.id = r.candidate_id "
        "WHERE r.organization_id = ? AND r.status = 'pending'",
        (organization_id,),
    ).fetchall()


def has_pending_review(conn, organization_id):
    """Return ``True`` when the organization has any unresolved (pending) review.

    An organization is unresolved whether it appears as the flagged organization
    or as the candidate it might duplicate.
    """
    row = conn.execute(
        "SELECT 1 FROM dedup_reviews WHERE status = 'pending' "
        "AND (organization_id = ? OR candidate_id = ?) LIMIT 1",
        (organization_id, organization_id),
    ).fetchone()
    return row is not None
