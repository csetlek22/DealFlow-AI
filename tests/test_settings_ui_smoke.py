"""Streamlit UI smoke test for the Settings page (T8).

Runs the real page via ``AppTest`` against a temporary SQLite database. The page
opens its connection through ``ui.settings``, so that module attribute is
monkeypatched to point at the temp DB. Asserts the page renders the import,
export, and deletion sections and surfaces the "static snapshot, not a live
sync" privacy caveat for LinkedIn imports.
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))


def _seed_idea(db_path):
    import storage.db as db_module
    from services import idea_service

    conn = db_module.connect(db_path)
    try:
        idea_service.create_idea(conn, name="RFQ Copilot")
    finally:
        conn.close()


def _run_page(db_path, monkeypatch):
    import storage.db as db_module

    import ui.settings as page

    monkeypatch.setattr(page, "connect", lambda: db_module.connect(db_path))

    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(SRC / "pages" / "6_Settings.py"))
    at.run(timeout=30)
    return at


def test_settings_page_empty_db_renders(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    assert any("Settings" in t.value for t in at.title)
    captions = " ".join(c.value for c in at.caption).lower()
    assert "static snapshot" in captions
    assert "not a live sync" in captions
    markdown = " ".join(m.value for m in at.markdown)
    assert "Import" in markdown
    assert "Export" in markdown
    assert "Delete" in markdown


def test_settings_page_lists_ideas_for_import_target(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    _seed_idea(db_path)

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    options = [
        option
        for box in at.selectbox
        for option in (box.options or [])
    ]
    assert any("RFQ Copilot" in option for option in options)
