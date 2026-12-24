-- Daily Run records surface how many conversation participants could not be
-- matched to a person (US14, spec #17): an additive column, defaults to 0.
ALTER TABLE daily_runs ADD COLUMN unmatched_count INTEGER NOT NULL DEFAULT 0;
