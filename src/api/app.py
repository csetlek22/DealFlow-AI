"""FastAPI backend for Chrome extension LinkedIn sync (T1 / spec #26).

The extension POSTs structured conversation data to ``/api/sync``. The endpoint
generates a ``source_event_key`` per message (hash of conversation_url +
timestamp + sender) for idempotency, resolves the prospect by LinkedIn URL,
and delegates to ``conversation_service.record_message()``. Sync state and
errors are tracked in ``conversation_sync_state`` and ``failed_syncs``.
"""

import hashlib
import json
import os
import sqlite3
from typing import Optional

from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from config import ConfigError
from domain.inbox_review import normalize as normalize_search
from domain.dedup import normalize_linkedin_url, person_dedup_key
from storage.repositories import audit as audit_repo
from storage.repositories import ideas as ideas_repo
from storage.repositories import reply_drafts as replies_repo
from domain.connection_state import (
    ACCEPTANCE_METHODS,
    GateViolation,
    InvalidTransition,
)
from services import (
    approval_service,
    classification_service,
    connection_service,
    conversation_service,
    daily_run_service,
    review_run,
    evidence_service,
    idea_service,
    identity_service,
    matching_service,
    metrics_service,
    outreach_service,
)
from storage.ids import new_ulid, now_iso
from storage.repositories import conversation_events as events_repo
from storage.repositories import linkedin_inbox
from storage.repositories import people as people_repo
from storage.repositories import prospects as prospects_repo


# -- request/response models --


class SyncMessage(BaseModel):
    message_id: Optional[str] = None
    sender: str
    text: str
    timestamp: str
    is_outgoing: bool


class SyncRequest(BaseModel):
    conversation_url: str
    participant_name: str
    participant_linkedin_url: Optional[str] = None
    messages: list[SyncMessage]


class InboxRequest(SyncRequest):
    import_id: Optional[str] = None
    is_group: bool = False
    preview: Optional[str] = None


class SyncResponse(BaseModel):
    saved: int
    duplicates: int
    conversation_url: str


# -- ideas request/response models --


class CreateIdeaRequest(BaseModel):
    name: str
    hypothesis: str = ""


class UpdateIdeaRequest(BaseModel):
    name: Optional[str] = None
    hypothesis: Optional[str] = None


# -- outreach queue request/response models (T10 / spec #26) --


class SaveNoteRequest(BaseModel):
    note: str
    language: str = "en"


class AcceptRequest(BaseModel):
    acceptance_method: str = "manual"


# -- settings request/response models (T12 / spec #26) --


class ModelProviderConfig(BaseModel):
    provider: str = "deepseek"
    api_key: str = ""
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"


class UpdateSettingsRequest(BaseModel):
    model_provider: Optional[ModelProviderConfig] = None


class ExtensionConfigResponse(BaseModel):
    selectors: dict = {}
    version: int = 1


class UpdateExtensionConfigRequest(BaseModel):
    selectors: dict


# -- helpers --


def _make_source_event_key(conversation_url: str, sender: str, timestamp: str) -> str:
    """Generate a deterministic idempotency key for a message."""
    raw = f"{conversation_url}|{timestamp}|{sender}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _find_prospect_by_linkedin(conn, linkedin_url: str) -> Optional[dict]:
    """Look up a prospect by the participant's LinkedIn URL."""
    person = people_repo.find_by_linkedin_url(conn, linkedin_url)
    return prospects_repo.find_by_person(conn, person["id"]) if person else None


def _upsert_sync_state(
    conn,
    *,
    conversation_url: str,
    status: str,
    idea_id: Optional[str] = None,
    last_synced_message_id: Optional[str] = None,
    prospect_id: Optional[str] = None,
):
    """Create or update the sync state for a conversation."""
    ts = now_iso()
    existing = conn.execute(
        "SELECT id FROM conversation_sync_state WHERE conversation_url = ?",
        (conversation_url,),
    ).fetchone()

    if existing is None:
        conn.execute(
            "INSERT INTO conversation_sync_state "
            "(id, conversation_url, last_synced_message_id, last_synced_at, "
            " idea_id, status, prospect_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                new_ulid(),
                conversation_url,
                last_synced_message_id,
                ts,
                idea_id,
                status,
                prospect_id,
                ts,
                ts,
            ),
        )
    else:
        conn.execute(
            "UPDATE conversation_sync_state SET "
            "last_synced_message_id = COALESCE(?, last_synced_message_id), "
            "last_synced_at = ?, idea_id = COALESCE(?, idea_id), "
            "prospect_id = COALESCE(?, prospect_id), "
            "status = ?, updated_at = ? "
            "WHERE id = ?",
            (
                last_synced_message_id,
                ts,
                idea_id,
                prospect_id,
                status,
                ts,
                existing["id"],
            ),
        )


def _record_failed_sync(conn, conversation_url: str, error_reason: str):
    """Insert or increment a failed_syncs row."""
    ts = now_iso()
    existing = conn.execute(
        "SELECT id, retry_count FROM failed_syncs WHERE conversation_url = ?",
        (conversation_url,),
    ).fetchone()

    if existing is None:
        conn.execute(
            "INSERT INTO failed_syncs "
            "(id, conversation_url, error_reason, retry_count, last_attempted_at, created_at) "
            "VALUES (?, ?, ?, 0, ?, ?)",
            (new_ulid(), conversation_url, error_reason, ts, ts),
        )
    else:
        conn.execute(
            "UPDATE failed_syncs SET "
            "error_reason = ?, retry_count = retry_count + 1, last_attempted_at = ? "
            "WHERE id = ?",
            (error_reason, ts, existing["id"]),
        )


# -- endpoint handler --


def _thread_url(conn, prospect_id):
    row = conn.execute(
        "SELECT conversation_url FROM conversation_sync_state WHERE prospect_id=? "
        "ORDER BY last_synced_at DESC LIMIT 1", (prospect_id,),
    ).fetchone()
    return row[0] if row else None


