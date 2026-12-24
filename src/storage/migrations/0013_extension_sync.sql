-- T1 (issue #27): schema for Chrome extension LinkedIn sync.
--
-- conversation_sync_state tracks per-conversation sync progress so the
-- extension can resume where it left off. Each conversation_url maps to at
-- most one prospect (via idea_id) and a status that drives the UI badge.
--
-- failed_syncs records errors for retry/backoff. A row appears when the sync
-- endpoint encounters an unexpected error; retry_count increments on each
-- re-attempt.
--
-- extension_config stores DOM selectors the extension uses to scrape
-- LinkedIn. The UI lets operators tune selectors without touching the
-- extension code; version tracks changes.

CREATE TABLE conversation_sync_state (
    id                      TEXT PRIMARY KEY,
    conversation_url        TEXT NOT NULL UNIQUE,
    last_synced_message_id  TEXT,
    last_synced_at          TEXT,
    idea_id                 TEXT,
    status                  TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'failed', 'unclassified')),
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);

CREATE TABLE failed_syncs (
    id                  TEXT PRIMARY KEY,
    conversation_url    TEXT NOT NULL,
    error_reason        TEXT NOT NULL,
    retry_count         INTEGER NOT NULL DEFAULT 0,
    last_attempted_at   TEXT NOT NULL,
    created_at          TEXT NOT NULL
);
CREATE INDEX idx_failed_syncs_url ON failed_syncs(conversation_url);

CREATE TABLE extension_config (
    id              TEXT PRIMARY KEY,
    key             TEXT NOT NULL UNIQUE,
    selectors_json  TEXT NOT NULL DEFAULT '{}',
    version         INTEGER NOT NULL DEFAULT 1,
    updated_at      TEXT NOT NULL,
    created_at      TEXT NOT NULL
);
