"""Regression tests for duplicate-company filtering against the local SQLite CRM.

These tests verify that ``orchestrator.get_existing_crm_companies`` reads from
SQLite (the system of record), fail-safe behavior when the CRM is unreachable,
and exclusion of companies already present in the CRM (including the final
post-qualification safety check).

They are hermetic: no network access and no Streamlit import. They exercise the
real ``orchestrator`` module with a temporary SQLite database and fake LLM/search
functions.
"""

import io
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

# orchestrator reads this at import time and raises if missing. Inject a
# hermetic dummy so the test runs without a real .env (the LLM is faked).
os.environ.setdefault("DEEPSEEK_API_KEY", "test-deepseek-key")

import orchestrator as o
from schemas import CompanyCandidate, CompanyCandidateList
from storage.repositories.organizations import upsert_organization


class FakeLLM:
    """Returns the discovery list on first invoke, qualification list second."""

    def __init__(self, discovery, qualification):
        self.discovery = discovery
        self.qualification = qualification
        self.invokes = 0

    def with_structured_output(self, schema):
        return self

    def invoke(self, prompt):
        self.invokes += 1
        return self.discovery if self.invokes == 1 else self.qualification


def test_get_existing_crm_companies_uses_sqlite(tmp_path):
    db = tmp_path / "crm.db"
    conn = o.connect(str(db))
    upsert_organization(conn, name="Acme Corp", domain="acme.com")
    upsert_organization(conn, name="Globex", domain="globex.com")
    upsert_organization(conn, name="Beta LLC")  # no domain
    conn.commit()
    conn.close()

    names, domains = o.get_existing_crm_companies(db_path=str(db))

    assert names == {"Acme Corp", "Globex", "Beta LLC"}, names
    assert domains == {"acme.com", "globex.com"}, domains


def test_generate_leads_fail_safe_on_crm_error():
    original = o.get_existing_crm_companies

    def boom(db_path=None):
        raise RuntimeError("sqlite3.OperationalError: no such table")

    o.get_existing_crm_companies = boom

    buf = io.StringIO()

    try:
        with redirect_stdout(buf):
            result = o.generate_leads("some profile")
    finally:
        o.get_existing_crm_companies = original

    assert result == [], result
    log = buf.getvalue()
    assert "CRM lookup failed" in log, log
    assert "RuntimeError" in log, log
    assert "sqlite3.OperationalError" in log, log


def test_generate_leads_excludes_existing_and_returns_new():
    original = (
        o.get_existing_crm_companies,
        o.search_target_companies,
        o.format_search_results,
        o.llm,
    )

    def fake_existing():
        return {"Acme Corp"}, {"globex.com"}

    def fake_search(profile, max_results_per_query):
        return [{"url": "https://example.com/1"}]

    def fake_format(results, max_chars):
        return "search context"

    discovery = CompanyCandidateList(
        candidates=[
            CompanyCandidate(company_name="Acme Corp"),
            CompanyCandidate(company_name="Globex Co", website="https://globex.com"),
            CompanyCandidate(company_name="Brand New Co"),
        ]
    )

    # The qualification step returns Acme Corp again, so the final safety
    # check must still drop it.
    qualification = CompanyCandidateList(
        candidates=[
            CompanyCandidate(company_name="Acme Corp"),
            CompanyCandidate(company_name="Brand New Co"),
        ]
    )

    o.get_existing_crm_companies = fake_existing
    o.search_target_companies = fake_search
    o.format_search_results = fake_format
    o.llm = FakeLLM(discovery, qualification)

    try:
        result = o.generate_leads("some profile")
    finally:
        (
            o.get_existing_crm_companies,
            o.search_target_companies,
            o.format_search_results,
            o.llm,
        ) = original

    assert result == ["Brand New Co"], result


def test_unrelated_companies_are_not_matched():
    names = {"Motion"}
    domains = set()
    candidate = lambda name: CompanyCandidate(company_name=name)

    kept, excluded = o._filter_existing(
        [candidate("Motion Industries"), candidate("Motion 2"), candidate("Motion")],
        names,
        domains,
    )

    assert [c.company_name for c in kept] == ["Motion Industries", "Motion 2"]
    assert excluded == ["Motion"]


if __name__ == "__main__":
    import pytest

    pytest.main([__file__, "-v"])
