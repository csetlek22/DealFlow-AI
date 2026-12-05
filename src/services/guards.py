"""Shared service-layer guards.

These helpers were duplicated across the connection, conversation, outreach,
and identity services. Defining them once keeps the prospect lookup, the
unresolved-dedup-review gate, and the invariant-I6 unique-index translation
behaving identically everywhere.
"""

import sqlite3

from domain.connection_state import ConcurrentOutreachViolation, UnresolvedReviewError
from storage.repositories import dedup_reviews as dedup_reviews_repo
from storage.repositories import prospects as prospects_repo

# The exact message SQLite emits for the partial unique index that backs I6.
ACTIVE_OUTREACH_VIOLATION_MSG = "UNIQUE constraint failed: prospects.person_id"


def get_prospect(conn, prospect_id):
    """Return the prospect row, or raise ``ValueError`` if it does not exist."""
    prospect = prospects_repo.get_prospect(conn, prospect_id)
    if prospect is None:
        raise ValueError(f"Prospect not found: {prospect_id}")
    return prospect


def assert_no_unresolved_review(conn, prospect):
    """Raise ``UnresolvedReviewError`` if the prospect's org has a pending review."""
    if dedup_reviews_repo.has_pending_review(conn, prospect["organization_id"]):
        raise UnresolvedReviewError(
            f"Organization {prospect['organization_id']} has an unresolved "
            "deduplication review; this action is blocked."
        )


def raise_concurrent_outreach_if_duplicate(exc, person_id):
    """Translate the I6 unique-index ``IntegrityError`` into the domain error.

    No-op for any other error, so callers can ``raise`` the original after
    calling this. Must only be called after a rollback.
    """
    if not isinstance(exc, sqlite3.IntegrityError):
        return
    if str(exc).strip() != ACTIVE_OUTREACH_VIOLATION_MSG:
        return
    raise ConcurrentOutreachViolation(
        f"Person {person_id} already has active outreach in another idea."
    ) from exc


def assert_person_not_attached_elsewhere(conn, *, person_id, idea_id):
    """Enforce the one-person-one-Idea rule (spec #17) on every attach.

    Raises ``ConcurrentOutreachViolation`` when the person already has a
    prospect row in a *different* idea — regardless of that prospect's state
    (the I6 unique index only covers active-outreach states, so it is a
    backstop here, not the rule). No-op for org-level prospects
    (``person_id`` is ``None``) and for re-attaches within the same idea.
    """
    if not person_id:
        return
    for row in prospects_repo.list_by_person(conn, person_id):
        if row["idea_id"] != idea_id:
            raise ConcurrentOutreachViolation(
                f"Person {person_id} is already attached to another idea; "
                "the one-person-one-Idea rule allows a single Idea per person."
            )
