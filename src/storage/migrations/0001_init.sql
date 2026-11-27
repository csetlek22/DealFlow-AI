-- Ideas
CREATE TABLE ideas (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active',
    hypothesis    TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    archived_at   TEXT
);

-- Playbooks (versioned; a version is immutable once created)
CREATE TABLE playbooks (
    id            TEXT PRIMARY KEY,
    idea_id       TEXT NOT NULL REFERENCES ideas(id) ON DELETE CASCADE,
    version       INTEGER NOT NULL,
    config        TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    UNIQUE (idea_id, version)
);

-- Organizations (shared across ideas)
CREATE TABLE organizations (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    name_normalized TEXT NOT NULL,
    website         TEXT,
    domain          TEXT,
    industry        TEXT,
    size_range      TEXT,
    geography       TEXT,
    source_url      TEXT,
    retrieved_at    TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE UNIQUE INDEX idx_org_domain ON organizations(domain)
    WHERE domain IS NOT NULL AND domain != '';
CREATE INDEX idx_org_name_norm ON organizations(name_normalized);

-- People (shared across ideas)
CREATE TABLE people (
    id              TEXT PRIMARY KEY,
    organization_id TEXT REFERENCES organizations(id) ON DELETE SET NULL,
    name            TEXT NOT NULL,
    title           TEXT,
    linkedin_url    TEXT,
    email           TEXT,
    email_source    TEXT,
    confidence      TEXT NOT NULL DEFAULT 'low',
    source_url      TEXT,
    retrieved_at    TEXT,
    dedup_key       TEXT NOT NULL UNIQUE,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE UNIQUE INDEX idx_person_linkedin ON people(linkedin_url)
    WHERE linkedin_url IS NOT NULL AND linkedin_url != '';

-- Prospects (person-scoped idea <-> organization <-> person association)
CREATE TABLE prospects (
    id                  TEXT PRIMARY KEY,
    idea_id             TEXT NOT NULL REFERENCES ideas(id) ON DELETE CASCADE,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    person_id           TEXT REFERENCES people(id) ON DELETE SET NULL,
    state               TEXT NOT NULL DEFAULT 'DISCOVERED',
    fit_score           INTEGER,
    icp_score           INTEGER,
    business_need_score INTEGER,
    recency_score       INTEGER,
    signal_strength_score INTEGER,
    rationale           TEXT,
    review_reason       TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE UNIQUE INDEX idx_prospect_person ON prospects(idea_id, person_id)
    WHERE person_id IS NOT NULL;
CREATE UNIQUE INDEX idx_prospect_org ON prospects(idea_id, organization_id)
    WHERE person_id IS NULL;
CREATE UNIQUE INDEX idx_one_active_outreach_per_person ON prospects(person_id)
    WHERE person_id IS NOT NULL
      AND state IN ('INVITE_READY', 'INVITE_SENT', 'ACCEPTED_VERIFIED',
                    'MESSAGE_READY', 'AWAITING_REPLY', 'DISCOVERY_ACTIVE',
                    'MEETING_REQUESTED', 'QUALIFIED_OPPORTUNITY');

-- Outreach (one invitation campaign per prospect = one per idea + person)
CREATE TABLE outreach (
    id                TEXT PRIMARY KEY,
    prospect_id       TEXT NOT NULL UNIQUE REFERENCES prospects(id) ON DELETE CASCADE,
    note              TEXT NOT NULL DEFAULT '',
    char_count        INTEGER NOT NULL DEFAULT 0,
    language          TEXT NOT NULL DEFAULT 'en',
    sent_at           TEXT,
    sent_by           TEXT,
    accepted_at       TEXT,
    accepted_by       TEXT,
    acceptance_method TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

-- Conversation events (ordered)
CREATE TABLE conversation_events (
    id            TEXT PRIMARY KEY,
    prospect_id   TEXT NOT NULL REFERENCES prospects(id) ON DELETE CASCADE,
    seq           INTEGER NOT NULL,
    direction     TEXT NOT NULL,
    content       TEXT NOT NULL,
    authored_by   TEXT NOT NULL,
    source        TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    UNIQUE (prospect_id, seq)
);

-- Message drafts (never auto-sent)
CREATE TABLE message_drafts (
    id            TEXT PRIMARY KEY,
    prospect_id   TEXT NOT NULL REFERENCES prospects(id) ON DELETE CASCADE,
    content       TEXT NOT NULL,
    language      TEXT NOT NULL DEFAULT 'en',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- Evidence (typed claims; classes never merged)
CREATE TABLE evidence (
    id                  TEXT PRIMARY KEY,
    prospect_id         TEXT NOT NULL REFERENCES prospects(id) ON DELETE CASCADE,
    class               TEXT NOT NULL,
    claim               TEXT NOT NULL,
    source              TEXT NOT NULL,
    confidence          TEXT NOT NULL DEFAULT 'medium',
    extraction_method   TEXT NOT NULL,
    supports_hypothesis INTEGER,
    created_at          TEXT NOT NULL
);

-- Tasks (reminders)
CREATE TABLE tasks (
    id            TEXT PRIMARY KEY,
    prospect_id   TEXT REFERENCES prospects(id) ON DELETE CASCADE,
    type          TEXT NOT NULL,
    due_at        TEXT,
    done          INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);

-- Audit events (immutable, append-only)
CREATE TABLE audit_events (
    id            TEXT PRIMARY KEY,
    entity_type   TEXT NOT NULL,
    entity_id     TEXT NOT NULL,
    action        TEXT NOT NULL,
    actor         TEXT NOT NULL,
    metadata      TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL
);
