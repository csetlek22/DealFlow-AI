"""FastAPI backend for Chrome extension LinkedIn sync (T1 / spec #26).

The extension POSTs structured conversation data to ``/api/sync``. The endpoint
generates a ``source_event_key`` per message (hash of conversation_url +
timestamp + sender) for idempotency, resolves the prospect by LinkedIn URL,
and delegates to ``conversation_service.record_message()``. Sync state and
errors are tracked in ``conversation_sync_state`` and ``failed_syncs``.
"""

import hashlib
import sqlite3
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from services import classification_service, conversation_service, identity_service, matching_service
from storage.ids import new_ulid, now_iso


# -- request/response models --


class SyncMessage(BaseModel):
    sender: str
    text: str
    timestamp: str
    is_outgoing: bool


class SyncRequest(BaseModel):
    conversation_url: str
    participant_name: str
    participant_linkedin_url: str
    messages: list[SyncMessage]


class SyncResponse(BaseModel):
    saved: int
    duplicates: int
    conversation_url: str


# -- helpers --


def _make_source_event_key(conversation_url: str, sender: str, timestamp: str) -> str:
    """Generate a deterministic idempotency key for a message."""
    raw = f"{conversation_url}|{timestamp}|{sender}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _find_prospect_by_linkedin(conn, linkedin_url: str) -> Optional[dict]:
    """Look up a prospect by the participant's LinkedIn URL."""
    row = conn.execute(
        "SELECT p.id FROM prospects p "
        "JOIN people pe ON pe.id = p.person_id "
        "WHERE pe.linkedin_url = ?",
        (linkedin_url,),
    ).fetchone()
    if row is None:
        return None
    from storage.repositories import prospects as prospects_repo

    return prospects_repo.get_prospect(conn, row["id"])


