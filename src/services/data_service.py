"""User-initiated data export and deletion (T8).

Exports are a one-time snapshot of the local SQLite store, never a live sync.
Both export and deletion are user-initiated and auditable (D5): each writes an
``audit_events`` row in the same transaction as the operation.

Deletion deliberately relies on the schema's foreign-key rules instead of
reimplementing them:

* ``prospects.organization_id`` -> ``ON DELETE RESTRICT``
* ``prospects.person_id``       -> ``ON DELETE SET NULL``
* prospect children (outreach, conversation_events, message_drafts, evidence,
  tasks) -> ``ON DELETE CASCADE``

A RESTRICT violation is reported as ``deleted: False`` with a human-readable
``blocked_reason`` — never surfaced as a raw SQLite error and never partially
applied.

Query logic lives here, not in ``ui/``. Unlike the domain repositories, which
hand-write SQL per entity, these operations are inherently schema-wide: they
enumerate a fixed table list (``EXPORT_TABLES``) and map a small set of entity
types (``_ENTITY_TABLES``) to their tables. The table names therefore have to be
interpolated into the statements. They come only from those code constants —
never from user input — so this is safe; everything variable (ids) is bound as
a parameter.
"""

import csv
import io
import json
import sqlite3

from storage.ids import now_iso
from storage.repositories import audit as audit_repo

# Stable, user-meaningful order. ``schema_migrations`` is internal bookkeeping
# and is intentionally excluded from exports.
EXPORT_TABLES = (
    "ideas",
    "playbooks",
    "organizations",
    "people",
    "prospects",
    "outreach",
    "conversation_events",
    "message_drafts",
    "reply_drafts",
    "evidence",
    "tasks",
    "dedup_reviews",
    "audit_events",
)

_ENTITY_TABLES = {
    "prospect": "prospects",
    "person": "people",
    "organization": "organizations",
    "idea": "ideas",
}


def _rows_as_dicts(conn, table):
    rows = conn.execute(f"SELECT * FROM {table}").fetchall()
    return [dict(row) for row in rows]


def export_data(conn, fmt="json", *, actor="user"):
    """Return a user-initiated export of every user-owned table.

    ``fmt='json'`` returns a JSON string ``{"exported_at", "tables"}``.
    ``fmt='csv'`` returns a mapping of table name -> CSV text (one header row).

    The export is read-only and records a transactional ``data_exported``
    audit event so an export can be traced without altering source data.
    """
    fmt = (fmt or "json").strip().lower()
    if fmt not in ("json", "csv"):
        raise ValueError(f"Unsupported export format: {fmt}")

    exported_at = now_iso()
    tables = {name: _rows_as_dicts(conn, name) for name in EXPORT_TABLES}

    try:
        audit_repo.write_audit(
            conn,
            entity_type="export",
            entity_id=exported_at,
            action="data_exported",
            actor=actor,
            metadata={"format": fmt, "tables": list(tables)},
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    if fmt == "json":
        return json.dumps(
            {"exported_at": exported_at, "tables": tables},
            default=str,
            ensure_ascii=False,
        )

    rendered = {}
    for name, rows in tables.items():
        buffer = io.StringIO()
        if rows:
            writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        else:
            # Preserve the table in the export even when it is empty.
            columns = [
                column["name"]
                for column in conn.execute(f"PRAGMA table_info({name})").fetchall()
            ]
            writer = csv.DictWriter(buffer, fieldnames=columns)
            writer.writeheader()
        rendered[name] = buffer.getvalue()
    return rendered


def _entity_exists(conn, table, entity_id):
    row = conn.execute(
        f"SELECT 1 FROM {table} WHERE id = ?", (entity_id,)
    ).fetchone()
    return row is not None


def _blocked(entity_type, entity_id, reason):
    return {
        "deleted": False,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "blocked_reason": reason,
    }


def delete_entity(conn, entity_type, entity_id, *, actor="user"):
    """Delete a user-selected entity, honoring the schema's FK rules.

    Returns ``{"deleted", "entity_type", "entity_id", "blocked_reason"}``.
    Unknown entities report ``blocked_reason == "not_found"``; an entity still
    referenced by a restricted child reports a reason containing
    ``"referenced"`` and leaves the database untouched.
    """
    table = _ENTITY_TABLES.get((entity_type or "").strip().lower())
    if table is None:
        raise ValueError(f"Unsupported entity type: {entity_type}")

    try:
        if not _entity_exists(conn, table, entity_id):
            return _blocked(entity_type, entity_id, "not_found")

        # Pre-check the one RESTRICT relationship so we can explain the block
        # rather than surfacing a bare FK error.
        if table == "organizations":
            count = conn.execute(
                "SELECT COUNT(*) FROM prospects WHERE organization_id = ?",
                (entity_id,),
            ).fetchone()[0]
            if count:
                return _blocked(
                    entity_type,
                    entity_id,
                    f"referenced by {count} prospect(s)",
                )

        conn.execute(f"DELETE FROM {table} WHERE id = ?", (entity_id,))
        audit_repo.write_audit(
            conn,
            entity_type=entity_type,
            entity_id=entity_id,
            action=f"{entity_type}_deleted",
            actor=actor,
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        return _blocked(
            entity_type,
            entity_id,
            f"referenced by other records: {exc}",
        )
    except Exception:
        conn.rollback()
        raise

    return {
        "deleted": True,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "blocked_reason": None,
    }
