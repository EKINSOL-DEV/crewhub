-- CL-27 W1: stall watchdog storage (PLAN-crewhub-loops-watchdog §1.6).
-- 1. `deliveries` is rebuilt (copy of 010): reason gains 'stalled', state gains 'obsolete'. SQLite cannot alter a
--    CHECK, so rows go to a scratch copy, the table is dropped and created again, the rows come back with their
--    rowids (deliveries.py orders by rowid), the indexes are recreated. comments and notifications point at
--    `deliveries` by name: dropping counts the children's rows as FK violations, the deferred check (until
--    COMMIT) sees them resolved again once the rows are back.
-- 2. `notifications` is rebuilt: delivery_id becomes NULL-able; ticket_id, subject and dedupe_key arrive.
--    dedupe_key is backfilled `d:<delivery_id>:<code>`, so "once per delivery and code" still holds.
-- 3. New tables ticket_watch, watchdog_runs, lane_inputs; the global label `awaiting-deploy`.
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
                                         'release', 'stalled')),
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

CREATE TABLE notifications_bak AS SELECT rowid AS old_rowid, * FROM notifications;
DROP TABLE notifications;

CREATE TABLE notifications (
    id           TEXT PRIMARY KEY,
    delivery_id  TEXT REFERENCES deliveries(id),
    recipient_id TEXT NOT NULL REFERENCES principals(id),
    code         TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    sent_at      TEXT,
    outcome      TEXT CHECK (outcome IN ('sent', 'uncertain')),
    claim_id     TEXT,
    claimed_at   TEXT,
    ticket_id    TEXT REFERENCES tickets(id),
    subject      TEXT,
    dedupe_key   TEXT NOT NULL UNIQUE,
    UNIQUE (delivery_id, code),
    CHECK (delivery_id IS NOT NULL OR ticket_id IS NOT NULL OR subject IS NOT NULL)
);

INSERT INTO notifications (rowid, id, delivery_id, recipient_id, code, created_at, sent_at, outcome, claim_id,
    claimed_at, dedupe_key)
SELECT old_rowid, id, delivery_id, recipient_id, code, created_at, sent_at, outcome, claim_id, claimed_at,
    'd:' || delivery_id || ':' || code
FROM notifications_bak ORDER BY old_rowid;

DROP TABLE notifications_bak;
CREATE INDEX idx_notifications_sent ON notifications(sent_at);

-- One row per watched ticket. Stall state lives here, not in `tickets`: watchdog writes never bump
-- `version`/`updated_at` and never touch `ticket_history`.
CREATE TABLE ticket_watch (
    ticket_id                  TEXT PRIMARY KEY REFERENCES tickets(id),
    observed_at                TEXT,
    observed_session           TEXT,
    observed_pane              TEXT,
    observed_assignee          TEXT,
    unattended_since           TEXT,
    episode                    INTEGER NOT NULL DEFAULT 0,
    state                      TEXT CHECK (state IN ('stalled', 'attention')),
    detected_at                TEXT,
    quiet_since                TEXT,
    nudges                     INTEGER NOT NULL DEFAULT 0,
    last_nudge_at              TEXT,
    delivery_id                TEXT REFERENCES deliveries(id),
    delivery_recipient_id      TEXT REFERENCES principals(id),
    last_stall_nudge_at        TEXT,
    escalated_at               TEXT,
    escalation_notification_id TEXT REFERENCES notifications(id),
    updated_at                 TEXT NOT NULL
);
CREATE INDEX idx_ticket_watch_state ON ticket_watch(state) WHERE state IS NOT NULL;

-- The newest 2000 rows are kept (by the runner).
CREATE TABLE watchdog_runs (
    id                 INTEGER PRIMARY KEY,
    started_at         TEXT NOT NULL,
    finished_at        TEXT,
    outcome            TEXT NOT NULL CHECK (outcome IN ('ok', 'unavailable', 'clock_reset', 'error')),
    candidates         INTEGER NOT NULL DEFAULT 0,
    stalled            INTEGER NOT NULL DEFAULT 0,
    attention          INTEGER NOT NULL DEFAULT 0,
    nudged             INTEGER NOT NULL DEFAULT 0,
    escalated          INTEGER NOT NULL DEFAULT 0,
    resumed            INTEGER NOT NULL DEFAULT 0,
    suppressed_keyless INTEGER NOT NULL DEFAULT 0,
    error              TEXT
);

-- Unsent-input reports: ids, hashes and lengths only, never text. Rows unseen for 24 h are pruned.
CREATE TABLE lane_inputs (
    session       TEXT NOT NULL,
    name          TEXT NOT NULL,
    pane          TEXT NOT NULL,
    hash          TEXT NOT NULL,
    state         TEXT NOT NULL CHECK (state IN ('empty', 'ghost', 'typed', 'unknown')),
    length        INTEGER NOT NULL CHECK (length >= 0),
    first_seen_at TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    reported_at   TEXT,
    PRIMARY KEY (session, name, pane, hash)
);

INSERT OR IGNORE INTO labels (id, project_id, name, color, created_at)
VALUES ('lb_awaiting_deploy', NULL, 'awaiting-deploy', 'mist', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
