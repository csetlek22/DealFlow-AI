"""HTTP backend the DealFlow AI Chrome extension posts LinkedIn conversations to.

Run it locally with ``python src/sync_api.py``; it serves
``POST http://localhost:8000/api/sync``. Set ``DEALFLOW_DB_PATH`` to choose the
SQLite file (defaults to ``dealflow.db`` in the working directory).
"""

import json
import sqlite3
from contextlib import closing

import uvicorn
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import sync_store

# Chrome extension IDs are 32 characters in the range a-p.
EXTENSION_ORIGIN_REGEX = r"chrome-extension://[a-p]{32}"


class SyncMessage(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    sender: str = Field(min_length=1)
    text: str
    timestamp: str = Field(min_length=1)
    is_outgoing: bool


class SyncPayload(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    conversation_url: str = Field(min_length=1)
    participant_name: str = Field(min_length=1)
    participant_linkedin_url: str | None = None
    messages: list[SyncMessage] = Field(min_length=1)


def _validation_reason(exc):
    return "; ".join(
        f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
        for error in exc.errors()
    )


def _save(db_path, payload):
    with closing(sync_store.connect(db_path)) as conn:
        return sync_store.save_conversation(conn, payload)


def _record_failure(db_path, conversation_url, reason):
    with closing(sync_store.connect(db_path)) as conn:
        sync_store.record_failed_sync(conn, conversation_url, reason)


async def sync_conversation(request: Request) -> JSONResponse:
    db_path = request.app.state.db_path

    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"detail": "Request body must be valid JSON."}, status_code=400)

    try:
        payload = SyncPayload.model_validate(body)
    except ValidationError as exc:
        conversation_url = body.get("conversation_url") if isinstance(body, dict) else None

        if isinstance(conversation_url, str) and conversation_url.strip():
            await run_in_threadpool(
                _record_failure, db_path, conversation_url.strip(), _validation_reason(exc)
            )

        return JSONResponse(
            {"detail": json.loads(exc.json(include_url=False))}, status_code=422
        )

    try:
        result = await run_in_threadpool(_save, db_path, payload)
    except sqlite3.Error as exc:
        await run_in_threadpool(
            _record_failure,
            db_path,
            payload.conversation_url,
            f"{type(exc).__name__}: {exc}",
        )
        return JSONResponse({"detail": "Could not save the conversation."}, status_code=500)

    return JSONResponse(result)


def create_app(db_path=None):
    """Build the sync app; ``db_path`` overrides ``DEALFLOW_DB_PATH``."""
    app = Starlette(
        routes=[Route("/api/sync", sync_conversation, methods=["POST"])],
        middleware=[
            Middleware(
                CORSMiddleware,
                allow_origin_regex=EXTENSION_ORIGIN_REGEX,
                allow_methods=["POST"],
                allow_headers=["Content-Type"],
            )
        ],
    )
    app.state.db_path = db_path
    return app


app = create_app()


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
