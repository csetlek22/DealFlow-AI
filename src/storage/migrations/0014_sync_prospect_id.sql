-- T-RECLASSIFY: add prospect_id to conversation_sync_state for reclassification support.
--
-- This allows the reclassify endpoint to update the sync state's idea_id
-- when a conversation is re-assigned to a different Idea.

ALTER TABLE conversation_sync_state ADD COLUMN prospect_id TEXT REFERENCES prospects(id);
CREATE INDEX idx_conversation_sync_prospect ON conversation_sync_state(prospect_id);
