-- T6 (issue #12): evidence idempotency under concurrent connections.
--
-- A UNIQUE index on the natural idempotency key makes re-inserting the same
-- claim (same prospect + class + source + claim) a no-op even when two
-- connections race past the repository's check-then-insert guard. `class`,
-- `source`, and `claim` are all NOT NULL, so no partial index is needed.
CREATE UNIQUE INDEX idx_evidence_claim
    ON evidence(prospect_id, class, source, claim);
