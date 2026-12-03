"""Settings UI (T8): user-initiated import, export, and deletion.

Thin over ``services.import_service`` and ``services.data_service``. Nothing
here reaches the network. The LinkedIn importer consumes a static export file
the user supplies; it is explicitly **not** a live sync and does **not** scrape
LinkedIn. Every import reports per-row outcomes (created / matched / skipped /
error) instead of failing silently, unsupported columns are reported by name,
and exports and deletions are auditable via the service layer.
"""

import streamlit as st

from services import data_service, idea_service, import_service
from storage.db import connect

PRIVACY_CAPTION = (
    "LinkedIn imports are a static snapshot of an export you provide — "
    "not a live sync, no scraping, and no network calls."
)

_FORMATS = {
    "Generic CSV": "csv",
    "LinkedIn connections export": "linkedin",
}
_DELETE_TYPES = ["prospect", "person", "organization", "idea"]


def _render_report(report):
    """Render a per-row import report (never drops rows silently)."""
    if not report:
        return
    st.markdown("#### Import report")
    st.write(
        f"Seen **{report['seen']}** row(s): "
        f"{report['created']} created, {report['matched']} matched, "
        f"{report['skipped']} skipped, {report['errors']} error(s)."
    )
    if report.get("unsupported_columns"):
        st.warning(
            "Unsupported columns were ignored: "
            + ", ".join(report["unsupported_columns"])
        )
    if report.get("rows"):
        st.dataframe(report["rows"], use_container_width=True)


def _render_import(conn):
    st.markdown("## Import")
    st.caption(PRIVACY_CAPTION)

    ideas = idea_service.list_ideas(conn)
    if not ideas:
        st.info("Create an idea first — imports attach prospects to an idea.")
        return

    labels = [idea["name"] for idea in ideas]
    choice = st.selectbox("Target idea for imports", labels, key="import_idea")
    idea_id = ideas[labels.index(choice)]["id"]

    source = st.radio(
        "Import source",
        list(_FORMATS),
        horizontal=True,
        key="import_source",
    )
    uploaded = st.file_uploader("Upload a CSV file", type=["csv"])
    pasted = st.text_area(
        "…or paste the CSV text",
        height=160,
        key="import_paste",
        help="The uploaded file takes precedence when both are provided.",
    )

    if st.button("Import", key="run_import"):
        csv_text = None
        if uploaded is not None:
            csv_text = uploaded.getvalue().decode("utf-8-sig")
        elif (pasted or "").strip():
            csv_text = pasted
        if csv_text is None:
            st.error("Provide a CSV file or paste CSV text first.")
            return

        kind = _FORMATS[source]
        if kind == "linkedin":
            report = import_service.import_linkedin_connections(
                conn, csv_text, idea_id=idea_id
            )
        else:
            report = import_service.import_csv(conn, csv_text, idea_id=idea_id)
        st.session_state["last_import_report"] = report

    _render_report(st.session_state.get("last_import_report"))


def _render_export(conn):
    st.markdown("## Export")
    st.caption(
        "Export is a one-time snapshot of your local data, not a live sync. "
        "Each export is recorded in the audit log."
    )

    fmt = st.radio("Export format", ["json", "csv"], horizontal=True,
                   key="export_format")

    if st.button("Prepare export", key="run_export"):
        st.session_state["export_payload"] = data_service.export_data(conn, fmt=fmt)

    payload = st.session_state.get("export_payload")
    if payload is None:
        return

    if fmt == "json":
        st.download_button(
            "Download JSON",
            data=payload,
            file_name="dealflow_export.json",
            mime="application/json",
            key="download_json",
        )
        return

    for table, csv_text in payload.items():
        with st.expander(f"{table} ({len(csv_text.splitlines()) - 1} row(s))"):
            st.download_button(
                f"Download {table}.csv",
                data=csv_text,
                file_name=f"{table}.csv",
                mime="text/csv",
                key=f"download_{table}",
            )


def _render_delete(conn):
    st.markdown("## Delete")
    st.caption(
        "Deletion is permanent and user-initiated. Related records are removed "
        "per the schema's cascade rules. An entity still referenced by a "
        "restricted record is reported as blocked, not partially deleted."
    )

    entity_type = st.selectbox("Entity type", _DELETE_TYPES, key="delete_type")
    entity_id = st.text_input("Entity id", key="delete_id")
    confirmed = st.checkbox(
        "I understand this deletion cannot be undone.", key="delete_confirm"
    )

    if st.button("Delete", key="run_delete"):
        if not (entity_id or "").strip():
            st.error("Enter the id of the entity to delete.")
            return
        if not confirmed:
            st.error("Confirm that you understand this cannot be undone.")
            return
        result = data_service.delete_entity(
            conn, entity_type, entity_id.strip()
        )
        st.session_state["last_delete_result"] = result

    result = st.session_state.get("last_delete_result")
    if not result:
        return
    if result["deleted"]:
        st.success(f"Deleted {result['entity_type']} {result['entity_id']}.")
    else:
        st.warning(
            f"Deletion blocked ({result['blocked_reason']}); nothing was removed."
        )


def render():
    st.set_page_config(page_title="Settings", page_icon="⚙️", layout="wide")
    st.title("⚙️ Settings")
    st.caption(
        "User-initiated import, export, and deletion of your local data. "
        "All operations are auditable."
    )

    conn = connect()
    try:
        import_tab, export_tab, delete_tab = st.tabs(
            ["Import", "Export", "Delete"]
        )
        with import_tab:
            _render_import(conn)
        with export_tab:
            _render_export(conn)
        with delete_tab:
            _render_delete(conn)
    finally:
        conn.close()
