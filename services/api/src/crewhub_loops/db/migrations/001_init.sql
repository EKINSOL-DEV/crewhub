-- crewhub-loops schema v1 (PLAN §1). Applied inside one transaction by db/migrate.py.

CREATE TABLE principals (
    id           TEXT PRIMARY KEY
                 CHECK (length(id) BETWEEN 2 AND 32
                        AND id NOT GLOB '*[^a-z0-9-]*'
                        AND id NOT GLOB '-*'),
    kind         TEXT NOT NULL CHECK (kind IN ('user', 'agent', 'system')),
    display_name TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE TABLE users (
    principal_id  TEXT PRIMARY KEY REFERENCES principals(id),
    role          TEXT NOT NULL CHECK (role IN ('admin', 'member')),
    password_hash TEXT,
    lang          TEXT NOT NULL DEFAULT 'en',
    theme         TEXT NOT NULL DEFAULT 'system' CHECK (theme IN ('system', 'light', 'dark')),
    disabled      INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1)),
    cred_version  INTEGER NOT NULL DEFAULT 0,
    updated_at    TEXT NOT NULL
);

CREATE TABLE sessions (
    token_hash   TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL REFERENCES users(principal_id),
    created_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    user_agent   TEXT
);
CREATE INDEX idx_sessions_user ON sessions(user_id);
CREATE INDEX idx_sessions_expires ON sessions(expires_at);

CREATE TABLE agents (
    principal_id  TEXT PRIMARY KEY REFERENCES principals(id),
    herdr_session TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('lead', 'router', 'probe')),
    disabled      INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1)),
    last_seen_at  TEXT
);

CREATE TABLE agent_keys (
    fingerprint  TEXT PRIMARY KEY,
    agent_id     TEXT NOT NULL REFERENCES agents(principal_id),
    digest       TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL,
    revoked_at   TEXT,
    last_used_at TEXT
);
CREATE INDEX idx_agent_keys_agent ON agent_keys(agent_id);