def _resolve_import(conn, req):
    url = req.participant_linkedin_url
    normalized = normalize_linkedin_url(url)
    if not normalized or normalized.startswith("linkedin.com/in/acoaa"):
        url = None
    linked = _find_prospect_by_linkedin(conn, url) if url else None
    previous = conn.execute(
        "SELECT prospect_id FROM conversation_sync_state WHERE conversation_url=?",
        (req.conversation_url,),
    ).fetchone()
    if previous and previous[0]:
        prospect = prospects_repo.get_prospect(conn, previous[0])
        person = people_repo.get_person(conn, prospect["person_id"])
        old = person["linkedin_url_normalized"] or ""
        if url and old != normalized:
            if (old and not old.startswith("linkedin.com/in/acoaa")) or linked:
                raise ValueError("Thread and profile identify different people")
            key = person_dedup_key(person["name"], person["organization_id"], url)
            conn.execute(
                "UPDATE people SET linkedin_url=?, linkedin_url_normalized=?, dedup_key=?, updated_at=? WHERE id=?",
                (url, normalized, key, now_iso(), person["id"]),
            )
        return prospect
    if linked:
        return linked

    active = {idea["id"] for idea in ideas_repo.list_ideas(conn)}
    if not active:
        return None
    idea_id = matching_service.get_default_idea(conn)
    if idea_id not in active:
        try:
            idea_id = classification_service.classify_conversation(
                conn=conn, messages=[m.model_dump() for m in req.messages[:5]]
            )
        except (classification_service.ClassificationError, ConfigError):
            idea_id = None
        if idea_id not in active:
            # Never silently attach an unrelated contact to the first of many ideas.
            if len(active) != 1:
                return None
            idea_id = next(iter(active))
    if url:
        match = matching_service.match_or_create_prospect(
            conn, linkedin_url=url, name=req.participant_name, idea_id=idea_id
        )
        return prospects_repo.get_prospect(conn, match["prospect_id"])

    # Separate thread identities even when two contacts have identical names.
    thread_key = hashlib.sha256(req.conversation_url.encode()).hexdigest()
    org = identity_service.add_organization(
        conn, name="Unknown", source_key="linkedin-thread:" + thread_key, actor="extension"
    )
    person_id, _ = people_repo.upsert_person(
        conn, name=req.participant_name, organization_id=org.id
    )
    pid = prospects_repo.insert_prospect(
        conn, person_id=person_id, idea_id=idea_id, organization_id=org.id, state="DISCOVERED"
    )
    return prospects_repo.get_prospect(conn, pid)


def _import_key(req, msg):
    if msg.message_id:
        return _make_source_event_key(req.conversation_url, msg.message_id, "event-id")
    return _make_source_event_key(req.conversation_url, msg.sender, msg.timestamp)


def _reconcile_import(conn, prospect, req):
    # Re-key only exact, unambiguous prior imports when the extension first
    # supplies event IDs. Rows marked repair: have an unverified direction.
    for msg in req.messages:
        if not msg.message_id:
            continue
        key = _import_key(req, msg)
        if events_repo.find_by_source_key(conn, prospect["id"], "linkedin-export", key):
            continue
        old = _make_source_event_key(req.conversation_url, msg.sender, msg.timestamp)
        matches = conn.execute(
            "SELECT id FROM conversation_events WHERE prospect_id=? AND source='linkedin-export' "
            "AND ((source_event_key=? AND content=?) OR (source_event_key LIKE 'repair:%' "
            "AND content=replace(replace(?,char(10),''),char(13),'')))",
            (prospect["id"], old, msg.text.strip(), msg.text.strip()),
        ).fetchall()
        if len(matches) == 1:
            direction = "outbound" if msg.is_outgoing else "inbound"
            conn.execute("UPDATE conversation_events SET source_event_key=?, direction=?, content=? WHERE id=?",
                         (key, direction, msg.text.strip(), matches[0][0]))
            audit_repo.write_audit(conn, entity_type="prospect", entity_id=prospect["id"],
                                   action="import_reconciled", actor="extension",
                                   metadata={"event_id": matches[0][0], "direction": direction})


async def _handle_sync(conn, req: SyncRequest, recent=None) -> SyncResponse:
    """Process a sync request: record messages, update state, return counts."""
    saved = 0
    duplicates = 0

    prospect = _resolve_import(conn, req)
    if prospect is not None:
        _reconcile_import(conn, prospect, req)

    for msg in req.messages:
        source_event_key = _import_key(req, msg)
        direction = "outbound" if msg.is_outgoing else "inbound"

        if prospect is None:
            # No matching prospect; skip but don't error.
            continue

        # Keep the original key for existing imports. LinkedIn can display
        # the same minute for several different messages from one sender.
        existing = events_repo.find_by_source_key(
            conn, prospect["id"], "linkedin-export", source_event_key
        )
        if not msg.message_id and existing and (existing["content"] != msg.text.strip() or existing["direction"] != direction):
            raw = f"{source_event_key}|{direction}|{msg.text.strip()}"
            source_event_key = hashlib.sha256(raw.encode()).hexdigest()[:32]

        try:
            result = conversation_service.record_message(
                conn,
                prospect_id=prospect["id"],
                direction=direction,
                content=msg.text,
                authored_by="user",
                source="linkedin-export",
                source_event_key=source_event_key,
                actor="extension",
            )
            if result["created"]:
                if recent is not None:
                    recent.setdefault(prospect["id"], set()).add(result["event_id"])
                if getattr(req, "import_id", None):
                    linkedin_inbox.record_import(conn, req.import_id, prospect["id"], [result["event_id"]])
                saved += 1
            else:
                duplicates += 1
        except Exception as exc:
            # Record the failure but continue processing remaining messages.
            _record_failed_sync(conn, req.conversation_url, str(exc))
            conn.commit()
            raise

    # Update sync state.
    if prospect is not None:
        status = "active"
        classified_idea_id = prospect["idea_id"]
        prospect_id = prospect["id"]
    else:
        status = "unclassified"
        classified_idea_id = None
        prospect_id = None

    _upsert_sync_state(
        conn,
        conversation_url=req.conversation_url,
        status=status,
        idea_id=classified_idea_id,
        prospect_id=prospect_id,
    )
    conn.commit()

    return SyncResponse(
        saved=saved,
        duplicates=duplicates,
        conversation_url=req.conversation_url,
    )


