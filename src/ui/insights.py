"""Validation dashboard UI (T7, issue #13): idea-level validation metrics.

Thin over ``services.metrics_service`` — this page only reads and renders. Every
rate is shown with its numerator and denominator; no probabilities, market
sizing, statistical significance, or success probabilities are fabricated.
Direct customer statements are visually separated from AI inferences and
unverified hypotheses, and recurring findings link back to their evidence
sources.
"""

import streamlit as st

from services import metrics_service
from storage.db import connect

_STATUS_LABELS = {
    "no_hypothesis": "No problem hypothesis configured",
    "no_data": "No evidence yet",
    "supported": "Supported by customer statements",
    "contradicted": "Contradicted by customer statements",
    "unverified": "Unverified (no supporting statements)",
}


def _rate_text(rate):
    """Render a rate as its fraction; a zero denominator is '—' (not 0)."""
    if rate["value"] is None:
        return "—"
    return f"{rate['numerator']}/{rate['denominator']}"


def _comparison_rows(all_metrics):
    rows = []
    for m in all_metrics:
        f = m["funnel"]
        rows.append(
            {
                "Idea": m["idea_name"],
                "Researched": f["researched_prospects"],
                "Invited": f["invitations_sent"],
                "Accepted": f["accepted_connections"],
                "Responses": f["responses"],
                "Conversations": f["discovery_conversations"],
                "Commercial": f["commercial_signals"],
                "Acceptance (accepted/invited)": _rate_text(
                    m["rates"]["acceptance_rate"]
                ),
                "Response (responded/accepted)": _rate_text(
                    m["rates"]["response_rate"]
                ),
                "Hypothesis": _STATUS_LABELS.get(
                    m["hypothesis_status"], m["hypothesis_status"]
                ),
            }
        )
    return rows


def _render_funnel(m):
    st.markdown("### Discovery funnel")
    f = m["funnel"]
    cols = st.columns(6)
    cols[0].metric("Researched", f["researched_prospects"])
    cols[1].metric("Invitations sent", f["invitations_sent"])
    cols[2].metric("Accepted", f["accepted_connections"])
    cols[3].metric("Responses", f["responses"])
    cols[4].metric("Conversations", f["discovery_conversations"])
    cols[5].metric("Commercial signals", f["commercial_signals"])

    st.markdown("**Rates (numerator/denominator)**")
    r = m["rates"]
    st.write(
        f"- Invitation sent: {_rate_text(r['invitation_sent_rate'])}"
        f"  ·  Acceptance: {_rate_text(r['acceptance_rate'])}"
        f"  ·  Response: {_rate_text(r['response_rate'])}"
        f"  ·  Discovery conversation: {_rate_text(r['discovery_conversation_rate'])}"
    )
    st.caption(f"Sample size (researched prospects): {m['sample_size']}")


def _render_evidence(m):
    st.markdown("### Evidence")
    st.markdown("**By class** (provenance is never merged)")
    st.dataframe(
        [
            {"class": cls, "count": count}
            for cls, count in m["evidence"]["by_class"].items()
        ]
    )
    st.markdown("**By category**")
    st.dataframe(
        [
            {"category": cat, "count": count}
            for cat, count in m["evidence"]["by_category"].items()
        ]
    )
    st.markdown("**Confidence (source reliability)**")
    st.dataframe(
        [
            {"confidence": level, "count": count}
            for level, count in m["evidence"]["quality"].items()
        ]
    )

    hs = m["hypothesis_support"]
    st.markdown(
        f"**Hypothesis support** — {hs['support']} support, "
        f"{hs['contradict']} contradict, {hs['undetermined']} undetermined "
        f"({hs['total']} evidence rows total)."
    )


def _render_claim_group(title, items, empty="None recorded."):
    st.markdown(f"**{title}**")
    if not items:
        st.caption(empty)
        return
    for item in items:
        label = (
            f"{item['claim']} — {item['count']} statement(s), "
            f"{item['distinct_people']} person(s), "
            f"{item['distinct_organizations']} organization(s)"
        )
        with st.expander(label):
            st.write(f"Sources: {', '.join(item['sources']) or '—'}")


def _render_idea(m):
    st.subheader(m["idea_name"])
    st.caption(f"Status: {m['status']}")
    st.write(f"**Idea hypothesis:** {m['hypothesis'] or '—'}")
    st.write(f"**Problem hypothesis:** {m['problem_hypothesis'] or '—'}")
    st.write(
        f"**Validation status:** "
        f"{_STATUS_LABELS.get(m['hypothesis_status'], m['hypothesis_status'])}"
    )

    _render_funnel(m)
    st.divider()
    _render_evidence(m)

    st.divider()
    st.markdown("### Customer findings (direct statements only)")
    _render_claim_group(
        "Recurring problems", m["recurring_problems"], "No problems recorded."
    )
    _render_claim_group(
        "Existing solutions", m["existing_solutions"], "No solutions recorded."
    )
    _render_claim_group(
        "Workflow costs", m["workflow_costs"], "No workflow costs recorded."
    )
    _render_claim_group(
        "Commercial signals", m["commercial_signal_evidence"],
        "No commercial-signal statements recorded.",
    )

    st.divider()
    st.markdown("### Unanswered hypotheses")
    if not m["unanswered_hypotheses"]:
        st.caption("None.")
    else:
        for h in m["unanswered_hypotheses"]:
            st.write(f"- {h['claim']}  ·  source: `{h['source']}`")

    st.markdown("### Research gaps")
    if not m["research_gaps"]:
        st.caption("None.")
    else:
        for gap in m["research_gaps"]:
            st.write(f"- {gap}")

    with st.expander("Evidence records (source-linked)"):
        if not m["evidence_records"]:
            st.caption("No evidence recorded.")
        else:
            st.dataframe(m["evidence_records"])


def render():
    st.set_page_config(page_title="Validation Insights", page_icon="📊", layout="wide")
    st.title("📊 Validation Insights")
    st.caption(
        "Evidence-based validation progress across ideas. Rates show their "
        "numerator and denominator; nothing here is a fabricated probability."
    )

    conn = connect()
    try:
        all_metrics = metrics_service.compute_all_ideas(conn)
        if not all_metrics:
            st.info("No active ideas yet. Create or seed ideas on the Ideas page.")
            return

        st.markdown("## Idea comparison")
        st.dataframe(_comparison_rows(all_metrics))

        st.divider()
        st.markdown("## Idea detail")
        labels = [m["idea_name"] for m in all_metrics]
        choice = st.selectbox("Select an idea", range(len(labels)),
                              format_func=lambda i: labels[i])
        _render_idea(all_metrics[choice])
    finally:
        conn.close()
