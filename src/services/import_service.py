"""One-time, read-only Notion → SQLite import (idempotent)."""

from integrations.notion import read_crm_pages
from storage.repositories import audit as audit_repo
from storage.repositories.organizations import upsert_organization


def import_notion_crm(conn, notion_client, database_id):
    """Import Notion CRM pages into ``organizations``. Idempotent and read-only.

    Each page's Notion id is used as a stable ``source_key``, so re-running the
    import (or re-importing the same page) creates no duplicates even when a page
    has no domain. Pages without a stable id fall back to domain-first dedup, and
    a domain-less name match routes to the review queue rather than merging. The
    Notion database is never written to. Each import writes an audit event in the
    same transaction as the organization mutation (D5).
    """
    pages = read_crm_pages(notion_client, database_id)
    imported = 0
    for page in pages:
        source_key = f"notion:{page['id']}" if page.get("id") else None
        org_id, created = upsert_organization(
            conn,
            name=page["name"],
            domain=page["domain"] or None,
            source_key=source_key,
        )
        audit_repo.write_audit(
            conn,
            entity_type="organization",
            entity_id=org_id,
            action="organization_created" if created else "organization_matched",
            actor="import",
            metadata={"source_key": source_key} if source_key else None,
        )
        if created:
            imported += 1
    conn.commit()
    return {"imported": imported, "seen": len(pages)}
