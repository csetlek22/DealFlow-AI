-- T19 (issue #19): Daily Run records (spec #17, US3).
--
-- One row per run: when it started and ended, its status, the phase it
-- reached, why it stopped (hard stop: read cap or session), and how many
-- reads/writes it performed. The row is inserted before any LinkedIn work
-- and updated at completion or hard stop, so a crash leaves a record of
-- where the run stopped.
CREATE TABLE daily_runs (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    status TEXT NOT NULL
        CHECK (status IN ('running', 'completed', 'stopped', 'failed')),
    phase TEXT NOT NULL,
    stop_reason TEXT,
    read_count INTEGER NOT NULL DEFAULT 0,
    write_count INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX idx_daily_runs_started_at ON daily_runs(started_at DESC);
