"""Outreach Queue UI page (T3): manual invitation-note drafting and send recording.

Thin over ``services.outreach_service``: the page reads the queue and renders
one editor per prospect; every mutation goes through the service layer, which
owns validation, the I2 gate, audit events, and the frozen-draft rule.
"""

import streamlit as st

from services import outreach_service
from storage.db import connect
from ui.components import render_invite_note_editor


def render():
    st.set_page_config(page_title="Outreach Queue", page_icon="✉️", layout="wide")
    st.title("✉️ Outreach Queue")
    st.caption(
        "Draft, copy, and manually record LinkedIn connection requests. "
        "Nothing is sent automatically."
    )

    conn = connect()
    try:
        queue = outreach_service.list_queue(conn)
        if not queue:
            st.info(
                "No person-scoped prospects yet. Attach a person to an idea "
                "on the Prospects page to build the outreach queue."
            )
            return

        for item in queue:
            with st.container(border=True):
                render_invite_note_editor(conn, item)
            st.divider()
    finally:
        conn.close()
