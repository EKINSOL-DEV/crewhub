-- CL-44 T64: "blocked by / is blocking until Review" between tickets.
-- 1. `ticket_history` is rebuilt: field gains 'relation'. Ids are kept (the history cursor pages by id) and the index
--    is recreated. `milestone_members_log.history_id` points at it: the DROP counts every log row as a deferred
--    violation, and only rows inserted into the final table AFTER the drop count it down again, so the rows go through
--    a plain `_bak` copy (the same dance as `deliveries` in 012) instead of a `_new` table renamed over the old one.
-- 2. `deliveries` is rebuilt (copy of 012 + 020's `attempted_session`): reason gains 'unblocked'. Rows come back with their rowids (deliveries.py
--    orders by rowid), the three indexes are recreated. comments, notifications, ticket_watch and
--    milestone_handoff_tickets point at it by name (deferred check, as in 012).
-- 3. `ticket_relations`: A blocks B (B is "blocked by" A). `until` is the release condition: only 'until_review' today
--    (a blocker in Review or Done releases; archived tickets are Done); the column is there so 'until_done' can be added
--    by a later migration. Blocked is derived, never stored.
PRAGMA defer_foreign_keys = ON;

CREATE TABLE ticket_history_bak AS SELECT * FROM ticket_history;
DROP TABLE ticket_history;
CREATE TABLE ticket_history (
    id        INTEGER PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES tickets(id),
    actor_id  TEXT NOT NULL REFERENCES principals(id),
    field     TEXT NOT NULL CHECK (field IN (
                  'status', 'assignee', 'waiting_on', 'title', 'priority', 'kind', 'labels',
                  'body', 'project', 'comment.edited', 'comment.deleted', 'link.added',
                  'link.removed', 'attachment.added', 'archived', 'release', 'milestone', 'held', 'relation')),
    old       TEXT,
    new       TEXT,
    ts        TEXT NOT NULL
);
INSERT INTO ticket_history (id, ticket_id, actor_id, field, old, new, ts)
    SELECT id, ticket_id, actor_id, field, old, new, ts FROM ticket_history_bak ORDER BY id;
DROP TABLE ticket_history_bak;
CREATE INDEX idx_history_ticket ON ticket_history(ticket_id, id);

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
                                         'release', 'stalled', 'unblocked')),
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

CREATE TABLE ticket_relations (
    blocker_id TEXT NOT NULL REFERENCES tickets(id),
    blocked_id TEXT NOT NULL REFERENCES tickets(id),
    until      TEXT NOT NULL DEFAULT 'until_review' CHECK (until IN ('until_review')),
    created_by TEXT NOT NULL REFERENCES principals(id),
    created_at TEXT NOT NULL,
    PRIMARY KEY (blocker_id, blocked_id),
    CHECK (blocker_id != blocked_id)
) WITHOUT ROWID;
CREATE INDEX idx_relations_blocked ON ticket_relations(blocked_id);
