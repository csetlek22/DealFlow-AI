"""Read-only Notion CRM reader (ADR-001 / ADR-002).

The Notion database is read via the notion-client v3 ``data_sources`` API and
never modified. This module is used only by the one-time import service; the
application's runtime system of record is SQLite.
"""

from domain.dedup import email_domain, extract_domain


def _name_domain_hint(name):
    """Return a domain when a company name is itself a URL/domain, else ''."""
    domain = extract_domain(name)
    if domain and "." in domain and " " not in domain:
        return domain
    return ""


def read_crm_pages(client, database_id):
    """Read CRM pages from a Notion database's linked data source.

    Returns a list of ``{"id", "name", "email", "domain"}`` dicts, where ``id``
    is the Notion page id (used as a stable import source key). Read-only: the
    Notion database is queried, never created, updated, or deleted.
    """
    database = client.databases.retrieve(database_id=database_id)
    data_sources = database.get("data_sources") or []
    if not data_sources:
        raise ValueError("Notion database has no linked data source.")

    pages = []
    cursor = None
    while True:
        params = {"data_source_id": data_sources[0]["id"], "page_size": 100}
        if cursor:
            params["start_cursor"] = cursor

        response = client.data_sources.query(**params)

        for page in response.get("results", []):
            properties = page.get("properties") or {}
            title_blocks = (properties.get("Company") or {}).get("title") or []
            name = "".join(
                block.get("plain_text", "") for block in title_blocks
            ).strip()
            if not name:
                continue

            email = (properties.get("Contact Email") or {}).get("email") or ""
            domain = email_domain(email) if email else ""
            if not domain:
                domain = _name_domain_hint(name)

            pages.append(
                {"id": page.get("id", ""), "name": name, "email": email, "domain": domain}
            )

        if not response.get("has_more"):
            break

        cursor = response.get("next_cursor")
        if not cursor:
            break

    return pages
