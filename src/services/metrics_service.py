"""Idea-level validation metrics (T7, issue #13).

Read-only, deterministic aggregation over the local SQLite repositories for the
Validation Dashboard. No LLM, no writes, no fabricated probabilities: every
rate carries an explicit numerator and denominator, and a zero denominator
yields a ``None`` value. Evidence classes are never merged — direct customer
statements, AI inferences, external research, and unverified hypotheses are
tallied separately. Recurring problems are counted from ``customer_statement``
rows only (an AI inference is never a verified customer statement), deduplicated
by distinct people/organizations.

The UI renders this output; all SQL/query logic lives here, not in ``ui/``.
"""

from domain import evidence as rules
from domain.connection_state import MEETING_REQUESTED, QUALIFIED_OPPORTUNITY
from services import idea_service
from storage.repositories import ideas as ideas_repo

# Categories the dashboard surfaces; ``unknown`` buckets NULL/uncategorized rows
# so historical evidence is shown, never fabricated into a real category.
_CATEGORY_KEYS = (*rules.EVIDENCE_CATEGORIES, "unknown")
_QUALITY_KEYS = ("high", "medium", "low")


def _scalar(conn, sql, params=()):
    """Return the single integer result of ``sql``."""
    return conn.execute(sql, params).fetchone()[0]


def _rate(numerator, denominator):
    """Return a transparent rate dict; a zero denominator yields ``None``."""
    if not denominator:
        return {"numerator": numerator, "denominator": denominator, "value": None}
    return {
        "numerator": numerator,
        "denominator": denominator,
        "value": round(numerator / denominator, 4),
    }


def _load_config(conn, idea_id):
    """Return the idea's latest playbook config (default when absent)."""
    config, _ = idea_service.get_playbook_config(conn, idea_id)
    return config


def _funnel(conn, idea_id):
    """Return the five discovery-funnel counts plus commercial signals."""
    researched = _scalar(
        conn, "SELECT COUNT(*) FROM prospects WHERE idea_id = ?", (idea_id,)
    )
    invitations = _scalar(
        conn,
        "SELECT COUNT(*) FROM outreach o JOIN prospects p ON p.id = o.prospect_id "
        "WHERE p.idea_id = ? AND o.sent_at IS NOT NULL",
        (idea_id,),
    )
    accepted = _scalar(
        conn,
        "SELECT COUNT(*) FROM outreach o JOIN prospects p ON p.id = o.prospect_id "
        "WHERE p.idea_id = ? AND o.accepted_at IS NOT NULL",
        (idea_id,),
    )
    # A "response" is an accepted connection that has replied at least once, so
    # the numerator is a strict subset of ``accepted`` and the response rate
    # can never exceed 100%. Inbound events from non-accepted prospects (e.g.
    # a reply to the invitation before acceptance) do not count.
    responses = _scalar(
        conn,
        "SELECT COUNT(*) FROM outreach o JOIN prospects p ON p.id = o.prospect_id "
        "WHERE p.idea_id = ? AND o.accepted_at IS NOT NULL "
        "  AND EXISTS ("
        "    SELECT 1 FROM conversation_events e "
        "    WHERE e.prospect_id = o.prospect_id AND e.direction = 'inbound'"
        "  )",
        (idea_id,),
    )
    conversations = _scalar(
        conn,
        "SELECT COUNT(*) FROM ("
        "  SELECT e.prospect_id FROM conversation_events e "
        "  JOIN prospects p ON p.id = e.prospect_id "
        "  WHERE p.idea_id = ? "
        "  GROUP BY e.prospect_id "
        "  HAVING SUM(e.direction = 'inbound') > 0 "
        "     AND SUM(e.direction = 'outbound') > 0)",
        (idea_id,),
    )
    commercial = _scalar(
        conn,
        "SELECT COUNT(*) FROM prospects WHERE idea_id = ? AND state IN (?, ?)",
        (idea_id, MEETING_REQUESTED, QUALIFIED_OPPORTUNITY),
    )
    return {
        "researched_prospects": researched,
        "invitations_sent": invitations,
        "accepted_connections": accepted,
        "responses": responses,
        "discovery_conversations": conversations,
        "commercial_signals": commercial,
    }


def _evidence_rows(conn, idea_id):
    """Return evidence joined to its prospect (idea-scoped), with subject keys."""
    return conn.execute(
        "SELECT e.class, e.claim, e.source, e.confidence, e.supports_hypothesis, "
        "       e.category, p.person_id, p.organization_id "
        "FROM evidence e JOIN prospects p ON p.id = e.prospect_id "
        "WHERE p.idea_id = ?",
        (idea_id,),
    ).fetchall()


