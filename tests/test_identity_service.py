"""Service-level tests for shared organization/person/prospect identity (T2).

Covers the acceptance criteria:
- Domain match is authoritative (hard dedup).
- Name-only / conflicting-domain matches route to the review queue, not a merge.
- Person dedup by LinkedIn URL; re-import creates no second record.
- Source-aware idempotency: a stable ``source_key`` prevents duplicates.
- Attaching a person with active outreach in another idea raises
  ``ConcurrentOutreachViolation``.
- Every state-changing operation appends an audit event.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain.connection_state import ConcurrentOutreachViolation, InvalidTransition
from domain.dedup import DedupResolutionError, MatchDecision, ReviewReason
from services import identity_service, idea_service
from storage.db import connect


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


def _audit_rows(conn, action):
    return conn.execute(
        "SELECT * FROM audit_events WHERE action = ? ORDER BY created_at",
        (action,),
    ).fetchall()


def _make_idea(conn, name="Idea"):
    return idea_service.create_idea(conn, name=name)


def _make_org(conn, name="Acme Corp", domain=None):
    return identity_service.add_organization(conn, name=name, domain=domain)


def _make_person(conn, name="Jane Doe", organization_id=None, linkedin_url=None):
    return identity_service.add_person(
        conn, name=name, organization_id=organization_id, linkedin_url=linkedin_url
    )


# --- organizations ---


def test_add_organization_creates_and_audits(conn):
    result = identity_service.add_organization(conn, name="Acme Corp", domain="acme.com")

    assert result.created is True
    assert result.decision is MatchDecision.NEW
    assert result.candidate_ids == []

    audits = _audit_rows(conn, "organization_created")
    assert len(audits) == 1
    assert audits[0]["entity_type"] == "organization"
    assert audits[0]["entity_id"] == result.id


def test_add_organization_requires_name(conn):
    with pytest.raises(ValueError):
        identity_service.add_organization(conn, name="   ")


def test_add_organization_dedups_by_domain(conn):
    first = identity_service.add_organization(conn, name="Acme Corp", domain="acme.com")
    second = identity_service.add_organization(
        conn, name="Acme (renamed)", domain="acme.com"
    )

    assert first.created is True
    assert second.created is False
    assert second.id == first.id
    assert second.decision is MatchDecision.HARD_MATCH

    assert len(_audit_rows(conn, "organization_matched")) == 1


def test_add_organization_name_only_routes_to_review(conn):
    first = identity_service.add_organization(conn, name="Acme Inc", domain=None)
    second = identity_service.add_organization(conn, name="Acme Inc", domain=None)

    assert first.created is True
    assert first.decision is MatchDecision.NEW

    assert second.created is True
    assert second.decision is MatchDecision.REVIEW
    assert second.reason is ReviewReason.NAME_WITHOUT_DOMAIN
    assert second.candidate_ids == [first.id]

    reviews = identity_service.list_pending_reviews(conn)
    assert len(reviews) == 1
    assert reviews[0]["reason"] == "name_without_domain"
    assert reviews[0]["organization_id"] == second.id
    assert reviews[0]["candidate_id"] == first.id


def test_add_organization_conflicting_domain_routes_to_review(conn):
    first = identity_service.add_organization(conn, name="Acme Inc", domain="acme.com")
    second = identity_service.add_organization(conn, name="Acme Inc", domain="acme.eu")

    assert second.created is True
    assert second.decision is MatchDecision.REVIEW
    assert second.reason is ReviewReason.CONFLICTING_DOMAIN
    assert second.candidate_ids == [first.id]

    reviews = identity_service.list_pending_reviews(conn)
    assert len(reviews) == 1
    assert reviews[0]["reason"] == "conflicting_domain"


def test_add_organization_source_key_is_idempotent(conn):
    first = identity_service.add_organization(
        conn, name="Domainless Co", source_key="notion:page-1"
    )
    second = identity_service.add_organization(
        conn, name="Domainless Co", source_key="notion:page-1"
    )

    assert first.created is True
    assert second.created is False
    assert second.id == first.id
    assert second.decision is MatchDecision.HARD_MATCH


# --- people ---


def test_add_person_creates_and_audits(conn):
    person_id, created = _make_person(conn, name="Jane Doe")

    assert created is True
    audits = _audit_rows(conn, "person_created")
    assert len(audits) == 1
    assert audits[0]["entity_id"] == person_id


def test_add_person_requires_name(conn):
    with pytest.raises(ValueError):
        _make_person(conn, name="   ")


def test_add_person_dedups_by_linkedin(conn):
    first_id, created = _make_person(
        conn, name="Jane Doe", linkedin_url="https://linkedin.com/in/jane"
    )
    second_id, created_again = _make_person(
        conn, name="Jane Q. Doe", linkedin_url="https://www.linkedin.com/in/jane/"
    )

    assert created is True
    assert created_again is False
    assert second_id == first_id
    assert len(_audit_rows(conn, "person_matched")) == 1


def test_add_person_name_and_org_fallback(conn):
    org1 = _make_org(conn, name="Org One").id
    org2 = _make_org(conn, name="Org Two").id

    first_id, _ = _make_person(conn, name="Jane", organization_id=org1)
    same_id, created_again = _make_person(conn, name="Jane", organization_id=org1)
    other_id, other_created = _make_person(conn, name="Jane", organization_id=org2)

    assert created_again is False
    assert same_id == first_id
    assert other_created is True
    assert other_id != first_id


# --- prospects ---


def test_attach_person_creates_prospect_and_audits(conn):
    idea_id = _make_idea(conn)
    org = _make_org(conn, name="Acme", domain="acme.com")
    person_id, _ = _make_person(conn, name="Jane", organization_id=org.id)

    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )

    assert result["created"] is True
    audits = _audit_rows(conn, "prospect_created")
    assert len(audits) == 1
    assert audits[0]["entity_id"] == result["id"]


def test_attach_person_is_idempotent(conn):
    idea_id = _make_idea(conn)
    org = _make_org(conn, name="Acme", domain="acme.com")
    person_id, _ = _make_person(conn, name="Jane", organization_id=org.id)

    first = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )
    second = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )

    assert first["created"] is True
    assert second["created"] is False
    assert second["id"] == first["id"]

    count = conn.execute("SELECT COUNT(*) FROM prospects").fetchone()[0]
    assert count == 1
    assert len(_audit_rows(conn, "prospect_attached")) == 1


def test_attach_person_active_outreach_violation(conn):
    idea_a = _make_idea(conn, name="Idea A")
    idea_b = _make_idea(conn, name="Idea B")
    org = _make_org(conn, name="Acme", domain="acme.com")
    person_id, _ = _make_person(conn, name="Jane", organization_id=org.id)

    identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_a,
        organization_id=org.id,
        person_id=person_id,
        state="INVITE_SENT",
    )

    with pytest.raises(ConcurrentOutreachViolation):
        identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_b,
            organization_id=org.id,
            person_id=person_id,
            state="INVITE_SENT",
        )

    # Nothing was written for the blocked attach.
    count = conn.execute("SELECT COUNT(*) FROM prospects").fetchone()[0]
    assert count == 1


def test_attach_person_rejects_second_idea_attachment(conn):
    """Single-Idea rule (spec #17): a person attaches to exactly one Idea.

    A second attachment is rejected even when the first attach is not in an
    active-outreach state — the one-person-one-Idea rule is stricter than the
    I6 unique index alone.
    """
    idea_a = _make_idea(conn, name="Idea A")
    idea_b = _make_idea(conn, name="Idea B")
    org = _make_org(conn, name="Acme", domain="acme.com")
    person_id, _ = _make_person(conn, name="Jane", organization_id=org.id)

    identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_a,
        organization_id=org.id,
        person_id=person_id,
        state="INVITE_SENT",
    )

    with pytest.raises(ConcurrentOutreachViolation):
        identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_b,
            organization_id=org.id,
            person_id=person_id,
            state="DISCOVERED",
        )

    # Nothing was written for the blocked attach.
    count = conn.execute("SELECT COUNT(*) FROM prospects").fetchone()[0]
    assert count == 1


def test_attach_person_rejects_second_idea_after_terminal_state(conn):
    """The rule holds even when the first Idea's prospect is terminal."""
    from services import connection_service

    idea_a = _make_idea(conn, name="Idea A")
    idea_b = _make_idea(conn, name="Idea B")
    org = _make_org(conn, name="Acme", domain="acme.com")
    person_id, _ = _make_person(conn, name="Jane", organization_id=org.id)

    first = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_a,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )
    connection_service.record_disconnect(conn, prospect_id=first["id"])

    with pytest.raises(ConcurrentOutreachViolation):
        identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_b,
            organization_id=org.id,
            person_id=person_id,
            state="DISCOVERED",
        )

    count = conn.execute("SELECT COUNT(*) FROM prospects").fetchone()[0]
    assert count == 1