def _upsert_sync_state(
    conn,
    *,
    conversation_url: str,
    status: str,
    idea_id: Optional[str] = None,
    last_synced_message_id: Optional[str] = None,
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
            " idea_id, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                new_ulid(),
                conversation_url,
                last_synced_message_id,
                ts,
                idea_id,
                status,
                ts,
                ts,
            ),
        )
    else:
        conn.execute(
            "UPDATE conversation_sync_state SET "
            "last_synced_message_id = COALESCE(?, last_synced_message_id), "
            "last_synced_at = ?, idea_id = COALESCE(?, idea_id), "
            "status = ?, updated_at = ? "
            "WHERE id = ?",
            (
                last_synced_message_id,
                ts,
                idea_id,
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


async def _handle_sync(conn, req: SyncRequest) -> SyncResponse:
    """Process a sync request: record messages, update state, return counts."""
    saved = 0
    duplicates = 0

    # Resolve prospect by LinkedIn URL using the matching service.
    # If no prospect exists, auto-create one using the default idea.
    prospect = _find_prospect_by_linkedin(conn, req.participant_linkedin_url)

    if prospect is None:
        # No existing prospect. Try to create one using the matching service.
        default_idea_id = matching_service.get_default_idea(conn)
        if default_idea_id is not None:
            try:
                match_result = matching_service.match_or_create_prospect(
                    conn,
                    linkedin_url=req.participant_linkedin_url,
                    name=req.participant_name,
                    idea_id=default_idea_id,
                )
                # Fetch the newly created prospect.
                from storage.repositories import prospects as prospects_repo
                prospect = prospects_repo.get_prospect(conn, match_result["prospect_id"])
            except Exception:
                # If matching fails, leave prospect as None (unclassified).
                pass

    for msg in req.messages:
        source_event_key = _make_source_event_key(
            req.conversation_url, msg.sender, msg.timestamp
        )
        direction = "outbound" if msg.is_outgoing else "inbound"

        if prospect is None:
            # No matching prospect; skip but don't error.
            continue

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
    else:
        status = "unclassified"
        classified_idea_id = None
        # No prospect matched; try LLM classification on the first 5 messages.
        try:
            msg_dicts = [
                {
                    "sender": m.sender,
                    "text": m.text,
                    "timestamp": m.timestamp,
                    "is_outgoing": m.is_outgoing,
                }
                for m in req.messages
            ]
            classified_idea_id = classification_service.classify_conversation(
                conn=conn,
                messages=msg_dicts,
            )
            if classified_idea_id is not None:
                status = "unclassified"  # still unclassified but with an idea_id
        except classification_service.ClassificationError:
            # Classification failure is non-fatal; conversation stays unclassified.
            classified_idea_id = None

    _upsert_sync_state(
        conn,
        conversation_url=req.conversation_url,
        status=status,
        idea_id=classified_idea_id,
    )
    conn.commit()

    return SyncResponse(
        saved=saved,
        duplicates=duplicates,
        conversation_url=req.conversation_url,
    )


# -- app factory --


def create_app(conn) -> FastAPI:
    """Build the FastAPI app wired to the given database connection."""
    app = FastAPI(title="DealFlow Chrome Extension Sync API")

    # CORS: allow any chrome-extension:// origin.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # Chrome extension origins are dynamic; accept all.
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.post("/api/sync", response_model=SyncResponse)
    async def sync_endpoint(req: SyncRequest, request: Request):
        try:
            return await _handle_sync(conn, req)
        except Exception as exc:
            # The connection may be in a bad state after an error; reset it.
            try:
                conn.rollback()
            except Exception:
                pass
            # Return a 500 response instead of raising.
            from fastapi.responses import JSONResponse
            return JSONResponse(
                status_code=500,
                content={"error": str(exc)},
            )

    # -- conversation endpoints (T5 / spec #26) --

    @app.get("/api/conversations")
    async def list_conversations():
        """Return conversations (post-acceptance contacts) with metadata."""
        rows = conversation_service.list_conversations(conn)
        conversations = []
        for row in rows:
            pid = row["prospect_id"]
            # Get last message preview
            last_event = conn.execute(
                "SELECT content FROM conversation_events "
                "WHERE prospect_id = ? ORDER BY seq DESC LIMIT 1",
                (pid,),
            ).fetchone()
            # Get message count
            count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM conversation_events WHERE prospect_id = ?",
                (pid,),
            ).fetchone()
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
            })
        return {"conversations": conversations, "total": len(conversations)}

    @app.get("/api/conversations/{prospect_id}")
    async def get_conversation(prospect_id: str):
        """Return conversation detail with full message history."""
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
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=404, content={"error": "not found"})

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
            "idea_name": row["idea_name"],
            "organization_name": row["organization_name"],
            "state": row["state"],
            "do_not_contact": bool(row["do_not_contact"]),
            "person_linkedin_url": row["person_linkedin_url"],
            "messages": messages,
        }

    @app.get("/api/conversations/{prospect_id}/draft")
    async def get_conversation_draft(prospect_id: str):
        """Return the latest message draft for a conversation."""
        # Verify prospect exists
        row = conn.execute(
            "SELECT id FROM prospects WHERE id = ?", (prospect_id,)
        ).fetchone()
        if row is None:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=404, content={"error": "not found"})

        from storage.repositories import message_drafts as drafts_repo
        draft = drafts_repo.list_drafts(conn, prospect_id)
        if not draft:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=404, content={"error": "no draft"})

        latest = draft[-1]  # list_drafts orders by created_at ASC
        return {
            "prospect_id": prospect_id,
            "id": latest["id"],
            "content": latest["content"],
            "created_at": latest["created_at"],
        }

    @app.get("/api/sync/status")
    async def sync_status():
        """Return sync state summary for the UI."""
        row = conn.execute(
            "SELECT MAX(last_synced_at) AS last_synced_at, COUNT(*) AS cnt "
            "FROM conversation_sync_state"
        ).fetchone()
        return {
            "last_synced_at": row["last_synced_at"],
            "conversation_count": row["cnt"],
        }

    return app
