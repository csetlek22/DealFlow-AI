-- T20 (issue #20): staged reply drafts (spec #17, US5).
--
-- One row per staged draft version. A Daily Run stages the next message for a
-- person as version N; the previous version is frozen (content never changes)
-- and loses `is_latest`. Status starts as `proposed` (or `escalated` when a
-- deterministic operator-judgment trigger fired: meeting/pricing/etc.); the
-- approval flow (#21) transitions `proposed` to `approved`, `rejected`, or
-- `expired`. Nothing here is ever sent: this table is staging only.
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
                          'replaced', 'escalated')),
    escalation_reason TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    UNIQUE (prospect_id, draft_version)
);

CREATE INDEX idx_reply_drafts_latest
    ON reply_drafts(prospect_id, is_latest);
CREATE INDEX idx_reply_drafts_run
    ON reply_drafts(run_id);
CREATE INDEX idx_reply_drafts_idea
    ON reply_drafts(idea_id);
