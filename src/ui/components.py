"""Reusable Streamlit components for the outreach queue (T3/T4).

The invitation-note editor is the single per-prospect component: an editable
note, a language toggle, a character counter, a copy affordance, the manual
"invitation sent" confirmation, and (T4) the manual verified-acceptance
recording plus terminal state actions. All mutations go through
``outreach_service`` or ``connection_service``; nothing here sends to LinkedIn.
"""

import streamlit as st

from domain.connection_state import (
    ACCEPTANCE_METHODS,
    ACCEPTED_VERIFIED,
    ALLOWED_TRANSITIONS,
    DECLINED,
    DISCONNECTED,
    DISCOVERED,
    INVITE_READY,
    INVITE_SENT,
    OPTED_OUT,
    REVIEW_REQUIRED,
    TERMINAL_STATES,
    DoNotContactError,
    GateViolation,
    InvalidTransition,
    UnresolvedReviewError,
)
from domain.invite_note import InviteNoteTooLong
from services import connection_service, identity_service, outreach_service


def _seed_widgets(item):
    pid = item["prospect_id"]
    if f"note_{pid}" not in st.session_state:
        st.session_state[f"note_{pid}"] = item["note"] or ""
    if f"lang_{pid}" not in st.session_state:
        st.session_state[f"lang_{pid}"] = (
            item["language"] or item["playbook_language"] or "en"
        )


def _render_acceptance(conn, item):
    pid = item["prospect_id"]
    st.markdown("#### Record verified acceptance")
    st.caption(
        "Acceptance must be explicitly verified — a reply to the invitation "
        "is not acceptance."
    )
    method = st.selectbox(
        "How was acceptance verified?",
        ACCEPTANCE_METHODS,
        key=f"acceptance_method_{pid}",
    )
    if st.button("Record acceptance", key=f"accept_{pid}"):
        try:
            connection_service.record_acceptance(
                conn, prospect_id=pid, accepted_by="user", acceptance_method=method
            )
            st.success("Acceptance verified and recorded.")
            st.rerun()
        except (GateViolation, UnresolvedReviewError, DoNotContactError, ValueError) as exc:
            st.error(f"Cannot record acceptance: {exc}")


def _render_terminal_actions(conn, item):
    """Render opt-out/decline/disconnect where the transition table allows them."""
    pid = item["prospect_id"]
    state = item["state"]
    allowed = ALLOWED_TRANSITIONS.get(state, frozenset())

    actions = [
        ("Opt out", OPTED_OUT, connection_service.record_opt_out),
        ("Decline", DECLINED, connection_service.record_decline),
        ("Disconnect", DISCONNECTED, connection_service.record_disconnect),
    ]
    enabled = [a for a in actions if a[1] in allowed]
    if not enabled:
        return

    st.markdown("#### Terminal actions")
    cols = st.columns(len(enabled))
    for col, (label, _to_state, fn) in zip(cols, enabled):
        key = f"{label.lower().replace(' ', '_')}_{pid}"
        if col.button(label, key=key):
            try:
                fn(conn, prospect_id=pid)
                st.success(f"Prospect marked {label.lower()}.")
                st.rerun()
            except (InvalidTransition, ValueError) as exc:
                st.error(f"Could not {label.lower()}: {exc}")


def render_invite_note_editor(conn, item):
    """Render one prospect's invitation-note editor + acceptance controls."""
    pid = item["prospect_id"]
    state = item["state"]
    sent = item["sent_at"] is not None
    accepted = item["accepted_at"] is not None

    _seed_widgets(item)

    st.subheader(item["person_name"] or "(unnamed person)")
    st.caption(f"{item['idea_name']} — {item['organization_name']}")
    if item["person_title"]:
        st.write(f"**Title:** {item['person_title']}")
    if item["rationale"]:
        st.write(f"**Rationale:** {item['rationale']}")
    st.write(f"**State:** {state}")

    if item.get("do_not_contact"):
        st.warning(
            f"Do Not Contact (reason: {item['dnc_reason'] or 'unspecified'}). "
            "No further outreach is possible for this person."
        )
        return

    if st.button("Block person (Do Not Contact)", key=f"block_{pid}"):
        try:
            identity_service.block_person(conn, person_id=item["person_id"])
            st.success("Person blocked (Do Not Contact).")
            st.rerun()
        except ValueError as exc:
            st.error(f"Could not block: {exc}")

    if state in TERMINAL_STATES:
        st.info(f"Terminal state: {state}. No further follow-up is possible.")
        return

    if sent:
        st.success(
            f"Invitation sent at {item['sent_at']} by {item['sent_by'] or '—'}"
        )
        if state == INVITE_SENT:
            _render_acceptance(conn, item)
        elif accepted:
            st.success(
                f"Accepted at {item['accepted_at']} "
                f"(method: {item['acceptance_method'] or '—'})."
            )
            if state == ACCEPTED_VERIFIED:
                if st.button("Mark message ready", key=f"message_ready_{pid}"):
                    try:
                        connection_service.mark_message_ready(
                            conn, prospect_id=pid
                        )
                        st.success("Messaging unlocked.")
                        st.rerun()
                    except (
                        InvalidTransition,
                        UnresolvedReviewError,
                        DoNotContactError,
                        ValueError,
                    ) as exc:
                        st.error(f"Cannot unlock messaging: {exc}")
        _render_terminal_actions(conn, item)
        return

    if state == DISCOVERED:
        if st.button("Mark as qualified", key=f"qualify_{pid}"):
            try:
                outreach_service.mark_qualified(conn, prospect_id=pid)
                st.success("Prospect marked qualified.")
                st.rerun()
            except (InvalidTransition, ValueError) as exc:
                st.error(f"Could not qualify: {exc}")
        _render_terminal_actions(conn, item)
        return

    if state == REVIEW_REQUIRED:
        st.warning("Resolve the identity review before preparing an invitation.")
        _render_terminal_actions(conn, item)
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
                InvalidTransition, UnresolvedReviewError, DoNotContactError) as exc:
            st.error(f"Could not save: {exc}")

    if state == INVITE_READY:
        if c3.button("Invitation sent", key=f"send_{pid}"):
            try:
                outreach_service.record_invitation_sent(
                    conn, prospect_id=pid, sent_by="user"
                )
                st.success("Invitation recorded as sent.")
                st.rerun()
            except (GateViolation, InvalidTransition, DoNotContactError) as exc:
                st.error(f"Cannot record: {exc}")
    else:
        c3.caption("Save a draft to enable sending.")

    _render_terminal_actions(conn, item)
