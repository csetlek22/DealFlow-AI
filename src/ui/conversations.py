"""Conversation history + manual message recording UI (T5).

Thin over ``services.conversation_service``: the page lists accepted contacts,
shows each contact's ordered message history, and records inbound (pasted) and
outbound (manually confirmed "delivered") messages. Every mutation goes through
the service layer, which owns the acceptance gate, DNC, state transitions, and
audit events. Nothing here sends to LinkedIn.
"""

import streamlit as st

from domain.connection_state import (
    DoNotContactError,
    InvalidTransition,
    UnresolvedReviewError,
    can_record_outbound,
)
from services import conversation_service
from storage.db import connect
from storage.ids import new_ulid

_INBOUND_SOURCES = ["paste", "manual-entry", "linkedin-export"]


def _submit_token(pid, direction):
    """Return a stable per-submission idempotency token for the service.

    Reused across a retried/failed submission, cleared on success so a genuinely
    new message gets a fresh token.
    """
    key = f"msg_token_{direction}_{pid}"
    token = st.session_state.get(key)
    if not token:
        token = new_ulid()
        st.session_state[key] = token
    return token


def _clear_token(pid, direction):
    st.session_state.pop(f"msg_token_{direction}_{pid}", None)


def _render_event(event):
    who = "You" if event["authored_by"] == "user" else "AI"
    arrow = "→" if event["direction"] == "outbound" else "←"
    st.markdown(
        f"**{arrow} {who}** · `{event['source']}` · {event['created_at']}"
    )
    st.write(event["content"])


def _render_message_form(conn, item):
    pid = item["prospect_id"]
    state = item["state"]
    outbound_allowed = can_record_outbound(state)

    st.markdown("### Record a message")
    direction = st.radio(
        "Direction",
        ["outbound", "inbound"],
        key=f"direction_{pid}",
        horizontal=True,
    )

    content = st.text_area(
        "Message text",
        key=f"msg_content_{pid}",
        height=120,
        placeholder="Paste or type the message…",
    )

    if direction == "outbound":
        if item["do_not_contact"]:
            st.info("Outbound messaging is blocked for this Do Not Contact person.")
            return
        if not outbound_allowed:
            st.info(
                f"Outbound messaging unlocks in MESSAGE_READY or "
                f"DISCOVERY_ACTIVE (current: {state})."
            )
            return
        source = "manual-entry"
        st.caption(
            "Recording marks this message as manually delivered. "
            "Nothing is sent automatically."
        )
    else:
        source = st.selectbox(
            "Source", _INBOUND_SOURCES, key=f"source_{pid}"
        )

    if st.button("Record message", key=f"record_{direction}_{pid}"):
        if not content.strip():
            st.warning("Message content is required.")
        else:
            token = _submit_token(pid, direction)
            try:
                conversation_service.record_message(
                    conn,
                    prospect_id=pid,
                    direction=direction,
                    content=content,
                    authored_by="user",
                    source=source,
                    source_event_key=token,
                )
                _clear_token(pid, direction)
                st.session_state.pop(f"msg_content_{pid}", None)
                st.success("Message recorded.")
                st.rerun()
            except (
                DoNotContactError,
                InvalidTransition,
                UnresolvedReviewError,
                ValueError,
            ) as exc:
                st.error(f"Could not record message: {exc}")


def render():
    st.set_page_config(page_title="Conversations", page_icon="💬", layout="wide")
    st.title("💬 Conversations")
    st.caption(
        "Review message history and record messages manually. "
        "Nothing is sent automatically."
    )

    conn = connect()
    try:
        conversations = conversation_service.list_conversations(conn)
        if not conversations:
            st.info(
                "No accepted contacts yet. Verify acceptance on the Outreach "
                "Queue page to start a conversation."
            )
            return

        labels = [
            f"{c['person_name'] or '(no person)'} · "
            f"{c['organization_name']} · {c['idea_name']}"
            for c in conversations
        ]
        choice = st.selectbox(
            "Contact", range(len(labels)), format_func=lambda i: labels[i]
        )
        item = conversations[choice]
        pid = item["prospect_id"]

        st.subheader(item["person_name"] or "(no person)")
        st.caption(f"{item['idea_name']} — {item['organization_name']}")
        if item["person_title"]:
            st.write(f"**Title:** {item['person_title']}")
        st.write(f"**State:** {item['state']}")

        if item["do_not_contact"]:
            st.warning(
                f"Do Not Contact (reason: {item['dnc_reason'] or 'unspecified'}). "
                "Outbound messaging is blocked; inbound messages may still be "
                "recorded."
            )

        st.markdown("### History")
        events = conversation_service.list_events(conn, pid)
        if not events:
            st.caption("No messages yet.")
        else:
            for event in events:
                with st.container(border=True):
                    _render_event(event)

        _render_message_form(conn, item)
    finally:
        conn.close()
