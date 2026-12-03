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


def get_review(conn, review_id):
    """Return a dedup-review row by id, or ``None``."""
    return conn.execute(
        "SELECT id, organization_id, candidate_id, reason, status, "
        "       created_at, resolved_at "
        "FROM dedup_reviews WHERE id = ?",
        (review_id,),
    ).fetchone()


_RESOLUTION_STATUS = {
    "same": "resolved_same",
    "distinct": "resolved_distinct",
}


def resolve_review(conn, review_id, *, resolution, resolved_by, now=None):
    """Resolve a pending dedup review as ``same`` or ``distinct``.

    ``same`` marks the flagged organization as a duplicate of its candidate;
    ``distinct`` keeps both organizations separate. The status and
    ``resolved_at`` are recorded here; the service layer performs any merge and
    writes the audit event in the same transaction. Raises ``ValueError`` on an
    unknown resolution, an unknown review, or a review that is already resolved.
    """
    if resolution not in _RESOLUTION_STATUS:
        raise ValueError(
            f"Unknown resolution {resolution!r}; expected 'same' or 'distinct'."
        )

    review = get_review(conn, review_id)
    if review is None:
        raise ValueError(f"Unknown dedup review {review_id!r}.")
    if review["status"] != "pending":
        raise ValueError(
            f"Dedup review {review_id!r} is already resolved "
            f"(status {review['status']!r})."
        )

    ts = now or now_iso()
    conn.execute(
        "UPDATE dedup_reviews SET status = ?, resolved_at = ? WHERE id = ?",
        (_RESOLUTION_STATUS[resolution], ts, review_id),
    )
    return get_review(conn, review_id)
