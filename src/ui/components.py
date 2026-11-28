"""Reusable Streamlit components for the outreach queue (T3).

The invitation-note editor is the single per-prospect component: an editable
note, a language toggle, a character counter, a copy affordance, and the manual
"invitation sent" confirmation. All mutations go through ``outreach_service``;
nothing here sends to LinkedIn.
"""

import streamlit as st

from domain.connection_state import (
    GateViolation,
    InvalidTransition,
    UnresolvedReviewError,
)
from domain.invite_note import InviteNoteTooLong
from services import outreach_service


def _seed_widgets(item):
    pid = item["prospect_id"]
    if f"note_{pid}" not in st.session_state:
        st.session_state[f"note_{pid}"] = item["note"] or ""
    if f"lang_{pid}" not in st.session_state:
        st.session_state[f"lang_{pid}"] = (
            item["language"] or item["playbook_language"] or "en"
        )


def render_invite_note_editor(conn, item):
    """Render one prospect's invitation-note editor + send confirmation."""
    pid = item["prospect_id"]
    state = item["state"]
    sent = item["sent_at"] is not None

    _seed_widgets(item)

    st.subheader(item["person_name"] or "(unnamed person)")
    st.caption(f"{item['idea_name']} — {item['organization_name']}")
    if item["person_title"]:
        st.write(f"**Title:** {item['person_title']}")
    if item["rationale"]:
        st.write(f"**Rationale:** {item['rationale']}")
    st.write(f"**State:** {state}")

    if sent:
        st.success(
            f"Invitation sent at {item['sent_at']} by {item['sent_by'] or '—'}"
        )
        return

    if state == "DISCOVERED":
        if st.button("Mark as qualified", key=f"qualify_{pid}"):
            try:
                outreach_service.mark_qualified(conn, prospect_id=pid)
                st.success("Prospect marked qualified.")
                st.rerun()
            except (InvalidTransition, ValueError) as exc:
                st.error(f"Could not qualify: {exc}")
        return

    if state == "REVIEW_REQUIRED":
        st.warning("Resolve the identity review before preparing an invitation.")
        return

    # QUALIFIED and INVITE_READY share the draft editor.
    note = st.text_area(
        "Invitation note",
        key=f"note_{pid}",
        height=100,
    )
    st.caption(f"{len(note)} / {item['max_chars']} characters")

    language = st.selectbox(
        "Language",
        ["en", "tr"],
        key=f"lang_{pid}",
    )

    # Copy affordance: Streamlit renders a copy button on code blocks.
    if note:
        st.code(note)

    c1, c2, c3 = st.columns(3)

    if c1.button("Generate", key=f"gen_{pid}"):
        try:
            new_note = outreach_service.generate_note(
                conn, prospect_id=pid, language=language
            )
            st.session_state[f"note_{pid}"] = new_note
            st.session_state[f"lang_{pid}"] = language
            st.rerun()
        except Exception as exc:  # surface model/validation errors to the user
            st.error(f"Generation failed: {exc}")

    if c2.button("Save draft", key=f"save_{pid}"):
        try:
            outreach_service.save_note(
                conn, prospect_id=pid, note=note, language=language
            )
            st.success("Draft saved.")
            st.rerun()
        except (InviteNoteTooLong, ValueError, GateViolation,
                InvalidTransition, UnresolvedReviewError) as exc:
            st.error(f"Could not save: {exc}")

    if state == "INVITE_READY":
        if c3.button("Invitation sent", key=f"send_{pid}"):
            try:
                outreach_service.record_invitation_sent(
                    conn, prospect_id=pid, sent_by="user"
                )
                st.success("Invitation recorded as sent.")
                st.rerun()
            except (GateViolation, InvalidTransition) as exc:
                st.error(f"Cannot record: {exc}")
    else:
        c3.caption("Save a draft to enable sending.")
