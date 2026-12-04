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
            "SELECT status, phase, read_count, write_count FROM daily_runs"
        ).fetchall()
    finally:
        conn.close()
    assert len(runs) == 1
    assert runs[0]["status"] == "completed"
    # The fake's default seed has conversations, but an empty database has no
    # matching prospects: nothing is written, everything read is counted.
    assert runs[0]["read_count"] > 0
    assert runs[0]["write_count"] == 0
