"""Streamlit UI smoke test for the Daily Run page (T19, issue #19).

The page is a thin shell: one trigger button that runs the Daily Run against
the in-process fake client, plus run history (status, phase, reason, counts).
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

TRIGGER_LABEL = "Start Daily Run"


def _run_page(db_path, monkeypatch, *, click=False):
    import storage.db as db_module

    import ui.daily_run as page

    monkeypatch.setattr(page, "connect", lambda: db_module.connect(db_path))

    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(SRC / "pages" / "7_Daily_Run.py"))
    at.run()
    if click:
        [b for b in at.button if b.label == TRIGGER_LABEL][0].click().run()
    return at


def test_daily_run_page_renders_trigger_and_history(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    import storage.db as db_module

    db_module.connect(db_path).close()

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    assert any(b.label == TRIGGER_LABEL for b in at.button)
    assert any("Run history" in h.value for h in at.subheader)
    assert not at.dataframe  # empty history before the first run


def test_daily_run_page_trigger_records_a_run(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    import storage.db as db_module

    db_module.connect(db_path).close()

    at = _run_page(db_path, monkeypatch, click=True)

    assert not at.exception

    conn = db_module.connect(db_path)
    try:
        runs = conn.execute(
            "SELECT status, phase, read_count, write_count, unmatched_count "
            "FROM daily_runs"
        ).fetchall()
    finally:
        conn.close()
    assert len(runs) == 1
    assert runs[0]["status"] == "completed"
    # The fake's default seed has conversations, but an empty database has no
    # matching prospects: nothing is written, everything read is counted.
    assert runs[0]["read_count"] > 0
    assert runs[0]["write_count"] == 0
    # US14: both default conversations are unmatched here, and the run's
    # details say so instead of hiding the skip.
    assert runs[0]["unmatched_count"] == 2
    table = at.dataframe[0].value
    rendered = table.to_string() if hasattr(table, "to_string") else str(table)
    assert "Unmatched" in rendered


# --- AC (T22): uncertain sends appear on the Daily Run page ---


def _make_uncertain_draft(db_path):
    """Build the minimum durable state: run + idea + prospect + uncertain draft."""
    import sys
    from pathlib import Path

    SRC = Path(__file__).resolve().parent.parent / "src"
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))
    from services import idea_service, identity_service
    from storage.db import connect
    from storage.repositories import daily_runs as daily_runs_repo
    from storage.repositories import reply_drafts as drafts_repo

    conn = connect(db_path)
    try:
        run = daily_runs_repo.create(conn, phase="send")
        idea_id = idea_service.create_idea(conn, name="Website Refresh", hypothesis="k")
        org = identity_service.add_organization(
            conn, name="Acme", domain="acme.example"
        )
        person_id, _ = identity_service.add_person(
            conn,
            name="Jane Doe",
            organization_id=org.id,
            linkedin_url="https://www.linkedin.com/in/jane-doe",
        )
        prospect = identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_id,
            organization_id=org.id,
            person_id=person_id,
            state="INVITE_READY",
        )
        drafts_repo.insert_draft(
            conn,
            run_id=run["id"],
            idea_id=idea_id,
            prospect_id=prospect["id"],
            content="How many quotes a week?",
            draft_version=1,
            status="uncertain",
        )
        conn.commit()
    finally:
        conn.close()


def test_daily_run_page_lists_uncertain_sends(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    import storage.db as db_module

    db_module.connect(db_path).close()
    _make_uncertain_draft(db_path)

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    assert any("Uncertain sends" in h.value for h in at.subheader)
    # The operator sees the full context of what needs a human decision.
    assert at.dataframe
    table = at.dataframe[0].value
    rendered = table.to_string() if hasattr(table, "to_string") else str(table)
    assert "Jane Doe" in rendered
    assert "How many quotes a week?" in rendered


def test_daily_run_page_renders_empty_uncertain_section(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    import storage.db as db_module

    db_module.connect(db_path).close()

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    assert any("Uncertain sends" in h.value for h in at.subheader)
