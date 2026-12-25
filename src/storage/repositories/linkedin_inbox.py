"""Local LinkedIn thread history, independent of CRM classification and drafts."""
import hashlib
import json

from domain.inbox_review import display_messages, suggest
from storage.ids import now_iso


def record_import(conn, import_id, thread_id, message_ids):
    conn.executemany(
        "INSERT OR IGNORE INTO linkedin_import_messages (import_id,thread_id,message_id) VALUES (?,?,?)",
        [(import_id, thread_id, mid) for mid in message_ids],
    )


def store(conn, req, recent=None):
    url = req.conversation_url.rstrip("/")
    key = "inbox-" + hashlib.sha256(url.encode()).hexdigest()
    with conn:
        old = conn.execute("SELECT messages_json, suggested_id FROM linkedin_inbox WHERE id=?", (key,)).fetchone()
        previous = json.loads(old[0]) if old else []
        by_id = {m["id"]: m for m in previous}
        before = len(by_id)
        incoming = {}
        for msg in req.messages:
            if not msg.message_id or not msg.text.strip():
                continue
            incoming[msg.message_id] = {
                "id": msg.message_id, "content": msg.text, "sender": msg.sender,
                "direction": "outbound" if msg.is_outgoing else "inbound",
                "authored_by": "user", "source": "linkedin-export", "created_at": msg.timestamp,
            }
        # Preserve older pages when LinkedIn only renders the end of the thread.
        # A larger rescan can also prepend previously missing history.
        overlap = next((mid for mid in incoming if mid in by_id), None)
        if overlap:
            position = list(by_id).index(overlap)
            prior = list(by_id.items())
            by_id = dict(prior[:position] + list(incoming.items()) + prior[position:])
        by_id.update(incoming)
        messages = list(by_id.values())
        preview = messages[-1]["content"][:120] if messages else req.preview
        conn.execute("""
            INSERT INTO linkedin_inbox
                (id,conversation_url,participant_name,is_group,messages_json,preview,updated_at)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                participant_name=excluded.participant_name,is_group=excluded.is_group,
                suggested_id=?, classified_key=CASE WHEN ? THEN classified_key END,
                messages_json=excluded.messages_json,preview=excluded.preview,updated_at=excluded.updated_at
        """, (key, url, req.participant_name, req.is_group, json.dumps(messages, ensure_ascii=False),
              preview, now_iso(), old[1] if old and previous[:5] == messages[:5] else None,
              previous[:5] == messages[:5]))
        new_ids = incoming.keys() - {m["id"] for m in previous}
        if new_ids and getattr(req, "import_id", None):
            record_import(conn, req.import_id, key, new_ids)
    saved = len(messages) - before
    if recent is not None and saved:
        recent.setdefault(key, set()).update(new_ids)
    return {"saved": saved, "duplicates": len(incoming) - saved, "count": len(messages)}


def _visible(row, recent):
    messages = display_messages(json.loads(row["messages_json"]))
    if recent is None:
        return messages
    ids = recent.get(row["id"], ())
    return [m for m in messages if m["id"] in ids]


def list_threads(conn, recent=None):
    active = {r[0] for r in conn.execute("SELECT name FROM ideas WHERE status='active'")}
    rows = conn.execute("""
        SELECT b.id, participant_name, is_group, preview, messages_json, i.name AS idea_name, model.name AS model_name
        FROM linkedin_inbox b LEFT JOIN ideas i ON i.id=b.idea_id
        LEFT JOIN ideas model ON model.id=b.suggested_id AND model.status='active'
        WHERE (? IS NULL OR b.id IN (SELECT value FROM json_each(?))) AND NOT EXISTS (
            SELECT 1 FROM conversation_sync_state s WHERE s.prospect_id IS NOT NULL
            AND rtrim(s.conversation_url,'/')=b.conversation_url
        ) ORDER BY b.rowid ASC
    """, (None if recent is None else 1, json.dumps(list(recent or {}))))
    return [{
        "prospect_id": row["id"], "person_name": row["participant_name"], "person_title": None,
        "state": "INBOX", "is_group": bool(row["is_group"]), "last_message_preview": messages[-1]["content"][:120] if messages else row["preview"],
        "message_count": len(messages), "idea_name": row["idea_name"] or "",
        "suggested_idea": None if row["idea_name"] else row["model_name"] or suggest(messages, active),
        "last_direction": messages[-1]["direction"] if messages else "unknown",
        "last_inferred": bool(messages and messages[-1].get("inferred")),
        "organization_name": "", "do_not_contact": False,
    } for row in rows for messages in [_visible(row, recent)]]


def detail(conn, key, recent=None):
    row = conn.execute(
        "SELECT b.*, i.name AS idea_name FROM linkedin_inbox b "
        "LEFT JOIN ideas i ON i.id=b.idea_id WHERE b.id=?", (key,),
    ).fetchone()
    if not row:
        return None
    messages = _visible(row, recent)
    return {
        "prospect_id": key, "person_name": row["participant_name"], "person_title": None,
        "person_linkedin_url": None, "conversation_url": row["conversation_url"],
        "state": "INBOX", "is_group": bool(row["is_group"]), "messages": messages,
        "preview": row["preview"] if recent is None else (messages[-1]["content"][:120] if messages else None), "idea_id": row["idea_id"] or "", "idea_name": row["idea_name"] or "", "organization_name": "",
        "do_not_contact": False,
    }
