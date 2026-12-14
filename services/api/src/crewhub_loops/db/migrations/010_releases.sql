-- CL-21 R2: releases. New tables `releases` and `release_tickets`, release settings on `projects`, and a
-- rebuild of `deliveries` so `reason` accepts 'release'. SQLite cannot alter a CHECK, so the deliveries
-- rebuild copies 006: rows go to a scratch copy, the table is dropped and created again, the rows come back
-- with their rowids (deliveries.py orders by rowid, `planned` rows stay), the indexes are recreated.
-- comments and notifications point at `deliveries` by name. Dropping counts the children's rows as FK
-- violations, the deferred check (until COMMIT) sees them resolved again once the rows are back.
PRAGMA defer_foreign_keys = ON;

CREATE TABLE deliveries_bak AS SELECT rowid AS old_rowid, * FROM deliveries;
DROP TABLE deliveries;

CREATE TABLE deliveries (
    id                 TEXT PRIMARY KEY,
    event_seq          INTEGER NOT NULL REFERENCES events(seq),
    recipient_id       TEXT NOT NULL REFERENCES principals(id),
    ticket_id          TEXT NOT NULL REFERENCES tickets(id),
    comment_id         TEXT REFERENCES comments(id),
    reason             TEXT NOT NULL
                       CHECK (reason IN ('new_ticket', 'assigned', 'comment', 'mention', 'quick_ask', 'planned',
                                         'release')),
    state              TEXT NOT NULL DEFAULT 'pending'
                       CHECK (state IN ('pending', 'claimed', 'forwarded', 'uncertain', 'unroutable')),
    attempts           INTEGER NOT NULL DEFAULT 0,
    attempt_id         TEXT,
    attempt_started_at TEXT,
    lease_until        TEXT,
    next_attempt_at    TEXT,
    last_error         TEXT,
    gman_notified_at   TEXT,
    seen_at            TEXT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    UNIQUE (event_seq, recipient_id)
);

INSERT INTO deliveries (rowid, id, event_seq, recipient_id, ticket_id, comment_id, reason, state, attempts, attempt_id,
    attempt_started_at, lease_until, next_attempt_at, last_error, gman_notified_at, seen_at,
    created_at, updated_at)
SELECT old_rowid, id, event_seq, recipient_id, ticket_id, comment_id, reason, state, attempts, attempt_id,
    attempt_started_at, lease_until, next_attempt_at, last_error, gman_notified_at, seen_at,
    created_at, updated_at
FROM deliveries_bak ORDER BY old_rowid;

DROP TABLE deliveries_bak;
CREATE INDEX idx_deliveries_due ON deliveries(state, next_attempt_at);
CREATE INDEX idx_deliveries_recipient ON deliveries(recipient_id, state);

-- Release settings per project. NULL scheme = unversioned. The repo (`owner/repo`) is validated in the DTO.
ALTER TABLE projects ADD COLUMN release_scheme TEXT CHECK (release_scheme IN ('date', 'semver'));
ALTER TABLE projects ADD COLUMN release_repo TEXT;
ALTER TABLE projects ADD COLUMN app_note TEXT NOT NULL DEFAULT 'none' CHECK (app_note IN ('none', 'crewhub', 'own'));
ALTER TABLE projects ADD COLUMN next_release_number INTEGER NOT NULL DEFAULT 1;
ALTER TABLE projects ADD COLUMN release_seeded_at TEXT;

CREATE TABLE releases (
    id                 TEXT PRIMARY KEY,
    project_id         TEXT NOT NULL REFERENCES projects(id),
    number             INTEGER NOT NULL,
    version            TEXT CHECK (version IS NULL OR (length(version) BETWEEN 1 AND 40
                                                        AND version NOT GLOB '*[^0-9A-Za-z._+-]*')),
    title              TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
    notes_json         TEXT,
    notes_text         TEXT NOT NULL DEFAULT '',
    state              TEXT NOT NULL CHECK (state IN ('draft', 'published')),
    ticket_id          TEXT NOT NULL UNIQUE REFERENCES tickets(id),
    requested_lead_id  TEXT NOT NULL REFERENCES principals(id),
    created_by         TEXT NOT NULL REFERENCES principals(id),
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    published_at       TEXT,
    published_by       TEXT REFERENCES principals(id),
    github_tag_url     TEXT,
    tag_sha            TEXT CHECK (tag_sha IS NULL OR (length(tag_sha) = 40 AND tag_sha NOT GLOB '*[^0-9a-f]*')),
    tagged_at          TEXT,
    app_note_url       TEXT,
    app_note_skipped   TEXT,
    app_note_at        TEXT,
    deleted_at         TEXT,
    deleted_by         TEXT REFERENCES principals(id),
    revision           INTEGER NOT NULL DEFAULT 1,
    UNIQUE (project_id, number),
    CHECK ((state = 'published') = (published_at IS NOT NULL))
);
CREATE UNIQUE INDEX uq_releases_version ON releases(project_id, version) WHERE version IS NOT NULL;
CREATE UNIQUE INDEX uq_releases_one_draft ON releases(project_id) WHERE state = 'draft';
CREATE INDEX idx_releases_project ON releases(project_id, state, published_at);

-- Membership: a ticket is in at most one release (UNIQUE ticket_id). key, title, kind and closed_at are the
-- snapshot taken at creation, the published page shows it. Rows are deleted only for a draft.
CREATE TABLE release_tickets (
    release_id TEXT NOT NULL REFERENCES releases(id),
    ticket_id  TEXT NOT NULL UNIQUE REFERENCES tickets(id),
    position   INTEGER NOT NULL,
    key        TEXT NOT NULL,
    title      TEXT NOT NULL,
    kind       TEXT NOT NULL,
    closed_at  TEXT,
    PRIMARY KEY (release_id, ticket_id)
);