def test_attach_person_rejects_org_mismatch(conn):
    idea_id = _make_idea(conn)
    org_a = _make_org(conn, name="Org A", domain="a.com")
    org_b = _make_org(conn, name="Org B", domain="b.com")
    person_id, _ = _make_person(conn, name="Jane", organization_id=org_a.id)

    with pytest.raises(ValueError):
        identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_id,
            organization_id=org_b.id,
            person_id=person_id,
            state="DISCOVERED",
        )

    # Nothing was written for the blocked attach.
    count = conn.execute("SELECT COUNT(*) FROM prospects").fetchone()[0]
    assert count == 0


def test_attach_person_rejects_post_acceptance_state(conn):
    idea_id = _make_idea(conn)
    org = _make_org(conn, name="Acme", domain="acme.com")
    person_id, _ = _make_person(conn, name="Jane", organization_id=org.id)

    for state in ("ACCEPTED_VERIFIED", "MESSAGE_READY", "OPTED_OUT"):
        with pytest.raises(InvalidTransition):
            identity_service.attach_person_to_idea(
                conn,
                idea_id=idea_id,
                organization_id=org.id,
                person_id=person_id,
                state=state,
            )

    # Nothing was written for any of the blocked attaches.
    count = conn.execute("SELECT COUNT(*) FROM prospects").fetchone()[0]
    assert count == 0


