-- AG10a: preserve every delivery column and rowid, including live receipt state.
-- All statements run in the migration runner's BEGIN IMMEDIATE transaction.
-- Deferred foreign keys preserve references from comments, notifications, ticket_watch
-- and milestone_handoff_tickets across the drop and restoration.
PRAGMA defer_foreign_keys = ON;
CREATE TABLE dm_threads (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL UNIQUE REFERENCES agents(principal_id),
    created_at TEXT NOT NULL,
    last_message_at TEXT NOT NULL
);
CREATE TABLE dm_messages (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES dm_threads(id),
    author_id TEXT NOT NULL REFERENCES principals(id),
    body TEXT NOT NULL,
    body_text TEXT NOT NULL,
    reply_to TEXT REFERENCES dm_messages(id),
    client_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    delivery_id TEXT REFERENCES deliveries(id),
    answered_at TEXT,
    UNIQUE (thread_id, author_id, client_id)
);
CREATE INDEX idx_dm_messages_thread ON dm_messages(thread_id, created_at);
CREATE TABLE dm_reads (
    user_id TEXT NOT NULL REFERENCES users(principal_id),
    thread_id TEXT NOT NULL REFERENCES dm_threads(id),
    last_read_message_id TEXT NOT NULL REFERENCES dm_messages(id),
    PRIMARY KEY (user_id, thread_id)
);
ALTER TABLE users ADD COLUMN pinned_bubbles TEXT;

CREATE TABLE deliveries_bak AS SELECT rowid AS old_rowid, * FROM deliveries;
DROP TABLE deliveries;

CREATE TABLE deliveries (
    id                 TEXT PRIMARY KEY,
    event_seq          INTEGER NOT NULL REFERENCES events(seq),
    recipient_id       TEXT NOT NULL REFERENCES principals(id),
    ticket_id          TEXT REFERENCES tickets(id),
    comment_id         TEXT REFERENCES comments(id),
    reason             TEXT NOT NULL
                       CHECK (reason IN ('new_ticket', 'assigned', 'comment', 'mention', 'quick_ask', 'planned',
                                         'release', 'stalled', 'unblocked', 'dm')),
    state              TEXT NOT NULL DEFAULT 'pending'
                       CHECK (state IN ('pending', 'claimed', 'forwarded', 'uncertain', 'unroutable', 'obsolete')),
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
    attempted_session  TEXT,
    dm_message_id      TEXT REFERENCES dm_messages(id),
    CHECK ((ticket_id IS NULL) <> (dm_message_id IS NULL)),
    CHECK ((reason = 'dm') = (dm_message_id IS NOT NULL)),
    UNIQUE (event_seq, recipient_id)
);

INSERT INTO deliveries (rowid, id, event_seq, recipient_id, ticket_id, comment_id, reason, state, attempts, attempt_id,
    attempt_started_at, lease_until, next_attempt_at, last_error, gman_notified_at, seen_at,
    created_at, updated_at, attempted_session)
SELECT old_rowid, id, event_seq, recipient_id, ticket_id, comment_id, reason, state, attempts, attempt_id,
    attempt_started_at, lease_until, next_attempt_at, last_error, gman_notified_at, seen_at,
    created_at, updated_at, attempted_session
FROM deliveries_bak ORDER BY old_rowid;

DROP TABLE deliveries_bak;
CREATE INDEX idx_deliveries_due ON deliveries(state, next_attempt_at);
CREATE INDEX idx_deliveries_recipient ON deliveries(recipient_id, state);
CREATE INDEX idx_deliveries_stalled ON deliveries(created_at, recipient_id, state) WHERE reason = 'stalled';

