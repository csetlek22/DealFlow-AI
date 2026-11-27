"""One-time, read-only Notion → SQLite import (idempotent)."""

from integrations.notion import read_crm_pages
from storage.repositories.organizations import upsert_organization


def import_notion_crm(conn, notion_client, database_id):
    """Import Notion CRM pages into ``organizations``. Idempotent and read-only.

    Existing rows are matched by domain (or exact normalized name when no domain),
    so re-running the import creates no duplicates. The Notion database is never
    written to.
    """
    pages = read_crm_pages(notion_client, database_id)
    imported = 0
    for page in pages:
        _, created = upsert_organization(
            conn,
            name=page["name"],
            domain=page["domain"] or None,
        )
        if created:
            imported += 1
    conn.commit()
    return {"imported": imported, "seen": len(pages)}
