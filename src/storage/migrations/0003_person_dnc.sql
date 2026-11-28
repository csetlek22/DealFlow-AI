-- T4 (issue #10): global Do Not Contact (DNC) for people (decision D3).
--
-- A person-level flag that persists across ideas and restarts. It is set when a
-- person opts out (prospect state OPTED_OUT) or is explicitly blocked, and is
-- never set by DECLINED / DISCONNECTED / CLOSED (those stay idea-scoped).
-- Enforced in the service layer (identity/outreach/connection) with a
-- transactional audit event on every change. No automatic reversal exists in
-- T4, so this is forward-only: the flag turns on, never off.
ALTER TABLE people ADD COLUMN do_not_contact INTEGER NOT NULL DEFAULT 0;
ALTER TABLE people ADD COLUMN dnc_reason   TEXT;  -- 'opted_out' | 'blocked'
ALTER TABLE people ADD COLUMN dnc_at       TEXT;  -- ISO-8601 UTC
ALTER TABLE people ADD COLUMN dnc_actor    TEXT;