def test_attach_person_rejects_missing_entities(conn):
    idea_id = _make_idea(conn)
    org = _make_org(conn, name="Acme", domain="acme.com")
    person_id, _ = _make_person(conn, name="Jane", organization_id=org.id)

    with pytest.raises(ValueError):
        identity_service.attach_person_to_idea(
            conn, idea_id="missing", organization_id=org.id, person_id=person_id
        )
    with pytest.raises(ValueError):
        identity_service.attach_person_to_idea(
            conn, idea_id=idea_id, organization_id="missing", person_id=person_id
        )
    with pytest.raises(ValueError):
        identity_service.attach_person_to_idea(
            conn, idea_id=idea_id, organization_id=org.id, person_id="missing"
        )


# --- dedup review resolution ---


def _review_pair(conn):
    """Return ``(candidate, duplicate, review_id)`` for a pending name match.

    ``candidate`` has a domain; ``duplicate`` is the same name without one, so
    the identity rules route it to the review queue instead of a silent merge.
    """
    candidate = _make_org(conn, name="Acme Inc", domain="acme.com")
    duplicate = identity_service.add_organization(conn, name="Acme Inc")
    reviews = identity_service.list_pending_reviews(conn)
    assert len(reviews) == 1
    return candidate, duplicate, reviews[0]["id"]


