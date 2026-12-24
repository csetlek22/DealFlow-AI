"""Audit-event repository (append-only; never updated or deleted)."""

import json

from storage.ids import new_ulid, now_iso


def write_audit(conn, *, entity_type, entity_id, action, actor, metadata=None, now=None):
    """Append an audit event and return its id."""
    audit_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO audit_events "
        "(id, entity_type, entity_id, action, actor, metadata, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (audit_id, entity_type, entity_id, action, actor,
         json.dumps(metadata or {}), ts),
    )
    return audit_id