# -- app factory --


def create_app(conn, *, lifespan=None) -> FastAPI:
    """Build the FastAPI app wired to the given database connection."""
    app = FastAPI(title="DealFlow Chrome Extension Sync API", lifespan=lifespan)

    # Only IDs inserted during this API session belong in the New view.
    recent = {}
    def visible_ids(new_only, import_id):
        if not import_id:
            return recent if new_only else None
        scope = {}
        for key, mid in conn.execute(
            "SELECT thread_id, message_id FROM linkedin_import_messages WHERE import_id=? ORDER BY rowid",
            (import_id,),
        ):
            scope.setdefault(key, set()).add(mid)
        return scope

    # Local frontend, extension and injected LinkedIn page.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
        allow_origin_regex=r"^(chrome-extension://.*|https://(www\.)?linkedin\.com)$",
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.post("/api/sync", response_model=SyncResponse)
    async def sync_endpoint(req: SyncRequest, request: Request):
        try:
            result = await _handle_sync(conn, req, recent)
            if result.saved and hasattr(app.state, "imported"):
                app.state.imported.set()
            return result
        except Exception as exc:
            # The connection may be in a bad state after an error; reset it.
            try:
                conn.rollback()
            except Exception:
                pass
            # Return a 500 response instead of raising.
            return JSONResponse(
                status_code=500,
                content={"error": str(exc)},
            )

    @app.post("/api/inbox/process", status_code=202)
    async def process_inbox(payload: dict):
        if not hasattr(app.state, "imported"):
            return JSONResponse(status_code=503, content={"error":"Review worker unavailable"})
        app.state.imported.set()
        return {"queued": True}

    @app.post("/api/inbox")
    async def import_thread(req: InboxRequest, single: bool = False, import_id: str = ""):
        if import_id and req.import_id and import_id != req.import_id:
            return JSONResponse(status_code=400, content={"error": "Import ID mismatch"})
        import_id = import_id or req.import_id
        req.import_id = import_id
        inserted = {}
        result = await save_thread(req, inserted)
        if isinstance(result, JSONResponse):
            return result
        for key, ids in inserted.items():
            recent.setdefault(key, set()).update(ids)
        if single and hasattr(app.state, "imported"):
            app.state.imported.set()
        if import_id:
            payload = result if isinstance(result, dict) else result.model_dump()
            return {**payload, "import_id": import_id}
        return result

    async def save_thread(req: InboxRequest, inserted):
        """Match only known profiles or threads. Keep all other imports local."""
        import re
        if not re.fullmatch(r"https://www\.linkedin\.com/messaging/thread/[^/?#]+/?", req.conversation_url):
            return JSONResponse(status_code=400, content={"error": "Invalid thread URL"})
        known = conn.execute(
            "SELECT conversation_url FROM conversation_sync_state WHERE prospect_id IS NOT NULL "
            "AND rtrim(conversation_url,'/')=?", (req.conversation_url.rstrip("/"),),
        ).fetchone()
        if req.is_group:
            return linkedin_inbox.store(conn, req, inserted)
        if known:
            req.conversation_url = known[0]
        else:
            url = req.participant_linkedin_url
            normalized = normalize_linkedin_url(url)
            prospect = (_find_prospect_by_linkedin(conn, url)
                        if normalized and normalized.startswith("linkedin.com/in/")
                        and not normalized.startswith("linkedin.com/in/acoaa") else None)
            # Never hide older inbox history behind a partial CRM import.
            prior = conn.execute("SELECT messages_json,idea_id FROM linkedin_inbox WHERE conversation_url=?",
                                 (req.conversation_url.rstrip("/"),)).fetchone()
            if not prospect or not req.messages or (prior and (
                prior["idea_id"] not in (None, prospect["idea_id"]) or
                not {m["id"] for m in json.loads(prior[0])}.issubset({m.message_id for m in req.messages})
            )):
                return linkedin_inbox.store(conn, req, inserted)
            req.conversation_url = req.conversation_url.rstrip("/")
        try:
            return await _handle_sync(conn, req, inserted)
        except Exception:
            conn.rollback()
            raise

    @app.post("/api/debug")
    async def debug_endpoint(request: Request):
        """Accept debug/diagnostic data from the extension and save to file."""
        import json
        import os
        try:
            data = await request.json()
            debug_dir = os.path.join(os.path.dirname(__file__), "..", "..", ".scratch")
            os.makedirs(debug_dir, exist_ok=True)
            debug_path = os.path.join(debug_dir, "extension-debug.json")
            with open(debug_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False, default=str)
            # Also log to a simple text file for easy reading
            log_path = os.path.join(debug_dir, "extension-debug.log")
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"[{data.get('timestamp') or data.get('time') or 'now'}] {json.dumps(data, ensure_ascii=False, default=str)[:2000]}\n")
            return {"ok": True, "path": debug_path}
        except Exception as exc:
            return JSONResponse(status_code=500, content={"error": str(exc)})

    # -- conversation endpoints (T5 / spec #26) --

    @app.get("/api/conversations")
    async def list_conversations(new_only: bool = False, import_id: str = ""):
        """Return conversations (post-acceptance contacts) with metadata."""
        scope = visible_ids(new_only, import_id)
        if scope is not None and not scope:
            return {"conversations": [], "total": 0, **({"import_id": import_id} if import_id else {})}
        rows = events_repo.list_conversations(conn, include_imports=True)
        conversations = []
        for row in rows:
            pid = row["prospect_id"]
            if scope is not None and pid not in scope:
                continue
            # Get last message preview
            last_event = conn.execute(
                "SELECT content, direction FROM conversation_events "
                "WHERE prospect_id = ? ORDER BY seq DESC LIMIT 1",
                (pid,),
            ).fetchone()
            # Get message count
            count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM conversation_events WHERE prospect_id = ?",
                (pid,),
            ).fetchone()
            if scope is not None:
                events = [e for e in conversation_service.list_events(conn, pid) if e["id"] in scope[pid]]
                if not events:
                    continue
                last_event = events[-1]
                count_row = {"cnt": len(events)}
            conversations.append({
                "prospect_id": pid,
                "person_name": row["person_name"],
                "person_title": row["person_title"],
                "idea_name": row["idea_name"],
                "organization_name": row["organization_name"],
                "state": row["state"],
                "do_not_contact": bool(row["do_not_contact"]),
                "last_message_preview": last_event["content"][:80] if last_event else None,
                "message_count": count_row["cnt"],
                "last_direction": last_event["direction"] if last_event else "unknown",
            })
        conversations.extend(linkedin_inbox.list_threads(conn, scope))
        if scope is not None:
            order = {key:i for i, key in enumerate(scope)}
            conversations.sort(key=lambda c: order[c["prospect_id"]])
        return {"conversations": conversations, "total": len(conversations),
                **({"import_id": import_id} if import_id else {})}

    @app.post("/api/conversations/search")
    async def search_messages(req: dict):
        # Use a request body so private queries do not appear in URL logs.
        needle = normalize_search(str(req.get("text", "")).strip())
        if not needle:
            return {"ids": []}
        rows = conn.execute("""
            SELECT b.id, json_extract(m.value,'$.id'), json_extract(m.value,'$.content')
            FROM linkedin_inbox b, json_each(b.messages_json) m
            UNION ALL SELECT prospect_id, id, content FROM conversation_events
        """)
        scope = visible_ids(False, req.get("import_id"))
        return {"ids": sorted({pid for pid, mid, body in rows
                               if (scope is None or mid in scope.get(pid, ()))
                               and needle in normalize_search(body)})}

    @app.get("/api/conversations/{prospect_id}")
    async def get_conversation(prospect_id: str, new_only: bool = False, import_id: str = ""):
        """Return only the selected scan when requested."""
        scope = visible_ids(new_only, import_id)
        if scope is not None and prospect_id not in scope:
            return JSONResponse(status_code=404, content={"error": "not in this import"})
        if prospect_id.startswith("inbox-"):
            return linkedin_inbox.detail(conn, prospect_id, scope) or JSONResponse(
                status_code=404, content={"error": "not found"}
            )
        # Find the conversation row
        row = conn.execute(
            "SELECT "
            "  p.id AS prospect_id, p.idea_id, p.organization_id, p.person_id, "
            "  p.state, "
            "  i.name AS idea_name, "
            "  o.name AS organization_name, "
            "  pe.name AS person_name, pe.title AS person_title, "
            "  pe.do_not_contact AS do_not_contact, pe.dnc_reason AS dnc_reason, "
            "  pe.linkedin_url AS person_linkedin_url "
            "FROM prospects p "
            "JOIN ideas i ON i.id = p.idea_id "
            "JOIN organizations o ON o.id = p.organization_id "
            "LEFT JOIN people pe ON pe.id = p.person_id "
            "WHERE p.id = ?",
            (prospect_id,),
        ).fetchone()
        if row is None:
            return JSONResponse(status_code=404, content={"error": "not found"})

        events = conversation_service.list_events(conn, prospect_id)
        if scope is not None:
            events = [e for e in events if e["id"] in scope[prospect_id]]
        messages = [
            {
                "id": e["id"],
                "direction": e["direction"],
                "content": e["content"],
                "authored_by": e["authored_by"],
                "source": e["source"],
                "created_at": e["created_at"],
            }
            for e in events
        ]
        return {
            "prospect_id": row["prospect_id"],
            "person_name": row["person_name"],
            "person_title": row["person_title"],
            "idea_id": row["idea_id"],
            "idea_name": row["idea_name"],
            "organization_name": row["organization_name"],
            "state": row["state"],
            "do_not_contact": bool(row["do_not_contact"]),
            "person_linkedin_url": None if "/in/acoaa" in (row["person_linkedin_url"] or "").lower()
            else row["person_linkedin_url"],
            "messages": messages,
            "conversation_url": _thread_url(conn, prospect_id),
        }

    @app.get("/api/conversations/{prospect_id}/draft")
    async def get_conversation_draft(prospect_id: str):
        """Return the latest message draft for a conversation."""
        # Verify prospect exists
        row = conn.execute(
            "SELECT id FROM prospects WHERE id = ?", (prospect_id,)
        ).fetchone()
        if row is None:
            return JSONResponse(status_code=404, content={"error": "not found"})

        staged = replies_repo.latest(conn, prospect_id)
        if staged and staged["status"] in ("proposed", "approved"):
            return dict(staged)
        from storage.repositories import message_drafts as drafts_repo
        draft = drafts_repo.list_drafts(conn, prospect_id)
        if not draft:
            return JSONResponse(status_code=404, content={"error": "no draft"})

        latest = draft[-1]  # list_drafts orders by created_at ASC
        return {
            "prospect_id": prospect_id,
            "id": latest["id"],
            "content": latest["content"],
            "created_at": latest["created_at"],
        }

    @app.post("/api/conversations/{prospect_id}/suggest-idea")
    async def suggest_idea(prospect_id: str):
        if prospect_id.startswith("inbox-"):
            inbox = linkedin_inbox.detail(conn, prospect_id)
            events = inbox["messages"][:5] if inbox else []
        else:
            events = events_repo.list_events(conn, prospect_id)[:5]
        if not events:
            return JSONResponse(status_code=404, content={"error": "No messages"})
        messages = [
            {"text": event["content"], "sender": event["direction"],
             "is_outgoing": event["direction"] == "outbound"}
            for event in events
        ]
        try:
            match = classification_service.classify_conversation(conn=conn, messages=messages)
        except (classification_service.ClassificationError, ConfigError):
            return JSONResponse(status_code=503, content={"error": "Classification unavailable"})
        active = {idea["id"] for idea in ideas_repo.list_ideas(conn)}
        return {"idea_id": match if match in active else None}

    @app.put("/api/conversations/{prospect_id}/reclassify")
    async def reclassify_conversation(prospect_id: str, req: dict):
        """Reclassify a conversation to a different Idea."""
        idea_id = req.get("idea_id")
        if not idea_id:
            return JSONResponse(status_code=400, content={"error": "idea_id is required"})

        if prospect_id.startswith("inbox-"):
            current = linkedin_inbox.detail(conn, prospect_id)
            if not current or idea_id not in {i["id"] for i in ideas_repo.list_ideas(conn)}:
                return JSONResponse(status_code=404, content={"error": "Thread or active idea not found"})
            with conn:
                conn.execute("UPDATE linkedin_inbox SET idea_id=? WHERE id=?", (idea_id, prospect_id))
                audit_repo.write_audit(conn, entity_type="linkedin_inbox", entity_id=prospect_id,
                                       actor="user", action="inbox_idea_assigned",
                                       metadata={"old": current["idea_id"], "new": idea_id})
            return {"prospect_id": prospect_id, "old_idea_id": current["idea_id"], "new_idea_id": idea_id}

        try:
            result = identity_service.reclassify_conversation(
                conn,
                prospect_id=prospect_id,
                new_idea_id=idea_id,
                actor="user",
            )
            return result
        except ValueError as e:
            return JSONResponse(status_code=404, content={"error": str(e)})

    @app.get("/api/sync/status")
    async def sync_status():
        """Return sync state summary for the UI."""
        row = conn.execute(
            "SELECT MAX(ts) AS last_synced_at, COUNT(DISTINCT url) AS cnt FROM ("
            "SELECT last_synced_at AS ts, rtrim(conversation_url,'/') AS url FROM conversation_sync_state "
            "UNION ALL SELECT updated_at, conversation_url FROM linkedin_inbox)"
        ).fetchone()
        database = conn.execute("PRAGMA database_list").fetchone()[2]
        messages = conn.execute("""
            SELECT (SELECT COUNT(*) FROM conversation_events WHERE source='linkedin-export') +
                COALESCE(SUM(json_array_length(b.messages_json)), 0)
            FROM linkedin_inbox b WHERE NOT EXISTS (
                SELECT 1 FROM conversation_sync_state s WHERE s.prospect_id IS NOT NULL
                AND rtrim(s.conversation_url,'/')=b.conversation_url
            )
        """).fetchone()[0]
        latest = conn.execute("""
            SELECT import_id, COUNT(*) AS saved FROM linkedin_import_messages
            WHERE import_id=(SELECT import_id FROM linkedin_import_messages ORDER BY rowid DESC LIMIT 1)
            GROUP BY import_id
        """).fetchone()
        return {
            "last_scan": dict(latest) if latest else None,
            "fresh_inbox": database.endswith("dealflow-inbox.db"),
            "message_count": messages,
            "last_synced_at": row["last_synced_at"],
            "conversation_count": row["cnt"],
            "automation_ready": hasattr(app.state, "imported"),
            "scoped_imports": True,
            "launch_id": os.path.basename(os.getenv("DEALFLOW_LAUNCH_FILE", "")),
            "processing": getattr(app.state, "processing", False),
            "last_review": getattr(app.state, "last_review", None),
            "model_enabled": review_run.model_enabled(),
        }

    # -- failed syncs endpoints (T7 / spec #26) --

    @app.get("/api/failed-syncs")
    async def list_failed_syncs():
        """Return list of failed conversations with error details."""
        rows = conn.execute(
            "SELECT id, conversation_url, error_reason, retry_count, "
            "last_attempted_at, created_at "
            "FROM failed_syncs "
            "ORDER BY created_at DESC"
        ).fetchall()

        failed_syncs = [
            {
                "id": row["id"],
                "conversation_url": row["conversation_url"],
                "error_reason": row["error_reason"],
                "retry_count": row["retry_count"],
                "last_attempted_at": row["last_attempted_at"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]
        return {"failed_syncs": failed_syncs, "total": len(failed_syncs)}

    @app.post("/api/failed-syncs/{failed_id}/retry")
    async def retry_failed_sync(failed_id: str):
        """Reset retry_count and mark for retry."""
        row = conn.execute(
            "SELECT id, conversation_url, error_reason FROM failed_syncs WHERE id = ?",
            (failed_id,),
        ).fetchone()

        if row is None:
            return JSONResponse(status_code=404, content={"error": "not found"})

        ts = now_iso()
        conn.execute(
            "UPDATE failed_syncs SET retry_count = 0, last_attempted_at = ? "
            "WHERE id = ?",
            (ts, failed_id),
        )
        conn.commit()

        return {
            "id": row["id"],
            "conversation_url": row["conversation_url"],
            "error_reason": row["error_reason"],
            "retry_count": 0,
            "status": "pending_retry",
        }

    # -- idea endpoints (T8 / spec #26) --

    @app.get("/api/ideas")
    async def list_ideas():
        """Return list of ideas with status and hypothesis."""
        ideas = idea_service.list_ideas(conn, include_archived=True)
        return {"ideas": [dict(i) for i in ideas], "total": len(ideas)}

    @app.post("/api/ideas")
    async def create_idea(req: CreateIdeaRequest):
        """Create a new idea."""
        try:
            idea_id = idea_service.create_idea(
                conn, name=req.name, hypothesis=req.hypothesis
            )
            idea = idea_service.get_idea(conn, idea_id)
            return {"id": idea_id, "idea": dict(idea)}
        except ValueError as e:
            return JSONResponse(status_code=400, content={"error": str(e)})

    @app.put("/api/ideas/{idea_id}")
    async def update_idea(idea_id: str, req: UpdateIdeaRequest):
        """Update an idea's name and/or hypothesis."""
        try:
            idea = idea_service.update_idea(
                conn,
                idea_id=idea_id,
                name=req.name,
                hypothesis=req.hypothesis,
            )
            return {"id": idea_id, "idea": dict(idea)}
        except ValueError as e:
            return JSONResponse(status_code=400, content={"error": str(e)})

    @app.post("/api/ideas/{idea_id}/archive")
    async def archive_idea(idea_id: str):
        """Archive an idea."""
        try:
            idea = idea_service.archive_idea(conn, idea_id=idea_id)
            return {"id": idea_id, "idea": dict(idea)}
        except ValueError as e:
            return JSONResponse(status_code=400, content={"error": str(e)})

    @app.get("/api/ideas/{idea_id}/playbook")
    async def get_playbook(idea_id: str):
        """Get playbook config for an idea."""
        try:
            config, version = idea_service.get_playbook_config(conn, idea_id)
            return {"idea_id": idea_id, "version": version, "config": config.model_dump()}
        except Exception as e:
            return JSONResponse(status_code=404, content={"error": str(e)})

    # -- prospect endpoints (T9 / spec #26) --

    @app.get("/api/prospects")
    async def list_prospects(
        idea_id: Optional[str] = None,
        state: Optional[str] = None,
        min_fit_score: Optional[int] = None,
    ):
        """Return prospects with filters and score badges."""
        sql = (
            "SELECT "
            "  p.id AS prospect_id, p.idea_id, p.organization_id, p.person_id, "
            "  p.state, p.fit_score, p.icp_score, p.business_need_score, "
            "  p.recency_score, p.signal_strength_score, "
            "  i.name AS idea_name, "
            "  o.name AS organization_name, "
            "  pe.name AS person_name, pe.title AS person_title, "
            "  pe.do_not_contact AS do_not_contact, "
            "  pe.linkedin_url AS person_linkedin_url "
            "FROM prospects p "
            "JOIN ideas i ON i.id = p.idea_id "
            "JOIN organizations o ON o.id = p.organization_id "
            "LEFT JOIN people pe ON pe.id = p.person_id "
        )
        params = []
        conditions = []

        if idea_id:
            conditions.append("p.idea_id = ?")
            params.append(idea_id)
        if state:
            conditions.append("p.state = ?")
            params.append(state)
        if min_fit_score is not None:
            conditions.append("p.fit_score >= ?")
            params.append(min_fit_score)

        if conditions:
            sql += " WHERE " + " AND ".join(conditions)

        sql += " ORDER BY p.created_at DESC"

        rows = conn.execute(sql, params).fetchall()
        prospects = []
        for row in rows:
            # Get conversation count
            count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM conversation_events WHERE prospect_id = ?",
                (row["prospect_id"],),
            ).fetchone()

            prospects.append({
                "prospect_id": row["prospect_id"],
                "person_name": row["person_name"],
                "person_title": row["person_title"],
                "idea_name": row["idea_name"],
                "organization_name": row["organization_name"],
                "state": row["state"],
                "do_not_contact": bool(row["do_not_contact"]),
                "person_linkedin_url": row["person_linkedin_url"],
                "fit_score": row["fit_score"],
                "icp_score": row["icp_score"],
                "business_need_score": row["business_need_score"],
                "recency_score": row["recency_score"],
                "signal_strength_score": row["signal_strength_score"],
                "message_count": count_row["cnt"],
            })
        return {"prospects": prospects, "total": len(prospects)}

    @app.get("/api/prospects/{prospect_id}")
    async def get_prospect_detail(prospect_id: str):
        """Return prospect detail with scores and conversation history."""
        row = conn.execute(
            "SELECT "
            "  p.id AS prospect_id, p.idea_id, p.organization_id, p.person_id, "
            "  p.state, p.fit_score, p.icp_score, p.business_need_score, "
            "  p.recency_score, p.signal_strength_score, p.rationale, "
            "  p.review_reason, "
            "  i.name AS idea_name, "
            "  o.name AS organization_name, "
            "  pe.name AS person_name, pe.title AS person_title, "
            "  pe.do_not_contact AS do_not_contact, pe.dnc_reason AS dnc_reason, "
            "  pe.linkedin_url AS person_linkedin_url, pe.email AS person_email "
            "FROM prospects p "
            "JOIN ideas i ON i.id = p.idea_id "
            "JOIN organizations o ON o.id = p.organization_id "
            "LEFT JOIN people pe ON pe.id = p.person_id "
            "WHERE p.id = ?",
            (prospect_id,),
        ).fetchone()
        if row is None:
            return JSONResponse(status_code=404, content={"error": "not found"})

        # Get conversation events
        events = conversation_service.list_events(conn, prospect_id)
        messages = [
            {
                "id": e["id"],
                "direction": e["direction"],
                "content": e["content"],
                "authored_by": e["authored_by"],
                "source": e["source"],
                "created_at": e["created_at"],
            }
            for e in events
        ]

        return {
            "prospect_id": row["prospect_id"],
            "person_name": row["person_name"],
            "person_title": row["person_title"],
            "person_email": row["person_email"],
            "person_linkedin_url": row["person_linkedin_url"],
            "idea_name": row["idea_name"],
            "organization_name": row["organization_name"],
            "state": row["state"],
            "do_not_contact": bool(row["do_not_contact"]),
            "dnc_reason": row["dnc_reason"],
            "fit_score": row["fit_score"],
            "icp_score": row["icp_score"],
            "business_need_score": row["business_need_score"],
            "recency_score": row["recency_score"],
            "signal_strength_score": row["signal_strength_score"],
            "rationale": row["rationale"],
            "review_reason": row["review_reason"],
            "messages": messages,
            "conversation_url": _thread_url(conn, prospect_id),
        }

    # -- settings endpoints (T12 / spec #26) --

    def _get_extension_config_row(conn):
        """Return the default extension_config row or None."""
        return conn.execute(
            "SELECT * FROM extension_config WHERE key = 'default'"
        ).fetchone()

    @app.get("/api/settings")
    async def get_settings():
        """Return current settings (model provider, extension config, playbook defaults)."""
        import json

        # Model provider (currently env-based, no DB row)
        model_provider = {
            "provider": "deepseek",
            "api_key": "",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
        }

        # Extension config
        ext_row = _get_extension_config_row(conn)
        if ext_row is not None:
            extension_config = {
                "selectors": json.loads(ext_row["selectors_json"]),
                "version": ext_row["version"],
            }
        else:
            extension_config = {"selectors": {}, "version": 1}

        # Playbook defaults: return first idea's playbook as defaults
        ideas = idea_service.list_ideas(conn)
        playbook_defaults = {}
        if ideas:
            config, version = idea_service.get_playbook_config(conn, ideas[0]["id"])
            playbook_defaults = config.model_dump()

        return {
            "model_provider": model_provider,
            "extension_config": extension_config,
            "playbook_defaults": playbook_defaults,
        }

    @app.put("/api/settings")
    async def update_settings(req: UpdateSettingsRequest):
        """Update settings (model provider config is currently returned as-is)."""
        # Model provider config is environment-based; we acknowledge the update
        # but the actual values come from env vars.
        return {"success": True}

    @app.get("/api/settings/extension-config")
    async def get_extension_config():
        """Return DOM selectors as JSON."""
        import json

        ext_row = _get_extension_config_row(conn)
        if ext_row is not None:
            return {
                "selectors": json.loads(ext_row["selectors_json"]),
                "version": ext_row["version"],
            }
        return {"selectors": {}, "version": 1}

    @app.put("/api/settings/extension-config")
    async def update_extension_config(req: UpdateExtensionConfigRequest):
        """Update DOM selectors and increment version."""
        import json

        ts = now_iso()
        selectors_json = json.dumps(req.selectors)
        ext_row = _get_extension_config_row(conn)

        if ext_row is None:
            # Create new row
            conn.execute(
                "INSERT INTO extension_config "
                "(id, key, selectors_json, version, updated_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (new_ulid(), "default", selectors_json, 1, ts, ts),
            )
            conn.commit()
            return {"selectors": req.selectors, "version": 1}

        # Update existing row, incrementing version
        new_version = ext_row["version"] + 1
        conn.execute(
            "UPDATE extension_config SET "
            "selectors_json = ?, version = ?, updated_at = ? "
            "WHERE id = ?",
            (selectors_json, new_version, ts, ext_row["id"]),
        )
        conn.commit()
        return {"selectors": req.selectors, "version": new_version}

    # -- daily run endpoints (T6 / spec #26) --

    @app.get("/api/daily-runs")
    async def list_daily_runs():
        """Return recent daily runs with status, phase, counts."""
        runs = daily_run_service.list_runs(conn)
        return {"runs": [dict(r) for r in runs], "total": len(runs)}

    @app.get("/api/daily-runs/latest")
    async def get_latest_daily_run():
        """Return the latest run with its pending drafts."""
        runs = daily_run_service.list_runs(conn)
        if not runs:
            return {"run": None, "drafts": []}

        latest_run = runs[0]

        def queue(items, status):
            return [
                {**d, "status": status, "conversation_url": _thread_url(conn, d["prospect_id"])}
                for d in items
            ]

        return {
            "run": dict(latest_run),
            "drafts": queue(approval_service.list_pending(conn), "proposed"),
            "approved": queue(approval_service.list_approved(conn), "approved"),
            "escalated": queue(replies_repo.list_queue(conn, status="escalated"), "escalated"),
        }

    @app.post("/api/daily-runs/start")
    async def start_daily_run():
        try:
            return {"run": review_run.prepare(conn)}
        except review_run.Busy as exc:
            return JSONResponse(status_code=409, content={"error": str(exc)})

    @app.post("/api/daily-runs/approve-selected")
    async def approve_selected(draft_ids: list[str]):
        pending = {d["id"] for d in approval_service.list_pending(conn)}
        if not draft_ids or not set(draft_ids) <= pending:
            return JSONResponse(status_code=409, content={"error": "Refresh the review queue"})
        return approval_service.bulk_approve(conn, list(dict.fromkeys(draft_ids)))

    @app.post("/api/daily-runs/{run_id}/approve/{draft_id}")
    async def approve_draft(run_id: str, draft_id: str):
        """Approve a staged reply draft."""
        from storage.repositories import daily_runs as runs_repo
        run = runs_repo.get_run(conn, run_id)
        if run is None:
            return JSONResponse(status_code=404, content={"error": "run not found"})

        from storage.repositories import reply_drafts as drafts_repo
        draft = drafts_repo.get_draft(conn, draft_id)
        if draft is None or draft["run_id"] != run_id:
            return JSONResponse(status_code=404, content={"error": "draft not found"})

        try:
            result = approval_service.approve(conn, draft_id)
            return {"id": result["id"], "status": result["status"]}
        except (approval_service.ApprovalBlocked, ValueError, InvalidTransition) as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})

    @app.post("/api/daily-runs/{run_id}/reject/{draft_id}")
    async def reject_draft(run_id: str, draft_id: str):
        """Reject a staged reply draft."""
        from storage.repositories import daily_runs as runs_repo
        run = runs_repo.get_run(conn, run_id)
        if run is None:
            return JSONResponse(status_code=404, content={"error": "run not found"})

        from storage.repositories import reply_drafts as drafts_repo
        draft = drafts_repo.get_draft(conn, draft_id)
        if draft is None or draft["run_id"] != run_id:
            return JSONResponse(status_code=404, content={"error": "draft not found"})

        try:
            result = approval_service.reject(conn, draft_id)
            return {"id": result["id"], "status": result["status"]}
        except (ValueError, InvalidTransition) as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})

    # -- outreach queue endpoints (T10 / spec #26) --

    @app.get("/api/outreach-queue")
    async def list_outreach_queue():
        """Return prospects in the outreach queue with context."""
        items = outreach_service.list_queue(conn)
        return {"items": [dict(i) for i in items], "total": len(items)}

    @app.post("/api/outreach-queue/{prospect_id}/note")
    async def save_outreach_note(prospect_id: str, req: SaveNoteRequest):
        """Save a draft invitation note for a qualified prospect."""
        from domain.invite_note import InviteNoteTooLong
        try:
            result = outreach_service.save_note(
                conn, prospect_id=prospect_id, note=req.note, language=req.language
            )
            return {"prospect_id": prospect_id, "note": result["note"]}
        except InviteNoteTooLong as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})
        except GateViolation as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})
        except ValueError as exc:
            return JSONResponse(status_code=404, content={"error": str(exc)})

    @app.post("/api/outreach-queue/{prospect_id}/send")
    async def mark_outreach_sent(prospect_id: str):
        """Record that the invitation was sent manually (gate I2)."""
        try:
            result = outreach_service.record_invitation_sent(
                conn, prospect_id=prospect_id, sent_by="user"
            )
            return {"prospect_id": prospect_id, "state": result["state"]}
        except ValueError as exc:
            return JSONResponse(status_code=404, content={"error": str(exc)})
        except GateViolation as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})
        except InvalidTransition as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})

    @app.post("/api/outreach-queue/{prospect_id}/accept")
    async def record_outreach_acceptance(prospect_id: str, req: AcceptRequest):
        """Record verified acceptance (gate I1)."""
        method = (req.acceptance_method or "").strip()
        if method not in ACCEPTANCE_METHODS:
            return JSONResponse(
                status_code=400,
                content={
                    "error": f"acceptance_method must be one of {ACCEPTANCE_METHODS}; "
                    f"got {method!r}."
                },
            )
        try:
            result = connection_service.record_acceptance(
                conn,
                prospect_id=prospect_id,
                accepted_by="user",
                acceptance_method=method,
            )
            return {"prospect_id": prospect_id, "state": result["state"]}
        except ValueError as exc:
            return JSONResponse(status_code=404, content={"error": str(exc)})
        except GateViolation as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})
        except InvalidTransition as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})

    # -- validation insights endpoints (T11 / spec #26) --

    @app.get("/api/metrics")
    async def get_metrics():
        """Return funnel metrics for all ideas."""
        ideas_metrics = metrics_service.compute_all_ideas(conn)
        return {"ideas": ideas_metrics}

    @app.get("/api/evidence")
    async def list_evidence(
        idea_id: Optional[str] = None,
        evidence_class: Optional[str] = Query(None, alias="class"),
        category: Optional[str] = None,
    ):
        """Return evidence list with optional filters."""
        sql = (
            "SELECT e.id, e.prospect_id, e.class, e.claim, e.source, "
            "  e.confidence, e.extraction_method, e.supports_hypothesis, "
            "  e.category, e.created_at, "
            "  p.idea_id, i.name AS idea_name "
            "FROM evidence e "
            "JOIN prospects p ON p.id = e.prospect_id "
            "JOIN ideas i ON i.id = p.idea_id "
        )
        params = []
        conditions = []
        if idea_id:
            conditions.append("p.idea_id = ?")
            params.append(idea_id)
        if evidence_class:
            conditions.append("e.class = ?")
            params.append(evidence_class)
        if category:
            conditions.append("e.category = ?")
            params.append(category)
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY e.created_at DESC"

        rows = conn.execute(sql, params).fetchall()
        evidence = [dict(r) for r in rows]
        return {"evidence": evidence, "total": len(evidence)}

    @app.get("/api/hypotheses")
    async def get_hypotheses():
        """Return hypothesis support summary per idea."""
        ideas = idea_service.list_ideas(conn)
        hypotheses = []
        for idea in ideas:
            rows = conn.execute(
                "SELECT e.supports_hypothesis "
                "FROM evidence e "
                "JOIN prospects p ON p.id = e.prospect_id "
                "WHERE p.idea_id = ?",
                (idea["id"],),
            ).fetchall()
            if not rows:
                continue
            support = sum(1 for r in rows if r["supports_hypothesis"] == 1)
            contradict = sum(1 for r in rows if r["supports_hypothesis"] == 0)
            undetermined = sum(1 for r in rows if r["supports_hypothesis"] is None)
            hypotheses.append({
                "idea_id": idea["id"],
                "idea_name": idea["name"],
                "support": support,
                "contradict": contradict,
                "undetermined": undetermined,
                "total": len(rows),
            })
        return {"hypotheses": hypotheses}

    return app


def create_app_with_db() -> FastAPI:
    """Parameterless factory for uvicorn --factory mode."""
    from storage.db import connect
    conn = connect()
    return create_app(conn, lifespan=review_run.lifespan)
