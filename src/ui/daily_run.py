"""Daily Run UI (T19, issue #19): trigger + run history.

Thin over ``services.daily_run_service``: the page only triggers one run
against the in-process fake client (mock stage, ADR-003) and renders the
stored run records — status, phase, stop reason, read/write counts. Every
mutation goes through the service layer, which owns the run record, the
dedup, and the audit trail.
"""

import streamlit as st

from linkedin.fake import FakeLinkedInClient
from services import daily_run_service
from storage.db import connect

TRIGGER_LABEL = "Start Daily Run"


def render():
    st.set_page_config(page_title="Daily Run", page_icon="▶️", layout="wide")
    st.title("▶️ Daily Run")
    st.caption(
        "Read the mock LinkedIn inbox once, save new replies without "
        "duplication, and record what the run did. Nothing is sent "
        "automatically."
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
                }
                for r in runs
            ],
            use_container_width=True,
        )
    finally:
        conn.close()
