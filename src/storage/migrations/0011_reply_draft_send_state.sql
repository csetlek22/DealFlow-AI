-- no-foreign-keys (table rebuild, per MIGRATIONS.md table-rebuild rule)
-- T22 (issue #22): send-execution lifecycle on staged reply drafts (spec #17, US21/US22).
--
-- SQLite cannot ALTER a CHECK constraint, so the table is rebuilt with three
-- execution states appended to the approval lifecycle:
--   * `sending`   — durable in-flight marker committed BEFORE the client call,
--                   so a crash between send and verification can never leave an
--                   approved draft re-sendable (no duplicate sends on restart);
--   * `sent`      — delivery confirmed by reading the conversation back in the
--                   same run (the only state that means "observed on LinkedIn");
--   * `uncertain` — the send failed or the read-back did not match: operator
--                   resolution required, never retried automatically.
-- Nothing references reply_drafts, so the rebuild is safe; all rows and the
-- three indexes are carried over unchanged.
ALTER TABLE reply_drafts RENAME TO reply_drafts_old;

CREATE TABLE reply_drafts (
    id                TEXT PRIMARY KEY,
    run_id            TEXT NOT NULL REFERENCES daily_runs(id) ON DELETE CASCADE,
    idea_id           TEXT NOT NULL REFERENCES ideas(id) ON DELETE CASCADE,
    prospect_id       TEXT NOT NULL REFERENCES prospects(id) ON DELETE CASCADE,
    content           TEXT NOT NULL,
    language          TEXT NOT NULL DEFAULT 'en',
    draft_version     INTEGER NOT NULL,
    is_latest         INTEGER NOT NULL DEFAULT 1,
    status            TEXT NOT NULL
        CHECK (status IN ('proposed', 'approved', 'rejected', 'expired',
                          'replaced', 'escalated', 'sending', 'sent',
                          'uncertain')),
    escalation_reason TEXT,
    approved_at       TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    UNIQUE (prospect_id, draft_version)
);

INSERT INTO reply_drafts
    (id, run_id, idea_id, prospect_id, content, language, draft_version,
     is_latest, status, escalation_reason, approved_at, created_at, updated_at)
SELECT id, run_id, idea_id, prospect_id, content, language, draft_version,
       is_latest, status, escalation_reason, approved_at, created_at, updated_at
FROM reply_drafts_old;

DROP TABLE reply_drafts_old;

CREATE INDEX idx_reply_drafts_latest
    ON reply_drafts(prospect_id, is_latest);
CREATE INDEX idx_reply_drafts_run
    ON reply_drafts(run_id);
CREATE INDEX idx_reply_drafts_idea
    ON reply_drafts(idea_id);