def test_resolve_dedup_review_same_merges_people_and_prospects(conn):
    import json

    candidate, duplicate, review_id = _review_pair(conn)
    idea_id = _make_idea(conn)
    person_id, _ = _make_person(
        conn, name="Jane Doe", organization_id=duplicate.id
    )
    attach = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=duplicate.id,
        person_id=person_id,
        state="DISCOVERED",
    )

    identity_service.resolve_dedup_review(
        conn,
        review_id,
        resolution="same",
        resolved_by="alice",
        note="same company",
    )

    person = conn.execute(
        "SELECT organization_id, dedup_key FROM people WHERE id = ?", (person_id,)
    ).fetchone()
    assert person["organization_id"] == candidate.id
    assert person["dedup_key"] == f"name:jane doe|org:{candidate.id}"

    prospect = conn.execute(
        "SELECT organization_id FROM prospects WHERE id = ?", (attach["id"],)
    ).fetchone()
    assert prospect["organization_id"] == candidate.id

    # The now-empty duplicate organization is gone; the review is resolved.
    assert conn.execute(
        "SELECT 1 FROM organizations WHERE id = ?", (duplicate.id,)
    ).fetchone() is None
    assert identity_service.list_pending_reviews(conn) == []

    audits = _audit_rows(conn, "dedup_review_resolved")
    assert len(audits) == 1
    assert audits[0]["entity_type"] == "dedup_review"
    assert audits[0]["entity_id"] == review_id
    assert audits[0]["actor"] == "alice"
    metadata = json.loads(audits[0]["metadata"])
    assert metadata == {"resolution": "same", "note": "same company"}


def test_resolve_dedup_review_same_copies_missing_domain_and_website(conn):
    candidate = _make_org(conn, name="Acme Inc", domain="acme.com")
    duplicate = identity_service.add_organization(
        conn, name="Acme Inc", website="https://www.acme.example"
    )
    review_id = identity_service.list_pending_reviews(conn)[0]["id"]

    identity_service.resolve_dedup_review(
        conn, review_id, resolution="same", resolved_by="alice"
    )

    row = conn.execute(
        "SELECT domain, website FROM organizations WHERE id = ?", (candidate.id,)
    ).fetchone()
    assert row["website"] == "https://www.acme.example"
    assert row["domain"] == "acme.com"
    assert conn.execute(
        "SELECT 1 FROM organizations WHERE id = ?", (duplicate.id,)
    ).fetchone() is None


def test_resolve_dedup_review_distinct_keeps_both_orgs(conn):
    candidate, duplicate, review_id = _review_pair(conn)
    person_id, _ = _make_person(
        conn, name="Jane Doe", organization_id=duplicate.id
    )

    identity_service.resolve_dedup_review(
        conn, review_id, resolution="distinct", resolved_by="bob"
    )

    # No merge: people and both organizations stay as they were.
    person = conn.execute(
        "SELECT organization_id FROM people WHERE id = ?", (person_id,)
    ).fetchone()
    assert person["organization_id"] == duplicate.id
    assert conn.execute(
        "SELECT 1 FROM organizations WHERE id = ?", (candidate.id,)
    ).fetchone() is not None
    assert conn.execute(
        "SELECT 1 FROM organizations WHERE id = ?", (duplicate.id,)
    ).fetchone() is not None
    assert identity_service.list_pending_reviews(conn) == []


def test_resolve_dedup_review_same_collision_aborts_and_stays_pending(conn):
    candidate, duplicate, review_id = _review_pair(conn)
    _make_person(conn, name="Jane Doe", organization_id=candidate.id)
    moved_id, _ = _make_person(
        conn, name="Jane Doe", organization_id=duplicate.id
    )

    with pytest.raises(DedupResolutionError):
        identity_service.resolve_dedup_review(
            conn, review_id, resolution="same", resolved_by="alice"
        )

    # The whole merge was rolled back: review pending, orgs and people intact.
    pending = identity_service.list_pending_reviews(conn)
    assert [r["id"] for r in pending] == [review_id]
    moved = conn.execute(
        "SELECT organization_id FROM people WHERE id = ?", (moved_id,)
    ).fetchone()
    assert moved["organization_id"] == duplicate.id
    assert conn.execute(
        "SELECT 1 FROM organizations WHERE id = ?", (duplicate.id,)
    ).fetchone() is not None
    assert _audit_rows(conn, "dedup_review_resolved") == []


def test_resolve_dedup_review_rejects_unknown_and_already_resolved(conn):
    _, _, review_id = _review_pair(conn)

    with pytest.raises(ValueError):
        identity_service.resolve_dedup_review(
            conn, "does-not-exist", resolution="same", resolved_by="alice"
        )

    identity_service.resolve_dedup_review(
        conn, review_id, resolution="distinct", resolved_by="alice"
    )
    with pytest.raises(ValueError):
        identity_service.resolve_dedup_review(
            conn, review_id, resolution="same", resolved_by="alice"
        )
