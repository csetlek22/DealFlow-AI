-- T2: shared organization/person identity, source-aware idempotency, and the
-- organization deduplication review queue.

-- Stable source identity for idempotent imports (e.g. "notion:<page-id>").
-- Nullable: only present when a reliable external identifier exists (D2).
ALTER TABLE organizations ADD COLUMN source_key TEXT;

CREATE UNIQUE INDEX idx_org_source_key ON organizations(source_key)
    WHERE source_key IS NOT NULL AND source_key != '';

-- Normalized LinkedIn profile URL used as the person identity key. The original
-- URL stays in ``linkedin_url`` (D3); identity dedups on the normalized form.
ALTER TABLE people ADD COLUMN linkedin_url_normalized TEXT;

DROP INDEX IF EXISTS idx_person_linkedin;

CREATE UNIQUE INDEX idx_person_linkedin_normalized ON people(linkedin_url_normalized)
    WHERE linkedin_url_normalized IS NOT NULL AND linkedin_url_normalized != '';

-- Uncertain organization-identity matches awaiting human review (D1/D2).
-- A row links the newly-created organization to the existing candidate it
-- ambiguously matches; ``pending`` is the review-queue flag.
CREATE TABLE dedup_reviews (
    id              TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    candidate_id    TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    reason          TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    created_at      TEXT NOT NULL,
    resolved_at     TEXT,
    CHECK (organization_id <> candidate_id)
);

CREATE UNIQUE INDEX idx_dedup_reviews_pending ON dedup_reviews(organization_id, candidate_id, reason)
    WHERE status = 'pending';

CREATE INDEX idx_dedup_reviews_candidate ON dedup_reviews(candidate_id);
