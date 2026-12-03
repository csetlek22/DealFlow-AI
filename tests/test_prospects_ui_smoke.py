"""Streamlit UI smoke tests for the dedup review queue (T2 finding).

Runs the real Prospects page via ``AppTest`` against a temporary SQLite
database whose ``ui.prospects.connect`` is monkeypatched. Covers rendering the
resolution controls for a pending review and resolving one as ``distinct``.
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

SAME_LABEL = "Same company (merge)"
DISTINCT_LABEL = "Different companies (keep separate)"


def _seed_review(db_path):
    import storage.db as db_module

    from services import identity_service

    conn = db_module.connect(db_path)
    try:
        identity_service.add_organization(conn, name="Acme Inc", domain="acme.com")
        # A same-name org without a domain is ambiguous and queues for review.
        identity_service.add_organization(conn, name="Acme Inc")
    finally:
        conn.close()


def _run_page(db_path, monkeypatch):
    import storage.db as db_module

    import ui.prospects as page

    monkeypatch.setattr(page, "connect", lambda: db_module.connect(db_path))

    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(SRC / "pages" / "2_Prospects.py"))
    at.run()
    return at


def test_prospects_page_renders_review_resolution_controls(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dealflow.db")
    _seed_review(db_path)

    at = _run_page(db_path, monkeypatch)

    assert not at.exception
    radios = [r for r in at.radio if r.label == "Resolution"]
    assert len(radios) == 1
    assert list(radios[0].options) == [SAME_LABEL, DISTINCT_LABEL]
    assert any(b.label == "Resolve review" for b in at.button)


def test_prospects_page_resolves_review_as_distinct(tmp_path, monkeypatch):
    import storage.db as db_module

    db_path = str(tmp_path / "dealflow.db")
    _seed_review(db_path)

    at = _run_page(db_path, monkeypatch)
    at.radio[0].set_value(DISTINCT_LABEL)
    next(b for b in at.button if b.label == "Resolve review").click()
    at.run()

    assert not at.exception
    conn = db_module.connect(db_path)
    try:
        pending = conn.execute(
            "SELECT COUNT(*) FROM dedup_reviews WHERE status = 'pending'"
        ).fetchone()[0]
        resolved = conn.execute(
            "SELECT COUNT(*) FROM dedup_reviews WHERE status = 'resolved_distinct'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert pending == 0
    assert resolved == 1
