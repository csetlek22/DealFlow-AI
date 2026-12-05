"""Daily Run UI (T19, issue #19): trigger + run history + approval review (T21)
+ uncertain sends (T22).

Thin over ``services.daily_run_service``, ``services.approval_service`` and
``services.send_service``: the page triggers one run against the in-process
fake client (mock stage, ADR-003), renders the stored run records — status,
phase, stop reason, read/write counts — and holds the operator's approval
review queue: one decision (approve / reject / expire / edit) per staged
draft, with the full per-person context on screen. A run executes approved
sends one at a time and proves delivery by reading the conversation back;
whatever could not be confirmed (``uncertain``) is listed here for the
operator — never retried automatically. Every mutation goes through the
service layer, which owns the run record, the dedup, the reply-draft
lifecycle, and the audit trail.
"""

import streamlit as st

from domain.connection_state import InvalidTransition
from linkedin.fake import FakeLinkedInClient
from services import approval_service, daily_run_service, send_service
from storage.db import connect

TRIGGER_LABEL = "Start Daily Run"
APPROVE_LABEL = "Approve"
REJECT_LABEL = "Reject"
EXPIRE_LABEL = "Expire"
EDIT_LABEL = "Save edit"
BULK_APPROVE_LABEL = "Approve all pending"
UNCERTAIN_HEADER = "Uncertain sends"


def render():
    st.set_page_config(page_title="Daily Run", page_icon="▶️", layout="wide")
    st.title("▶️ Daily Run")
    st.caption(
        "Read the mock LinkedIn inbox once, save new replies without "
        "duplication, execute your approved sends, and record what the "
        "run did. Nothing is sent without your approval."
    )

    conn = connect()
    try:
        if st.button(TRIGGER_LABEL, type="primary"):
            with st.spinner("Running…"):
                run = daily_run_service.run_daily(
                    conn, client=FakeLinkedInClient()
                )
            if run["status"] == "completed":
                st.success(
                    f"Run completed: {run['read_count']} read, "
                    f"{run['write_count']} written."
                )
            else:
                st.warning(
                    f"Run {run['status']} at phase '{run['phase']}' "
                    f"({run['stop_reason']})."
                )
            _report_unmatched(run)

        _render_approvals(conn)
        _render_uncertain(conn)

        st.subheader("Run history")
        runs = daily_run_service.list_runs(conn)
        if not runs:
            st.info("No runs yet. Start one above.")
            return
        st.dataframe(
            [
                {
                    "Started": r["started_at"],
                    "Ended": r["ended_at"] or "",
                    "Status": r["status"],
                    "Phase": r["phase"],
                    "Reason": r["stop_reason"] or "",
                    "Reads": r["read_count"],
                    "Writes": r["write_count"],
                    "Unmatched": r["unmatched_count"],
                }
                for r in runs
            ],
            use_container_width=True,
        )
    finally:
        conn.close()


def _report_unmatched(run):
    """Surface participants nobody could match (US14): flagged, not silent."""
    unmatched = run.get("unmatched_count", 0)
    if unmatched:
        st.info(
            f"{unmatched} conversation participant(s) could not be matched "
            "to a person and are flagged for manual review "
            "(audit: daily_run_unmatched_participant)."
        )


def _render_approvals(conn):
    """Review queue: full context per message plus one decision per message."""
    st.subheader("Pending approvals")
    # Lazily revert approvals past their TTL so the queue stays truthful.
    approval_service.expire_stale(conn)
    pending = approval_service.list_pending(conn)
    if not pending:
        st.info("No pending approvals.")
        return

    st.caption(
        f"Each decision is audited and recorded. Approvals expire back to "
        f"pending after {approval_service.APPROVAL_TTL_DAYS} days, and "
        "approving sends nothing from this page."
    )

    if len(pending) > 1 and st.button(BULK_APPROVE_LABEL, key="approve_all"):
        result = approval_service.bulk_approve(
            conn, [row["id"] for row in pending]
        )
        if result["blocked"]:
            st.error(
                "Not approved (rules gate): "
                + "; ".join(
                    f"{b['draft_id']}: {b['reason']}" for b in result["blocked"]
                )
            )
            st.rerun()
        st.success(f"Approved {len(result['approved'])} draft(s).")
        st.rerun()

    for row in pending:
        with st.container(border=True):
            st.markdown(
                f"**{row['person_name'] or 'Unknown person'}** — "
                f"{row['idea_name']} · state `{row['prospect_state']}` · "
                f"draft v{row['draft_version']} · staged {row['created_at']}"
            )
            st.text(row["content"])
            edited = st.text_area(
                "Draft text",
                value=row["content"],
                key=f"draft_edit_{row['id']}",
                label_visibility="collapsed",
            )
            columns = st.columns(4)
            if columns[0].button(APPROVE_LABEL, key=f"approve_{row['id']}"):
                _decide(lambda: approval_service.approve(conn, row["id"]))
            elif columns[1].button(REJECT_LABEL, key=f"reject_{row['id']}"):
                _decide(lambda: approval_service.reject(conn, row["id"]))
            elif columns[2].button(EXPIRE_LABEL, key=f"expire_{row['id']}"):
                _decide(lambda: approval_service.expire(conn, row["id"]))
            elif columns[3].button(EDIT_LABEL, key=f"edit_{row['id']}"):
                if edited.strip() == (row["content"] or "").strip():
                    st.info("No changes to save.")
                else:
                    _decide(
                        lambda: approval_service.edit(
                            conn, row["id"], content=edited
                        )
                    )


def _decide(operation):
    """Run one operator decision; a gate refusal is shown, never swallowed."""
    try:
        operation()
    except (approval_service.ApprovalBlocked, InvalidTransition, ValueError) as exc:
        st.error(str(exc))
        return False
    st.rerun()
    return True


def _render_uncertain(conn):
    """Sends the run could not confirm: full context, human resolution only."""
    st.subheader(UNCERTAIN_HEADER)
    st.caption(
        "Delivery could not be confirmed by reading the conversation back. "
        "These are never retried automatically; each one needs the "
        "operator's resolution."
    )
    uncertain = send_service.list_uncertain(conn)
    if not uncertain:
        st.caption("No uncertain sends.")
        return
    import pandas as pd

    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Person": row["person_name"] or "",
                    "Idea": row["idea_name"],
                    "Content": row["content"],
                    "Detected": row["updated_at"],
                }
                for row in uncertain
            ]
        ),
        use_container_width=True,
    )
