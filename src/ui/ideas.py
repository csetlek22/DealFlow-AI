"""Ideas UI page: manage idea workspaces and their versioned playbooks.

Thin over ``services.idea_service``: every mutation goes through the service
layer, which owns commits, rollbacks, and audit events. The page itself never
writes to the database or decides rules.
"""

import streamlit as st

from schemas import PlaybookConfig
from services import idea_service
from services.seed_data import SEED_PLAYBOOKS, playbook_fields
from storage.db import connect


def _render_create_form(conn):
    with st.form("create_idea", clear_on_submit=True):
        st.subheader("New idea")
        name = st.text_input("Name")
        hypothesis = st.text_area("Hypothesis")
        if st.form_submit_button("Create idea"):
            if not name.strip():
                st.error("Idea name is required.")
            else:
                idea_service.create_idea(conn, name=name, hypothesis=hypothesis)
                st.success(f"Created idea '{name.strip()}'.")
                st.rerun()


def _render_idea_details(conn, idea):
    idea_id = idea["id"]
    st.subheader(idea["name"])
    st.caption(f"Status: {idea['status']}")

    hypothesis = idea_service.get_idea(conn, idea_id)["hypothesis"]
    st.write(f"**Hypothesis:** {hypothesis or '—'}")

    if idea["status"] == "active":
        if st.button("Archive idea", key=f"archive_{idea_id}"):
            idea_service.archive_idea(conn, idea_id=idea_id)
            st.rerun()
    else:
        if st.button("Unarchive idea", key=f"unarchive_{idea_id}"):
            idea_service.unarchive_idea(conn, idea_id=idea_id)
            st.rerun()

    with st.expander("Edit idea"):
        with st.form(f"edit_idea_{idea_id}"):
            new_name = st.text_input("Name", value=idea["name"])
            new_hypothesis = st.text_area("Hypothesis", value=idea["hypothesis"])
            if st.form_submit_button("Save changes"):
                if not new_name.strip():
                    st.error("Idea name is required.")
                else:
                    idea_service.update_idea(
                        conn,
                        idea_id=idea_id,
                        name=new_name,
                        hypothesis=new_hypothesis,
                    )
                    st.success("Idea updated.")
                    st.rerun()

    st.write("### Playbooks")
    versions = idea_service.list_playbooks(conn, idea_id)
    if versions:
        for row in versions:
            config = PlaybookConfig.model_validate_json(row["config"])
            with st.expander(f"Version {row['version']}"):
                st.json(config.model_dump())
    else:
        st.caption("No playbook yet.")

    _render_playbook_editor(conn, idea_id)


def _list_to_text(items):
    return "\n".join(items)


def _text_to_list(text):
    return [line.strip() for line in text.splitlines() if line.strip()]


def _render_playbook_editor(conn, idea_id):
    st.write("### Edit playbook")
    st.caption("Saving creates a new immutable version; prior versions stay above.")

    latest = idea_service.latest_playbook(conn, idea_id)
    template = st.selectbox(
        "Start from",
        ["(current version)"] + [s["name"] for s in SEED_PLAYBOOKS],
        key=f"template_{idea_id}",
    )
    if template == "(current version)":
        current = (
            PlaybookConfig.model_validate_json(latest["config"])
            if latest is not None
            else PlaybookConfig()
        )
    else:
        spec = next(s for s in SEED_PLAYBOOKS if s["name"] == template)
        current = PlaybookConfig(**playbook_fields(spec))

    with st.form(f"playbook_editor_{idea_id}"):
        problem_hypothesis = st.text_input(
            "Problem hypothesis", value=current.problem_hypothesis
        )
        target_industries = st.text_area(
            "Target industries (one per line)",
            value=_list_to_text(current.target_industries),
        )
        job_titles = st.text_area(
            "Job titles (one per line)", value=_list_to_text(current.job_titles)
        )
        company_size = st.text_input("Company size", value=current.company_size)
        geography = st.text_input("Geography", value=current.geography)
        qualification_criteria = st.text_area(
            "Qualification criteria (one per line)",
            value=_list_to_text(current.qualification_criteria),
        )
        discovery_questions = st.text_area(
            "Discovery questions (one per line)",
            value=_list_to_text(current.discovery_questions),
        )
        required_evidence = st.text_area(
            "Required evidence (one per line)",
            value=_list_to_text(current.required_evidence),
        )
        invitation_guidelines = st.text_input(
            "Invitation guidelines", value=current.invitation_guidelines
        )
        invitation_note_max_chars = st.number_input(
            "Invitation note max characters",
            min_value=1,
            max_value=200,
            value=current.invitation_note_max_chars,
        )
        language = st.selectbox(
            "Language", ["en", "tr"], index=0 if current.language == "en" else 1
        )
        tone = st.text_input("Tone", value=current.tone)
        disqualification_criteria = st.text_area(
            "Disqualification criteria (one per line)",
            value=_list_to_text(current.disqualification_criteria),
        )
        success_criteria = st.text_area(
            "Success criteria (one per line)",
            value=_list_to_text(current.success_criteria),
        )

        if st.form_submit_button("Save as new version"):
            config = {
                "problem_hypothesis": problem_hypothesis,
                "target_industries": _text_to_list(target_industries),
                "job_titles": _text_to_list(job_titles),
                "company_size": company_size,
                "geography": geography,
                "qualification_criteria": _text_to_list(qualification_criteria),
                "discovery_questions": _text_to_list(discovery_questions),
                "required_evidence": _text_to_list(required_evidence),
                "invitation_guidelines": invitation_guidelines,
                "invitation_note_max_chars": invitation_note_max_chars,
                "language": language,
                "tone": tone,
                "disqualification_criteria": _text_to_list(disqualification_criteria),
                "success_criteria": _text_to_list(success_criteria),
            }
            idea_service.create_playbook(conn, idea_id=idea_id, config=config)
            st.success("Playbook updated.")
            st.rerun()


def render():
    st.set_page_config(page_title="Ideas", page_icon="💡", layout="wide")
    st.title("💡 Ideas")
    st.caption("Idea workspaces and their versioned playbooks.")

    conn = connect()
    try:
        if st.button("Seed 7 default playbooks"):
            summary = idea_service.seed_ideas(conn)
            st.success(
                f"Created {summary['created']} of {summary['total']} seed ideas."
            )
            st.rerun()

        st.divider()
        _render_create_form(conn)

        st.divider()
        ideas = idea_service.list_ideas(conn, include_archived=True)
        if not ideas:
            st.info("No ideas yet. Create one or seed the defaults.")
            return

        labels = [f"{i['name']} ({i['status']})" for i in ideas]
        label_to_id = dict(zip(labels, [i["id"] for i in ideas]))
        label = st.selectbox("Select an idea", labels)
        idea = idea_service.get_idea(conn, label_to_id[label])
        _render_idea_details(conn, idea)
    finally:
        conn.close()
