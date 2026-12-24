-- T21 (issue #21): approval bookkeeping on staged reply drafts (spec #17, US19/US20).
--
-- `approved_at` records the instant an operator approved a draft, so an
-- approval older than the 7-day TTL can be reverted to `proposed` (pending)
-- and excluded from the executable set. Statuses themselves already exist in
-- 0009; the approval flow (#21) owns the transitions, and `audit_events`
-- (append-only) records who/when/what for every decision.
ALTER TABLE reply_drafts ADD COLUMN approved_at TEXT;