CREATE TABLE projects (
    id            TEXT PRIMARY KEY,
    slug          TEXT NOT NULL UNIQUE,
    key           TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    lead_id       TEXT NOT NULL REFERENCES principals(id),
    herdr_session TEXT,
    next_number   INTEGER NOT NULL DEFAULT 1,
    sort          INTEGER NOT NULL DEFAULT 0,
    archived_at   TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE tickets (
    id                TEXT PRIMARY KEY,
    key               TEXT NOT NULL UNIQUE,
    project_id        TEXT NOT NULL REFERENCES projects(id),
    number            INTEGER NOT NULL,
    title             TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    body_json         TEXT,
    body_text         TEXT NOT NULL DEFAULT '',
    kind              TEXT NOT NULL CHECK (kind IN ('task', 'feature', 'bug', 'question')),
    status            TEXT NOT NULL
                      CHECK (status IN ('backlog', 'planned', 'in_progress', 'review', 'done')),
    priority          TEXT NOT NULL DEFAULT 'normal'
                      CHECK (priority IN ('urgent', 'high', 'normal', 'low')),
    assignee_id       TEXT REFERENCES principals(id),
    waiting_on_id     TEXT REFERENCES principals(id),
    position          REAL NOT NULL DEFAULT 0,
    seed_id           TEXT,
    created_by        TEXT NOT NULL REFERENCES principals(id),
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    status_changed_at TEXT NOT NULL,
    closed_at         TEXT,
    archived_at       TEXT,
    version           INTEGER NOT NULL DEFAULT 1,
    UNIQUE (project_id, number),
    UNIQUE (project_id, seed_id)
);
CREATE INDEX idx_tickets_board ON tickets(project_id, status, position);
CREATE INDEX idx_tickets_assignee ON tickets(assignee_id, status);
CREATE INDEX idx_tickets_waiting_on ON tickets(waiting_on_id);
CREATE INDEX idx_tickets_updated ON tickets(updated_at);

CREATE TABLE labels (
    id         TEXT PRIMARY KEY,
    project_id TEXT REFERENCES projects(id),
    name       TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 40),
    color      TEXT NOT NULL CHECK (color IN ('coral', 'tangerine', 'circle', 'mist', 'ink')),
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX uq_labels_project_name ON labels(project_id, name)
    WHERE project_id IS NOT NULL;
CREATE UNIQUE INDEX uq_labels_global_name ON labels(name) WHERE project_id IS NULL;

CREATE TABLE ticket_labels (
    ticket_id TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    label_id  TEXT NOT NULL REFERENCES labels(id),
    PRIMARY KEY (ticket_id, label_id)
);
CREATE INDEX idx_ticket_labels_label ON ticket_labels(label_id);

CREATE TABLE comments (
    id          TEXT PRIMARY KEY,
    ticket_id   TEXT NOT NULL REFERENCES tickets(id),
    parent_id   TEXT REFERENCES comments(id),
    root_id     TEXT REFERENCES comments(id),
    author_id   TEXT NOT NULL REFERENCES principals(id),
    kind        TEXT NOT NULL DEFAULT 'normal' CHECK (kind IN ('normal', 'system')),
    delivery_id TEXT REFERENCES deliveries(id),
    system_code TEXT CHECK (system_code IN ('forwarded', 'retrying', 'uncertain', 'unroutable')),
    body_json   TEXT NOT NULL,
    body_text   TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    edited_at   TEXT,
    deleted_at  TEXT,
    CHECK ((kind = 'system') = (system_code IS NOT NULL)),
    CHECK (kind = 'normal' OR author_id = 'system')
);
CREATE INDEX idx_comments_ticket ON comments(ticket_id, created_at);
CREATE INDEX idx_comments_root ON comments(root_id);
CREATE UNIQUE INDEX uq_comments_delivery_code ON comments(delivery_id, system_code)
    WHERE delivery_id IS NOT NULL;

CREATE TABLE links (
    id           TEXT PRIMARY KEY,
    ticket_id    TEXT NOT NULL REFERENCES tickets(id),
    type         TEXT NOT NULL,
    ref          TEXT NOT NULL,
    url          TEXT NOT NULL,
    title        TEXT,
    status       TEXT,
    fetched_at   TEXT,
    fetch_error  TEXT,
    added_by     TEXT NOT NULL REFERENCES principals(id),
    created_at   TEXT NOT NULL,
    UNIQUE (ticket_id, type, ref)
);

CREATE TABLE attachments (
    id          TEXT PRIMARY KEY,
    ticket_id   TEXT REFERENCES tickets(id),
    comment_id  TEXT REFERENCES comments(id),
    uploader_id TEXT NOT NULL REFERENCES principals(id),
    filename    TEXT NOT NULL CHECK (length(filename) <= 200),
    mime        TEXT NOT NULL,
    size        INTEGER NOT NULL,
    sha256      TEXT NOT NULL,
    width       INTEGER,
    height      INTEGER,
    storage_key TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    bound_at    TEXT,
    deleted_at  TEXT
);
CREATE INDEX idx_attachments_ticket ON attachments(ticket_id);
CREATE INDEX idx_attachments_uploader ON attachments(uploader_id, bound_at);

CREATE TABLE ticket_history (
    id        INTEGER PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES tickets(id),
    actor_id  TEXT NOT NULL REFERENCES principals(id),
    field     TEXT NOT NULL CHECK (field IN (
                  'status', 'assignee', 'waiting_on', 'title', 'priority', 'kind', 'labels',
                  'body', 'project', 'comment.edited', 'comment.deleted', 'link.added',
                  'link.removed', 'attachment.added')),
    old       TEXT,
    new       TEXT,
    ts        TEXT NOT NULL
);
CREATE INDEX idx_history_ticket ON ticket_history(ticket_id, id);

CREATE TABLE events (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    type       TEXT NOT NULL,
    project_id TEXT REFERENCES projects(id),
    ticket_id  TEXT REFERENCES tickets(id),
    actor_id   TEXT NOT NULL REFERENCES principals(id),
    payload    TEXT NOT NULL
);
CREATE INDEX idx_events_ticket ON events(ticket_id);
CREATE INDEX idx_events_type_seq ON events(type, seq);

CREATE TABLE deliveries (
    id                 TEXT PRIMARY KEY,
    event_seq          INTEGER NOT NULL REFERENCES events(seq),
    recipient_id       TEXT NOT NULL REFERENCES principals(id),
    ticket_id          TEXT NOT NULL REFERENCES tickets(id),
    comment_id         TEXT REFERENCES comments(id),
    reason             TEXT NOT NULL
                       CHECK (reason IN ('new_ticket', 'assigned', 'comment', 'mention', 'quick_ask')),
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
CREATE INDEX idx_deliveries_due ON deliveries(state, next_attempt_at);
CREATE INDEX idx_deliveries_recipient ON deliveries(recipient_id, state);

CREATE TABLE notifications (
    id           TEXT PRIMARY KEY,
    delivery_id  TEXT NOT NULL REFERENCES deliveries(id),
    recipient_id TEXT NOT NULL REFERENCES principals(id),
    code         TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    sent_at      TEXT,
    outcome      TEXT CHECK (outcome IN ('sent', 'uncertain')),
    UNIQUE (delivery_id, code)
);
CREATE INDEX idx_notifications_sent ON notifications(sent_at);

CREATE TABLE import_ledger (
    source_key  TEXT PRIMARY KEY,
    ticket_id   TEXT REFERENCES tickets(id),
    checksum    TEXT NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE team_snapshot (
    id      INTEGER PRIMARY KEY CHECK (id = 1),
    ts      TEXT NOT NULL,
    payload TEXT NOT NULL
);

-- Fixed system principals: the actor of server-made comments and of the legacy import.
INSERT INTO principals (id, kind, display_name, created_at) VALUES
    ('system', 'system', 'System', strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    ('legacy-import', 'system', 'Legacy import', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
