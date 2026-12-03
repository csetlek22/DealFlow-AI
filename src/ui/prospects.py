"""Prospects UI page: shared organizations, people, and the dedup review queue.

Thin over ``services.identity_service`` and ``services.idea_service``: every
mutation goes through the service layer, which owns commits, rollbacks, audit
events, and the cross-idea active-outreach invariant. The page itself never
writes to the database or decides rules.
"""

import streamlit as st

from domain.connection_state import (
    DISCOVERED,
    INVITE_READY,
    INVITE_SENT,
    ConcurrentOutreachViolation,
    DoNotContactError,
)
from domain.dedup import DedupResolutionError
from services import identity_service, idea_service
from storage.db import connect

# Human-readable labels mapped to the service's canonical resolutions.
_RESOLUTION_CHOICES = {
    "Same company (merge)": "same",
    "Different companies (keep separate)": "distinct",
}


def _render_review_queue(conn):
    st.subheader("Dedup review queue")
    reviews = identity_service.list_pending_reviews(conn)
    if not reviews:
        st.caption("No pending dedup reviews.")
        return

    for review in reviews:
        with st.expander(
            f"{review['org_name']} ↔ {review['candidate_name']} "
            f"({review['reason']})"
        ):
            st.write(f"**Reason:** {review['reason']}")
            st.write(f"**Status:** {review['status']}")
            st.write(f"**Created:** {review['created_at']}")
            st.write(f"**Org domain:** {review['org_domain'] or '—'}")
            st.write(f"**Candidate domain:** {review['candidate_domain'] or '—'}")

            choice = st.radio(
                "Resolution",
                list(_RESOLUTION_CHOICES),
                key=f"resolution_{review['id']}",
            )
            note = st.text_area(
                "Note (optional)", key=f"note_{review['id']}"
            )
            if st.button("Resolve review", key=f"resolve_{review['id']}"):
                try:
                    identity_service.resolve_dedup_review(
                        conn,
                        review["id"],
                        resolution=_RESOLUTION_CHOICES[choice],
                        resolved_by="user",
                        note=note or None,
                    )
                    st.success("Dedup review resolved.")
                    st.rerun()
                except (DedupResolutionError, ValueError) as exc:
                    st.error(f"Could not resolve review: {exc}")


def _render_organizations(conn):
    st.subheader("Organizations")
    orgs = identity_service.list_organizations(conn)
    if not orgs:
        st.caption("No organizations yet.")
        return
    for org in orgs:
        st.write(
            f"- **{org['name']}** — "
            f"domain: {org['domain'] or '—'}, source: {org['source_key'] or '—'}"
        )


def _render_add_organization(conn):
    with st.form("add_organization", clear_on_submit=True):
        st.subheader("Add organization")
        name = st.text_input("Name")
        domain = st.text_input("Domain (optional)")
        if st.form_submit_button("Add organization"):
            if not name.strip():
                st.error("Organization name is required.")
            else:
                result = identity_service.add_organization(
                    conn, name=name, domain=domain or None
                )
                if result.created:
                    st.success(f"Created organization '{name.strip()}'.")
                else:
                    st.success(f"Matched existing organization '{name.strip()}'.")
                st.rerun()


def _render_add_person(conn):
    orgs = identity_service.list_organizations(conn)
    org_options = [None] + [o["id"] for o in orgs]
    org_label = {None: "(none)"} | {o["id"]: o["name"] for o in orgs}

    with st.form("add_person", clear_on_submit=True):
        st.subheader("Add person")
        name = st.text_input("Name")
        title = st.text_input("Title (optional)")
        linkedin = st.text_input("LinkedIn URL (optional)")
        email = st.text_input("Email (optional)")
        org_id = st.selectbox(
            "Organization",
            org_options,
            format_func=lambda oid: org_label[oid],
        )
        if st.form_submit_button("Add person"):
            if not name.strip():
                st.error("Person name is required.")
            else:
                person_id, created = identity_service.add_person(
                    conn,
                    name=name,
                    title=title or None,
                    linkedin_url=linkedin or None,
                    email=email or None,
                    organization_id=org_id,
                )
                if created:
                    st.success(f"Created person '{name.strip()}'.")
                else:
                    st.success(f"Matched existing person '{name.strip()}'.")
                st.rerun()


def _render_attach_person(conn):
    ideas = idea_service.list_ideas(conn)
    people = identity_service.list_people(conn)
    orgs = identity_service.list_organizations(conn)

    if not ideas or not people or not orgs:
        st.caption(
            "Create an idea, a person, and an organization before "
            "attaching a prospect."
        )
        return

    idea_options = [i["id"] for i in ideas]
    idea_label = {i["id"]: i["name"] for i in ideas}
    person_options = [p["id"] for p in people]
    person_label = {p["id"]: p["name"] for p in people}
    org_options = [o["id"] for o in orgs]
    org_label = {o["id"]: o["name"] for o in orgs}

    with st.form("attach_person", clear_on_submit=True):
        st.subheader("Attach person to idea")
        idea_id = st.selectbox(
            "Idea", idea_options, format_func=lambda i: idea_label[i]
        )
        person_id = st.selectbox(
            "Person", person_options, format_func=lambda p: person_label[p]
        )
        org_id = st.selectbox(
            "Organization", org_options, format_func=lambda o: org_label[o]
        )
        state = st.selectbox(
            "State", [DISCOVERED, INVITE_READY, INVITE_SENT]
        )
        if st.form_submit_button("Attach"):
            try:
                identity_service.attach_person_to_idea(
                    conn,
                    idea_id=idea_id,
                    organization_id=org_id,
                    person_id=person_id,
                    state=state,
                )
                st.success("Prospect attached.")
                st.rerun()
            except ConcurrentOutreachViolation as exc:
                st.error(f"Cannot attach: {exc}")
            except DoNotContactError as exc:
                st.error(f"Cannot attach: {exc}")
            except ValueError as exc:
                st.error(f"Cannot attach: {exc}")


def render():
    st.set_page_config(page_title="Prospects", page_icon="👥", layout="wide")
    st.title("👥 Prospects")
    st.caption("Shared organizations, people, and the dedup review queue.")

    conn = connect()
    try:
        _render_review_queue(conn)

        st.divider()
        _render_organizations(conn)

        st.divider()
        _render_add_organization(conn)

        st.divider()
        _render_add_person(conn)

        st.divider()
        _render_attach_person(conn)
    finally:
        conn.close()