def _group_customer_claims(rows, category):
    """Group ``customer_statement`` claims of one category by claim text.

    Returns ``[{claim, count, distinct_people, distinct_organizations}]`` sorted
    by count descending, then claim. Only direct customer statements are
    counted — AI inferences are excluded so they are never presented as verified
    customer problems/solutions/costs/signals.
    """
    buckets = {}
    for r in rows:
        if r["class"] != rules.CUSTOMER_STATEMENT or r["category"] != category:
            continue
        claim = (r["claim"] or "").strip()
        if not claim:
            continue
        bucket = buckets.setdefault(
            claim, {"people": set(), "orgs": set(), "sources": set(), "count": 0}
        )
        bucket["count"] += 1
        if r["person_id"]:
            bucket["people"].add(r["person_id"])
        if r["organization_id"]:
            bucket["orgs"].add(r["organization_id"])
        if r["source"]:
            bucket["sources"].add(r["source"])
    out = [
        {
            "claim": claim,
            "count": bucket["count"],
            "distinct_people": len(bucket["people"]),
            "distinct_organizations": len(bucket["orgs"]),
            "sources": sorted(bucket["sources"]),
        }
        for claim, bucket in buckets.items()
    ]
    out.sort(key=lambda item: (-item["count"], item["claim"]))
    return out


def compute_idea_metrics(conn, idea_id):
    """Return validation metrics for one idea (pure read; no writes).

    Raises ``ValueError`` when the idea does not exist.
    """
    idea = ideas_repo.get_idea(conn, idea_id)
    if idea is None:
        raise ValueError(f"Idea not found: {idea_id}")
    config = _load_config(conn, idea_id)

    funnel = _funnel(conn, idea_id)
    rows = _evidence_rows(conn, idea_id)

    by_class = dict.fromkeys(rules.EVIDENCE_CLASSES, 0)
    by_category = dict.fromkeys(_CATEGORY_KEYS, 0)
    quality = dict.fromkeys(_QUALITY_KEYS, 0)
    support = contradict = undetermined = 0

    for r in rows:
        by_class[r["class"]] += 1
        by_category[r["category"] or "unknown"] += 1
        if r["confidence"] in quality:
            quality[r["confidence"]] += 1
        signal = r["supports_hypothesis"]
        if signal == 1:
            support += 1
        elif signal == 0:
            contradict += 1
        else:
            undetermined += 1

    unanswered = [
        {"claim": r["claim"], "source": r["source"]}
        for r in rows
        if r["class"] == rules.UNVERIFIED_HYPOTHESIS
    ]

    evidence_records = [
        {
            "claim": r["claim"],
            "class": r["class"],
            "category": r["category"],
            "confidence": r["confidence"],
            "supports_hypothesis": r["supports_hypothesis"],
            "source": r["source"],
        }
        for r in rows
    ]

    outbound_texts = [
        r["content"]
        for r in conn.execute(
            "SELECT e.content FROM conversation_events e "
            "JOIN prospects p ON p.id = e.prospect_id "
            "WHERE p.idea_id = ? AND e.direction = 'outbound'",
            (idea_id,),
        ).fetchall()
    ]
    evidence_texts = [r["claim"] for r in rows]
    research_gaps = rules.compute_missing_information(
        discovery_questions=config.discovery_questions,
        required_evidence=config.required_evidence,
        asked_texts=outbound_texts,
        evidence_texts=evidence_texts,
    )

    problem_hypothesis = config.problem_hypothesis
    if not problem_hypothesis:
        hypothesis_status = "no_hypothesis"
    elif not rows:
        hypothesis_status = "no_data"
    elif support > 0:
        hypothesis_status = "supported"
    elif contradict > 0:
        hypothesis_status = "contradicted"
    else:
        hypothesis_status = "unverified"

    return {
        "idea_id": idea["id"],
        "idea_name": idea["name"],
        "status": idea["status"],
        "hypothesis": idea["hypothesis"],
        "problem_hypothesis": problem_hypothesis,
        "funnel": funnel,
        "rates": {
            "invitation_sent_rate": _rate(
                funnel["invitations_sent"], funnel["researched_prospects"]
            ),
            "acceptance_rate": _rate(
                funnel["accepted_connections"], funnel["invitations_sent"]
            ),
            "response_rate": _rate(
                funnel["responses"], funnel["accepted_connections"]
            ),
            "discovery_conversation_rate": _rate(
                funnel["discovery_conversations"], funnel["accepted_connections"]
            ),
        },
        "sample_size": funnel["researched_prospects"],
        "hypothesis_status": hypothesis_status,
        "hypothesis_support": {
            "support": support,
            "contradict": contradict,
            "undetermined": undetermined,
            "total": len(rows),
        },
        "evidence": {
            "by_class": by_class,
            "by_category": by_category,
            "quality": quality,
        },
        "recurring_problems": _group_customer_claims(rows, rules.PROBLEM),
        "existing_solutions": _group_customer_claims(rows, rules.EXISTING_SOLUTION),
        "workflow_costs": _group_customer_claims(rows, rules.WORKFLOW_COST),
        "commercial_signal_evidence": _group_customer_claims(
            rows, rules.COMMERCIAL_SIGNAL
        ),
        "unanswered_hypotheses": unanswered,
        "research_gaps": research_gaps,
        "evidence_records": evidence_records,
    }


def compute_all_ideas(conn):
    """Return per-idea metrics for every active idea (cross-idea comparison)."""
    ideas = ideas_repo.list_ideas(conn)
    return [compute_idea_metrics(conn, idea["id"]) for idea in ideas]
