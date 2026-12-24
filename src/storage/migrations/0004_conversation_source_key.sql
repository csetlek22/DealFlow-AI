-- T5 (issue #11): source-aware idempotency for conversation events.
--
-- A nullable source identity for a message so a repeated entry/import of the
-- same message (same prospect + source + key) is idempotent. Content is never
-- used to dedupe: two legitimately identical messages (e.g. "Thanks!") stay
-- separate rows. The key is scoped to prospect and source (a LinkedIn message
-- id is unique per source; a manual-UI operation id is unique per submission).
ALTER TABLE conversation_events ADD COLUMN source_event_key TEXT;

CREATE UNIQUE INDEX idx_conversation_event_source_key
    ON conversation_events(prospect_id, source, source_event_key)
    WHERE source_event_key IS NOT NULL AND source_event_key != '';
