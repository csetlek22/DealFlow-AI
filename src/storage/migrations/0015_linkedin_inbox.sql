-- Keep personal and group threads separate from the prospect pipeline.
CREATE TABLE linkedin_inbox (
    id TEXT PRIMARY KEY,
    conversation_url TEXT NOT NULL UNIQUE,
    participant_name TEXT NOT NULL,
    is_group INTEGER NOT NULL,
    messages_json TEXT NOT NULL,
    preview TEXT,
    updated_at TEXT NOT NULL
);
