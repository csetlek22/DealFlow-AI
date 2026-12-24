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

from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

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
    evidence_service,
    idea_service,
    identity_service,
    matching_service,
    metrics_service,
    outreach_service,
)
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

    # If still no prospect, try LLM classification to find an idea, then create prospect.
    if prospect is None:
        try:
            msg_dicts = [
                {
                    "sender": m.sender,
                    "text": m.text,
                    "timestamp": m.timestamp,
                    "is_outgoing": m.is_outgoing,
                }
                for m in req.messages[:5]  # classify on first 5 messages
            ]
            classified_idea_id = classification_service.classify_conversation(
                conn=conn,
                messages=msg_dicts,
            )
            if classified_idea_id is not None:
                # Classification found an idea; try to create a prospect.
                try:
                    match_result = matching_service.match_or_create_prospect(
                        conn,
                        linkedin_url=req.participant_linkedin_url,
                        name=req.participant_name,
                        idea_id=classified_idea_id,
                    )
                    from storage.repositories import prospects as prospects_repo
                    prospect = prospects_repo.get_prospect(conn, match_result["prospect_id"])
                except Exception:
                    # If creation fails, conversation stays unclassified.
                    pass
        except classification_service.ClassificationError:
            # Classification failure is non-fatal.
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


def create_app(conn) -> FastAPI:
    """Build the FastAPI app wired to the given database connection."""
    app = FastAPI(title="DealFlow Chrome Extension Sync API")

    # CORS: allow only chrome-extension:// origins.
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^chrome-extension://.*",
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
            "idea_id": row["idea_id"],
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
            return JSONResponse(status_code=404, content={"error": "not found"})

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

    @app.put("/api/conversations/{prospect_id}/reclassify")
    async def reclassify_conversation(prospect_id: str, req: dict):
        """Reclassify a conversation to a different Idea."""
        idea_id = req.get("idea_id")
        if not idea_id:
            return JSONResponse(status_code=400, content={"error": "idea_id is required"})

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
            "SELECT MAX(last_synced_at) AS last_synced_at, COUNT(*) AS cnt "
            "FROM conversation_sync_state"
        ).fetchone()
        return {
            "last_synced_at": row["last_synced_at"],
            "conversation_count": row["cnt"],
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

        # Get pending drafts for the latest run. list_pending returns
        # rows without a 'status' key (status is always 'proposed').
        pending = approval_service.list_pending(conn)
        drafts = [
            {
                "id": d["id"],
                "run_id": d["run_id"],
                "prospect_id": d["prospect_id"],
                "idea_id": d["idea_id"],
                "content": d["content"],
                "language": d["language"],
                "draft_version": d["draft_version"],
                "status": "proposed",
                "escalation_reason": d["escalation_reason"],
                "person_name": d["person_name"],
                "person_linkedin_url": d.get("person_linkedin_url"),
                "idea_name": d["idea_name"],
                "prospect_state": d["prospect_state"],
                "created_at": d["created_at"],
            }
            for d in pending
            if d["run_id"] == latest_run["id"]
        ]

        return {"run": dict(latest_run), "drafts": drafts}

    @app.post("/api/daily-runs/start")
    async def start_daily_run():
        """Trigger a new daily run using the fake LinkedIn client."""
        from linkedin.fake import FakeLinkedInClient

        try:
            run = daily_run_service.run_daily(conn, client=FakeLinkedInClient())
            return {
                "run": {
                    "id": run["id"],
                    "status": run["status"],
                    "phase": run["phase"],
                    "stop_reason": run.get("stop_reason"),
                    "read_count": run["read_count"],
                    "write_count": run["write_count"],
                    "unmatched_count": run.get("unmatched_count", 0),
                    "started_at": run["started_at"],
                    "ended_at": run.get("ended_at"),
                },
            }
        except Exception as exc:
            return JSONResponse(
                status_code=500,
                content={"error": str(exc)},
            )

    @app.post("/api/daily-runs/{run_id}/approve/{draft_id}")
    async def approve_draft(run_id: str, draft_id: str):
        """Approve a staged reply draft."""
        from storage.repositories import daily_runs as runs_repo
        run = runs_repo.get_run(conn, run_id)
        if run is None:
            return JSONResponse(status_code=404, content={"error": "run not found"})

        from storage.repositories import reply_drafts as drafts_repo
        draft = drafts_repo.get_draft(conn, draft_id)
        if draft is None:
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
        if draft is None:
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
