"""Shared organization/person/prospect identity service (T2).

Transactional orchestration over the organization, person, prospect, and
deduplication-review repositories. Every state-changing operation writes an
``audit_events`` row in the same transaction as the mutation (append-only), and
the cross-idea active-outreach invariant (I6) is enforced here — with the
partial UNIQUE index ``idx_one_active_outreach_per_person`` as the database
backstop — so a bare SQLite constraint error is never surfaced to the user.
"""

import sqlite3

from domain.connection_state import (
    ACTIVE_OUTREACH_STATES,
    DNC_REASON_BLOCKED,
    ConcurrentOutreachViolation,
    assert_attachable_state,
)
from services import dnc as dnc_guard
from storage.repositories import audit as audit_repo
from storage.repositories import dedup_reviews as dedup_reviews_repo
from storage.repositories import ideas as ideas_repo
from storage.repositories import organizations as organizations_repo
from storage.repositories import people as people_repo
from storage.repositories import prospects as prospects_repo

# The exact message SQLite emits for the partial unique index that backs I6.
_ACTIVE_OUTREACH_VIOLATION_MSG = "UNIQUE constraint failed: prospects.person_id"


# --- organizations ---

def add_organization(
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
    actor="user",
):
    """Insert or reuse an organization using domain-first dedup (issue #8).

    Returns an ``OrganizationMatch`` with ``id``, ``created``, ``decision``,
    ``reason``, and ``candidate_ids``. Ambiguous name matches route to the
    ``dedup_reviews`` queue rather than silently merging.
    """
    name = (name or "").strip()
    if not name:
        raise ValueError("Organization name is required.")

    try:
        result = organizations_repo.match_organization(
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
        )
        metadata = {}
        if result.decision is not None:
            metadata["decision"] = result.decision.value
        if result.reason is not None:
            metadata["reason"] = result.reason.value
        if result.candidate_ids:
            metadata["candidate_ids"] = result.candidate_ids
        audit_repo.write_audit(
            conn,
            entity_type="organization",
            entity_id=result.id,
            action="organization_created" if result.created else "organization_matched",
            actor=actor,
            metadata=metadata,
        )
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise


def list_organizations(conn):
    return organizations_repo.list_organizations(conn)


def list_pending_reviews(conn):
    return dedup_reviews_repo.list_pending_reviews(conn)


# --- people ---

def add_person(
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
    actor="user",
):
    """Insert a person, or reuse the existing one by LinkedIn/name identity.

    Returns ``(person_id, created)``.
    """
    name = (name or "").strip()
    if not name:
        raise ValueError("Person name is required.")

    try:
        person_id, created = people_repo.upsert_person(
            conn,
            name=name,
            organization_id=organization_id,
            title=title,
            linkedin_url=linkedin_url,
            email=email,
            email_source=email_source,
            confidence=confidence,
            source_url=source_url,
            retrieved_at=retrieved_at,
        )
        audit_repo.write_audit(
            conn,
            entity_type="person",
            entity_id=person_id,
            action="person_created" if created else "person_matched",
            actor=actor,
        )
        conn.commit()
        return person_id, created
    except Exception:
        conn.rollback()
        raise


def list_people(conn):
    return people_repo.list_people(conn)


def block_person(conn, *, person_id, actor="user"):
    """Mark a person as globally do-not-contact (reason 'blocked').

    Person-scoped and spans every idea: once blocked, no outreach action on the
    person can be activated, sent, accepted, or messaged (see the DNC guards).
    Writes a transactional ``dnc_set`` audit event. Idempotent: re-blocking a
    person that is already DNC still records a fresh audit row.
    """
    person = people_repo.get_person(conn, person_id)
    if person is None:
        raise ValueError(f"Person not found: {person_id}")

    try:
        people_repo.set_dnc(conn, person_id, reason=DNC_REASON_BLOCKED, actor=actor)
        audit_repo.write_audit(
            conn,
            entity_type="person",
            entity_id=person_id,
            action="dnc_set",
            actor=actor,
            metadata={"reason": DNC_REASON_BLOCKED},
        )
        conn.commit()
        return people_repo.get_person(conn, person_id)
    except Exception:
        conn.rollback()
        raise


# --- prospects ---

def attach_person_to_idea(
    conn,
    *,
    idea_id,
    organization_id,
    person_id,
    state="DISCOVERED",
    actor="user",
    existing_connection=False,
):
    """Attach a person to an idea as a prospect (idempotent).

    When ``existing_connection`` is true the person is already connected on
    LinkedIn, so a fresh invitation must not be queued: the prospect is routed
    to ``REVIEW_REQUIRED`` with reason ``existing_connection`` instead (T8).

    Raises ``ConcurrentOutreachViolation`` when the person already has an active
    (non-terminal) outreach in another idea (I6). Returns
    ``{"id", "state", "created", "review_required", "review_reason"}``.
    """
    assert_attachable_state(state)
    effective_state = "REVIEW_REQUIRED" if existing_connection else state
    if ideas_repo.get_idea(conn, idea_id) is None:
        raise ValueError(f"Idea not found: {idea_id}")
    person = people_repo.get_person(conn, person_id)
    if person is None:
        raise ValueError(f"Person not found: {person_id}")
    if organizations_repo.get_organization(conn, organization_id) is None:
        raise ValueError(f"Organization not found: {organization_id}")
    if (
        person["organization_id"] is not None
        and person["organization_id"] != organization_id
    ):
        raise ValueError(
            f"Person {person_id} belongs to organization "
            f"{person['organization_id']}, not {organization_id}."
        )

    if effective_state in ACTIVE_OUTREACH_STATES:
        dnc_guard.assert_person_not_dnc(conn, person_id, action="activate outreach")
        existing = prospects_repo.find_active_outreach_for_person(
            conn, person_id, exclude_idea_id=idea_id
        )
        if existing is not None:
            raise ConcurrentOutreachViolation(
                f"Person {person_id} already has active outreach "
                f"in idea {existing['idea_id']}."
            )

    try:
        result = prospects_repo.attach_person(
            conn,
            idea_id=idea_id,
            organization_id=organization_id,
            person_id=person_id,
            state=effective_state,
        )
        if existing_connection:
            prospects_repo.route_to_review(
                conn, result["id"], reason="existing_connection"
            )
            audit_repo.write_audit(
                conn,
                entity_type="prospect",
                entity_id=result["id"],
                action="prospect_review_routed",
                actor=actor,
                metadata={
                    "idea_id": idea_id,
                    "person_id": person_id,
                    "reason": "existing_connection",
                },
            )
        audit_repo.write_audit(
            conn,
            entity_type="prospect",
            entity_id=result["id"],
            action="prospect_created" if result["created"] else "prospect_attached",
            actor=actor,
            metadata={
                "idea_id": idea_id,
                "person_id": person_id,
                "state": effective_state,
            },
        )
        conn.commit()
        return {
            **result,
            "state": effective_state,
            "review_required": bool(existing_connection),
            "review_reason": "existing_connection" if existing_connection else None,
        }
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        if str(exc).strip() == _ACTIVE_OUTREACH_VIOLATION_MSG:
            raise ConcurrentOutreachViolation(
                f"Person {person_id} already has active outreach in another idea."
            ) from exc
        raise
    except Exception:
        conn.rollback()
        raise
