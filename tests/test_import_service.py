"""Tests for the optional, read-only Notion → SQLite import tooling.

Covers:
- ``read_crm_pages`` reads via the notion-client v3 ``data_sources.query`` path
  and paginates correctly.
- ``import_notion_crm`` upserts organizations idempotently (re-running creates no
  duplicates) and never writes back to Notion.
- Domain-first dedup: a page whose domain already exists is not re-imported even
  when its display name differs.
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from integrations.notion import read_crm_pages
from services.import_service import import_notion_crm
from storage.db import connect
from storage.repositories.organizations import list_names_and_domains


def _page(company, email=None):
    properties = {
        "Company": {
            "type": "title",
            "title": [{"type": "text", "plain_text": company}],
        },
    }
    if email:
        properties["Contact Email"] = {"type": "email", "email": email}
    return {"object": "page", "properties": properties}


class FakeDataSources:
    def __init__(self, batches):
        self.batches = batches
        self.cursors = []
        self.call = 0

    def query(self, **kwargs):
        self.cursors.append(kwargs.get("start_cursor"))
        results, has_more, next_cursor = self.batches[self.call]
        self.call += 1
        return {"results": results, "has_more": has_more, "next_cursor": next_cursor}


class FakeDatabases:
    def __init__(self, data_source_id):
        self.data_source_id = data_source_id

    def retrieve(self, **kwargs):
        return {"data_sources": [{"id": self.data_source_id}]}


class FakeNotion:
    def __init__(self, data_source_id, batches):
        self.databases = FakeDatabases(data_source_id)
        self.data_sources = FakeDataSources(batches)


def test_read_crm_pages_uses_v3_data_sources_and_paginates():
    batches = [
        ([_page("Acme Corp"), _page("Globex", email="jane@globex.com")], True, "c2"),
        ([_page("Beta LLC", email="ops@beta.io")], False, None),
    ]
    fake = FakeNotion("ds-123", batches)

    pages = read_crm_pages(fake, "db-123")

    assert [p["name"] for p in pages] == ["Acme Corp", "Globex", "Beta LLC"]
    assert {p["domain"] for p in pages if p["domain"]} == {"globex.com", "beta.io"}
    assert fake.data_sources.cursors == [None, "c2"]


def test_read_crm_pages_derives_domain_from_name_hint():
    fake = FakeNotion("ds-1", [([_page("acme.com")], False, None)])
    pages = read_crm_pages(fake, "db-1")
    assert pages == [{"id": "", "name": "acme.com", "email": "", "domain": "acme.com"}]


def test_import_notion_crm_is_idempotent(tmp_path, monkeypatch):
    pages = [
        {"id": "p-acme", "name": "Acme Corp", "email": "jane@acme.com", "domain": "acme.com"},
        {"id": "p-globex", "name": "Globex", "email": "", "domain": "globex.com"},
        {"id": "p-nodomain", "name": "No Domain Co", "email": "", "domain": ""},
    ]
    monkeypatch.setattr(
        "services.import_service.read_crm_pages",
        lambda client, database_id: pages,
    )

    conn = connect(str(tmp_path / "dealflow.db"))
    try:
        first = import_notion_crm(conn, object(), "db-123")
        second = import_notion_crm(conn, object(), "db-123")

        assert first == {"imported": 3, "seen": 3}, first
        assert second == {"imported": 0, "seen": 3}, second

        names, domains = list_names_and_domains(conn)
        assert names == {"Acme Corp", "Globex", "No Domain Co"}, names
        assert domains == {"acme.com", "globex.com"}, domains
    finally:
        conn.close()


def test_import_dedups_by_domain_even_when_name_differs(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "services.import_service.read_crm_pages",
        lambda client, database_id: [
            {"id": "p-acme", "name": "Acme Corp", "email": "jane@acme.com", "domain": "acme.com"},
        ],
    )
    conn = connect(str(tmp_path / "dealflow.db"))
    try:
        import_notion_crm(conn, object(), "db-123")

        monkeypatch.setattr(
            "services.import_service.read_crm_pages",
            lambda client, database_id: [
                {"id": "p-acme", "name": "Acme (renamed)", "email": "", "domain": "acme.com"},
            ],
        )
        result = import_notion_crm(conn, object(), "db-123")

        assert result == {"imported": 0, "seen": 1}, result
        names, _ = list_names_and_domains(conn)
        assert names == {"Acme Corp"}, names
    finally:
        conn.close()


def test_import_domainless_page_without_id_routes_to_review(tmp_path, monkeypatch):
    # A page with no stable id and no domain cannot be idempotently matched by
    # source identity, so a re-import creates a second, review-flagged org.
    monkeypatch.setattr(
        "services.import_service.read_crm_pages",
        lambda client, database_id: [
            {"id": "", "name": "No Domain Co", "email": "", "domain": ""},
        ],
    )
    conn = connect(str(tmp_path / "dealflow.db"))
    try:
        import_notion_crm(conn, object(), "db-123")
        result = import_notion_crm(conn, object(), "db-123")

        assert result == {"imported": 1, "seen": 1}, result
        reviews = conn.execute(
            "SELECT reason, status FROM dedup_reviews"
        ).fetchall()
        assert [(r["reason"], r["status"]) for r in reviews] == [
            ("name_without_domain", "pending")
        ]
    finally:
        conn.close()
