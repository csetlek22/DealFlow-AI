"""Metrics-service tests (T7 idea-level validation dashboard).

Deterministic aggregation over the local SQLite repositories, tested directly:
funnel counts with explicit denominators, no division by zero, evidence
class/category tallies, recurring-problem dedup by distinct people/orgs,
hypothesis support tallies, unanswered hypotheses, research-gap analysis, and
the "AI inference is never a verified customer statement" rule.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain import evidence as rules
from services import metrics_service
from storage.db import connect
from storage.ids import new_ulid, now_iso


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "dealflow.db"))
    yield c
    c.close()


# --- direct-SQL seeding (read-only metrics under test) ---


def _insert_idea(conn, name="Idea", hypothesis="Manual RFQ is slow"):
    idea_id = new_ulid()
    ts = now_iso()
    conn.execute(
        "INSERT INTO ideas (id, name, status, hypothesis, created_at, updated_at) "
        "VALUES (?, ?, 'active', ?, ?, ?)",
        (idea_id, name, hypothesis, ts, ts),
    )
    return idea_id


def _insert_playbook(conn, idea_id, **fields):
    from schemas import PlaybookConfig

    config = PlaybookConfig(**fields)
    version = 1
    pb_id = new_ulid()
    ts = now_iso()
    conn.execute(
        "INSERT INTO playbooks (id, idea_id, version, config, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (pb_id, idea_id, version, config.model_dump_json(), ts),
    )
    return pb_id


def _insert_org(conn, name, domain=None):
    org_id = new_ulid()
    ts = now_iso()
    conn.execute(
        "INSERT INTO organizations "
        "(id, name, name_normalized, domain, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (org_id, name, name.lower(), domain, ts, ts),
    )
    return org_id


def _insert_person(conn, org_id, name):
    person_id = new_ulid()
    ts = now_iso()
    conn.execute(
        "INSERT INTO people "
        "(id, organization_id, name, dedup_key, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (person_id, org_id, name, f"p:{person_id}", ts, ts),
    )
    return person_id


def _insert_prospect(conn, idea_id, org_id, person_id, state):
    prospect_id = new_ulid()
    ts = now_iso()
    conn.execute(
        "INSERT INTO prospects "
        "(id, idea_id, organization_id, person_id, state, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (prospect_id, idea_id, org_id, person_id, state, ts, ts),
    )
    return prospect_id


def _insert_outreach(conn, prospect_id, *, sent=False, accepted=False):
    outreach_id = new_ulid()
    ts = now_iso()
    conn.execute(
        "INSERT INTO outreach "
        "(id, prospect_id, note, char_count, language, sent_at, sent_by, "
        " accepted_at, accepted_by, acceptance_method, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            outreach_id,
            prospect_id,
            "Hi",
            2,
            "en",
            ts if sent else None,
            "alice" if sent else None,
            ts if accepted else None,
            "alice" if accepted else None,
            "manual" if accepted else None,
            ts,
            ts,
        ),
    )
    return outreach_id


def _next_seq(conn, prospect_id):
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM conversation_events "
        "WHERE prospect_id = ?",
        (prospect_id,),
    ).fetchone()
    return row[0]


def _insert_event(conn, prospect_id, direction, content):
    event_id = new_ulid()
    ts = now_iso()
    conn.execute(
        "INSERT INTO conversation_events "
        "(id, prospect_id, seq, direction, content, authored_by, source, created_at) "
        "VALUES (?, ?, ?, ?, ?, 'user', 'manual-entry', ?)",
        (event_id, prospect_id, _next_seq(conn, prospect_id), direction, content, ts),
    )
    return event_id


def _insert_evidence(
    conn,
    prospect_id,
    cls,
    claim,
    *,
    source="evt",
    confidence="medium",
    extraction_method="llm-structured",
    supports_hypothesis=None,
    category=None,
):
    evidence_id = new_ulid()
    ts = now_iso()
    conn.execute(
        "INSERT INTO evidence "
        "(id, prospect_id, class, claim, source, confidence, extraction_method, "
        " supports_hypothesis, category, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            evidence_id,
            prospect_id,
            cls,
            claim,
            source,
            confidence,
            extraction_method,
            supports_hypothesis,
            category,
            ts,
        ),
    )
    return evidence_id


# --- empty data / no division by zero ---


def test_empty_idea_returns_zero_funnel_and_null_rates(conn):
    idea_id = _insert_idea(conn, name="Empty")
    _insert_playbook(conn, idea_id, problem_hypothesis="Slow RFQ")

    m = metrics_service.compute_idea_metrics(conn, idea_id)

    assert m["idea_id"] == idea_id
    assert m["idea_name"] == "Empty"
    assert m["funnel"] == {
        "researched_prospects": 0,
        "invitations_sent": 0,
        "accepted_connections": 0,
        "responses": 0,
        "discovery_conversations": 0,
        "commercial_signals": 0,
    }
    assert m["sample_size"] == 0
    for rate in m["rates"].values():
        assert rate == {"numerator": 0, "denominator": 0, "value": None}
    assert m["hypothesis_status"] == "no_data"
    assert m["research_gaps"] == []
    assert m["unanswered_hypotheses"] == []
    assert m["recurring_problems"] == []


def test_idea_without_hypothesis_status(conn):
    idea_id = _insert_idea(conn, name="NoHyp", hypothesis="")

    m = metrics_service.compute_idea_metrics(conn, idea_id)

    assert m["hypothesis_status"] == "no_hypothesis"


def test_compute_idea_metrics_unknown_idea_raises(conn):
    with pytest.raises(ValueError):
        metrics_service.compute_idea_metrics(conn, "does-not-exist")


# --- funnel counts + explicit denominators ---


def test_funnel_counts_and_rates(conn):
    idea_id = _insert_idea(conn, name="Funnel")
    org1 = _insert_org(conn, "Acme", "acme.com")
    org2 = _insert_org(conn, "Beta", "beta.com")
    org3 = _insert_org(conn, "Gamma", "gamma.com")
    org4 = _insert_org(conn, "Delta", "delta.com")
    p1 = _insert_person(conn, org1, "A")
    p2 = _insert_person(conn, org2, "B")
    p3 = _insert_person(conn, org3, "C")
    p4 = _insert_person(conn, org4, "D")

    # Researched only.
    _insert_prospect(conn, idea_id, org1, p1, "DISCOVERED")
    # Invitation sent, not accepted.
    pr2 = _insert_prospect(conn, idea_id, org2, p2, "INVITE_SENT")
    _insert_outreach(conn, pr2, sent=True)
    # Accepted + one inbound reply.
    pr3 = _insert_prospect(conn, idea_id, org3, p3, "ACCEPTED_VERIFIED")
    _insert_outreach(conn, pr3, sent=True, accepted=True)
    _insert_event(conn, pr3, "inbound", "hi")
    # Accepted + two-way conversation.
    pr4 = _insert_prospect(conn, idea_id, org4, p4, "DISCOVERY_ACTIVE")
    _insert_outreach(conn, pr4, sent=True, accepted=True)
    _insert_event(conn, pr4, "outbound", "q?")
    _insert_event(conn, pr4, "inbound", "a!")

    m = metrics_service.compute_idea_metrics(conn, idea_id)

    assert m["funnel"] == {
        "researched_prospects": 4,
        "invitations_sent": 3,
        "accepted_connections": 2,
        "responses": 2,
        "discovery_conversations": 1,
        "commercial_signals": 0,
    }
    assert m["sample_size"] == 4
    assert m["rates"]["invitation_sent_rate"] == {
        "numerator": 3,
        "denominator": 4,
        "value": 0.75,
    }
    assert m["rates"]["acceptance_rate"] == {
        "numerator": 2,
        "denominator": 3,
        "value": round(2 / 3, 4),
    }
    assert m["rates"]["response_rate"] == {
        "numerator": 2,
        "denominator": 2,
        "value": 1.0,
    }
    assert m["rates"]["discovery_conversation_rate"] == {
        "numerator": 1,
        "denominator": 2,
        "value": 0.5,
    }


def test_responses_count_only_accepted_prospects_with_inbound(conn):
    idea_id = _insert_idea(conn, name="ResponseSubset")
    org1 = _insert_org(conn, "Acme", "acme.com")
    org2 = _insert_org(conn, "Beta", "beta.com")
    p1 = _insert_person(conn, org1, "A")
    p2 = _insert_person(conn, org2, "B")

    # Invitation sent (not accepted) that somehow has an inbound reply: must
    # not inflate the responses numerator nor let the rate exceed 100%.
    pr1 = _insert_prospect(conn, idea_id, org1, p1, "INVITE_SENT")
    _insert_outreach(conn, pr1, sent=True)
    _insert_event(conn, pr1, "inbound", "who are you?")
    # Accepted with an inbound reply: counts.
    pr2 = _insert_prospect(conn, idea_id, org2, p2, "ACCEPTED_VERIFIED")
    _insert_outreach(conn, pr2, sent=True, accepted=True)
    _insert_event(conn, pr2, "inbound", "hi")

    m = metrics_service.compute_idea_metrics(conn, idea_id)

    assert m["funnel"]["accepted_connections"] == 1
    assert m["funnel"]["responses"] == 1
    assert m["rates"]["response_rate"] == {
        "numerator": 1,
        "denominator": 1,
        "value": 1.0,
    }


def test_commercial_signals_count_meeting_and_opportunity(conn):
    idea_id = _insert_idea(conn, name="Signals")
    org = _insert_org(conn, "Acme", "acme.com")
    p1 = _insert_person(conn, org, "A")
    p2 = _insert_person(conn, org, "B")
    _insert_prospect(conn, idea_id, org, p1, "MEETING_REQUESTED")
    _insert_prospect(conn, idea_id, org, p2, "QUALIFIED_OPPORTUNITY")

    m = metrics_service.compute_idea_metrics(conn, idea_id)

    assert m["funnel"]["commercial_signals"] == 2


# --- evidence tallies, recurring problems, unanswered hypotheses ---


def test_evidence_tallies_and_recurring_problem_dedup(conn):
    idea_id = _insert_idea(conn, name="Evidence", hypothesis="")
    _insert_playbook(conn, idea_id, problem_hypothesis="Slow RFQ")
    org1 = _insert_org(conn, "Acme", "acme.com")
    org2 = _insert_org(conn, "Beta", "beta.com")
    org3 = _insert_org(conn, "Gamma", "gamma.com")
    p1 = _insert_person(conn, org1, "A")
    p2 = _insert_person(conn, org2, "B")
    p3 = _insert_person(conn, org3, "C")
    pr1 = _insert_prospect(conn, idea_id, org1, p1, "DISCOVERY_ACTIVE")
    pr2 = _insert_prospect(conn, idea_id, org2, p2, "DISCOVERY_ACTIVE")
    pr3 = _insert_prospect(conn, idea_id, org3, p3, "DISCOVERY_ACTIVE")

    _insert_evidence(
        conn, pr1, rules.CUSTOMER_STATEMENT, "slow RFQ",
        confidence=rules.HIGH, supports_hypothesis=1, category=rules.PROBLEM,
    )
    _insert_evidence(
        conn, pr2, rules.CUSTOMER_STATEMENT, "slow RFQ",
        confidence=rules.HIGH, supports_hypothesis=1, category=rules.PROBLEM,
    )
    _insert_evidence(
        conn, pr1, rules.CUSTOMER_STATEMENT, "manual process",
        confidence=rules.MEDIUM, category=rules.EXISTING_SOLUTION,
    )
    _insert_evidence(
        conn, pr3, rules.AI_INFERENCE, "slow RFQ",
        confidence=rules.LOW, category=rules.PROBLEM,
    )
    _insert_evidence(
        conn, pr3, rules.CUSTOMER_STATEMENT, "3 hours per quote",
        confidence=rules.MEDIUM, supports_hypothesis=0, category=rules.WORKFLOW_COST,
    )
    _insert_evidence(
        conn, pr2, rules.UNVERIFIED_HYPOTHESIS, "Hypothesis H",
        source="playbook:1", confidence=rules.LOW,
    )
    _insert_evidence(
        conn, pr3, rules.CUSTOMER_STATEMENT, "wants a demo",
        confidence=rules.HIGH, category=rules.COMMERCIAL_SIGNAL,
    )

    m = metrics_service.compute_idea_metrics(conn, idea_id)

    assert m["evidence"]["by_class"] == {
        "customer_statement": 5,
        "ai_inference": 1,
        "external_research": 0,
        "unverified_hypothesis": 1,
    }
    assert m["evidence"]["by_category"] == {
        "problem": 3,
        "existing_solution": 1,
        "workflow_cost": 1,
        "commercial_signal": 1,
        "other": 0,
        "unknown": 1,
    }
    assert m["evidence"]["quality"] == {"high": 3, "medium": 2, "low": 2}
    assert m["hypothesis_support"] == {
        "support": 2,
        "contradict": 1,
        "undetermined": 4,
        "total": 7,
    }
    assert m["hypothesis_status"] == "supported"

    # Recurring problems: customer statements only; the AI inference "slow RFQ"
    # must NOT be counted as a verified customer statement.
    assert m["recurring_problems"] == [
        {
            "claim": "slow RFQ",
            "count": 2,
            "distinct_people": 2,
            "distinct_organizations": 2,
            "sources": ["evt"],
        }
    ]
    assert m["existing_solutions"] == [
        {"claim": "manual process", "count": 1, "distinct_people": 1,
         "distinct_organizations": 1, "sources": ["evt"]}
    ]
    assert m["workflow_costs"] == [
        {"claim": "3 hours per quote", "count": 1, "distinct_people": 1,
         "distinct_organizations": 1, "sources": ["evt"]}
    ]
    assert m["commercial_signal_evidence"] == [
        {"claim": "wants a demo", "count": 1, "distinct_people": 1,
         "distinct_organizations": 1, "sources": ["evt"]}
    ]
    assert m["unanswered_hypotheses"] == [
        {"claim": "Hypothesis H", "source": "playbook:1"}
    ]
    # Every finding links back to its evidence record (source provenance).
    assert len(m["evidence_records"]) == 7
    assert all("source" in rec for rec in m["evidence_records"])


# --- research gaps ---


def test_research_gaps_from_playbook(conn):
    idea_id = _insert_idea(conn, name="Gaps", hypothesis="")
    _insert_playbook(
        conn,
        idea_id,
        problem_hypothesis="Slow RFQ",
        discovery_questions=["Current process", "Weekly volume", "Decision maker"],
        required_evidence=["Problem confirmed"],
    )
    org = _insert_org(conn, "Acme", "acme.com")
    person = _insert_person(conn, org, "A")
    pr = _insert_prospect(conn, idea_id, org, person, "DISCOVERY_ACTIVE")
    _insert_event(conn, pr, "outbound", "What is your current process?")
    _insert_evidence(
        conn, pr, rules.CUSTOMER_STATEMENT, "problem confirmed",
        confidence=rules.HIGH,
    )

    m = metrics_service.compute_idea_metrics(conn, idea_id)

    # "Current process" (asked) and "Problem confirmed" (evidence) are covered;
    # the remaining two discovery questions are the research gaps.
    assert m["research_gaps"] == ["Weekly volume", "Decision maker"]


# --- cross-idea comparison ---


def test_compute_all_ideas_returns_active_ideas(conn):
    _insert_idea(conn, name="One")
    _insert_idea(conn, name="Two")

    rows = metrics_service.compute_all_ideas(conn)

    assert [r["idea_name"] for r in rows] == ["One", "Two"]
    assert all(set(r["funnel"].keys()) for r in rows)
