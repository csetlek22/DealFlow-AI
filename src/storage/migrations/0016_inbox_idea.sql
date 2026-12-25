-- A local inbox label is independent of prospect identity or acceptance.
ALTER TABLE linkedin_inbox ADD COLUMN idea_id TEXT REFERENCES ideas(id);

-- Model suggestions never overwrite the user's label.
ALTER TABLE linkedin_inbox ADD COLUMN suggested_id TEXT REFERENCES ideas(id);
ALTER TABLE linkedin_inbox ADD COLUMN classified_key TEXT;
