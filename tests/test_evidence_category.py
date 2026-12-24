"""Evidence category (T7): the ``evidence.category`` extension.

Covers the domain guard, the Pydantic boundary, the repository persistence, and
the end-to-end flow through ``evidence_service`` (LLM faked). The category is
independent of ``class``: ``class`` stays the provenance-of-truth, ``category``
is an orthogonal bucketing (problem / existing_solution / workflow_cost /
commercial_signal / other), and a ``NULL`` category means "unknown, not
categorized" — never fabricated.
"""

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain import evidence as rules
from schemas import EvidenceExtraction, ExtractedClaim, NextQuestion
from services import (
    connection_service,
    conversation_service,
    evidence_service,
    idea_service,
    identity_service,
    outreach_service,
)
from storage.db import connect
from storage.repositories import evidence as evidence_repo
from storage.repositories import prospects as prospects_repo


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


# --- domain: category guard ---


def test_canonical_categories_exist():
    assert rules.EVIDENCE_CATEGORIES == (
        "problem",
        "existing_solution",
        "workflow_cost",
        "commercial_signal",
        "other",
    )


def test_assert_valid_category_accepts_canonical_and_none():
    for category in rules.EVIDENCE_CATEGORIES:
        assert rules.assert_valid_category(category) == category
    assert rules.assert_valid_category(None) is None


def test_assert_valid_category_rejects_unknown():
    with pytest.raises(rules.InvalidEvidenceError):
        rules.assert_valid_category("fabricated_bucket")


# --- schema: Pydantic boundary ---


def test_extracted_claim_category_is_literal():
    claim = ExtractedClaim(text="takes 3 hours", category="workflow_cost")
    assert claim.category == "workflow_cost"

    unknown = ExtractedClaim(text="just a claim")
    assert unknown.category is None


def test_extracted_claim_rejects_unknown_category():
    with pytest.raises(ValidationError):
        ExtractedClaim(text="x", category="not-a-category")


# --- repository: persistence + historical NULL ---


def _prospect(conn, idea_id, name):
    org = identity_service.add_organization(
        conn, name=f"{name} Co", domain=f"{name.lower()}.example.com"
    )
    person_id, _ = identity_service.add_person(
        conn, name=name, organization_id=org.id
    )
    return identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
    )


def test_insert_evidence_persists_category_and_defaults_null(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")
    prospect_id = _prospect(conn, idea_id, "Jane")["id"]

    evidence_repo.insert_evidence(
        conn,
        prospect_id=prospect_id,
        cls=rules.CUSTOMER_STATEMENT,
        claim="RFQs take 3 hours",
        source="evt1",
        confidence=rules.HIGH,
        extraction_method=rules.LLM_STRUCTURED,
        category=rules.WORKFLOW_COST,
    )
    evidence_repo.insert_evidence(
        conn,
        prospect_id=prospect_id,
        cls=rules.AI_INFERENCE,
        claim="likely understaffed",
        source="evt1",
        confidence=rules.LOW,
        extraction_method=rules.LLM_STRUCTURED,
    )

    by_claim = {row["claim"]: row for row in evidence_repo.list_evidence(conn, prospect_id)}
    assert by_claim["RFQs take 3 hours"]["category"] == "workflow_cost"
    # A claim with no category is persisted as NULL, not fabricated.
    assert by_claim["likely understaffed"]["category"] is None
    # class stays independent of category.
    assert by_claim["RFQs take 3 hours"]["class"] == "customer_statement"


# --- service: end-to-end category flow (faked LLM) ---


class FakeChain:
    def __init__(self, results):
        self._results = list(results)

    def invoke(self, prompt):
        if not self._results:
            raise IndexError("no more fake results")
        return self._results.pop(0)


class FakeModel:
    def __init__(self, extractions=None, drafts=None):
        self._extractions = list(extractions or [])
        self._drafts = list(drafts or [])
        self._chains = {}

    def with_structured_output(self, schema):
        if schema in self._chains:
            return self._chains[schema]
        if schema is EvidenceExtraction:
            chain = FakeChain(self._extractions)
        elif schema is NextQuestion:
            chain = FakeChain(self._drafts)
        else:
            raise AssertionError(f"unexpected schema {schema}")
        self._chains[schema] = chain
        return chain


def _claim(text, kind="statement", quote=None, supports_hypothesis=None, category=None):
    return ExtractedClaim(
        text=text,
        kind=kind,
        quote=quote,
        supports_hypothesis=supports_hypothesis,
        category=category,
    )


def _message_ready_prospect(conn):
    idea_id = idea_service.create_idea(conn, name="Idea")
    org = identity_service.add_organization(conn, name="Acme", domain="acme.com")
    person_id, _ = identity_service.add_person(
        conn, name="Jane Doe", organization_id=org.id
    )
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="INVITE_READY",
    )
    pid = result["id"]
    outreach_service.save_note(conn, prospect_id=pid, note="Hello", language="en")
    outreach_service.record_invitation_sent(conn, prospect_id=pid, sent_by="alice")
    connection_service.record_acceptance(
        conn, prospect_id=pid, accepted_by="user", acceptance_method="manual"
    )
    connection_service.mark_message_ready(conn, prospect_id=pid)
    return pid


def test_extraction_persists_category_through_service(conn):
    prospect_id = _message_ready_prospect(conn)
    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="Each RFQ takes us about 3 hours to quote.",
        source_event_key="in-1",
    )

    model = FakeModel(
        extractions=[
            EvidenceExtraction(
                claims=[
                    _claim(
                        "RFQs take 3 hours",
                        quote="3 hours",
                        supports_hypothesis=True,
                        category="workflow_cost",
                    )
                ]
            )
        ]
    )
    result = evidence_service.analyze_and_draft(
        conn, prospect_id=prospect_id, model=model
    )

    assert result["evidence"][0]["category"] == "workflow_cost"
    assert result["evidence"][0]["class"] == rules.CUSTOMER_STATEMENT
    rows = evidence_repo.list_evidence(conn, prospect_id)
    assert len(rows) == 1
    assert rows[0]["category"] == "workflow_cost"
    assert rows[0]["class"] == rules.CUSTOMER_STATEMENT


def test_extraction_without_category_stays_null(conn):
    prospect_id = _message_ready_prospect(conn)
    conversation_service.record_message(
        conn,
        prospect_id=prospect_id,
        direction="inbound",
        content="We use spreadsheets today.",
        source_event_key="in-1",
    )

    model = FakeModel(
        extractions=[EvidenceExtraction(claims=[_claim("uses spreadsheets")])]
    )
    result = evidence_service.analyze_and_draft(
        conn, prospect_id=prospect_id, model=model
    )

    assert result["evidence"][0]["category"] is None
    rows = evidence_repo.list_evidence(conn, prospect_id)
    assert rows[0]["category"] is None
