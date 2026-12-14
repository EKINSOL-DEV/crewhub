-- CL-94 (K2a of the lane-wake plan): what the lane-watch probe observes, the alerts decided from it,
-- and a third delivery subject (reason 'lane'). No screen text is stored anywhere here.
-- All statements run in the migration runner's BEGIN IMMEDIATE transaction; the rebuild of
-- `deliveries` follows 027 (deferred foreign keys, rowids kept, every index recreated).
PRAGMA defer_foreign_keys = ON;

-- The host label a probe key reports for (bound by its first accepted batch, then fixed).
ALTER TABLE agents ADD COLUMN host_label TEXT;

-- The latest observation per lane; `lane_key` = one row per (host, session, name).
CREATE TABLE lane_observations (
    host               TEXT NOT NULL,
    session            TEXT NOT NULL,
    name               TEXT NOT NULL,
    pane               TEXT NOT NULL,
    agent_session      TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL CHECK (status IN ('working', 'idle', 'done', 'blocked', 'unknown', 'gone')),
    state_class        TEXT NOT NULL CHECK (state_class IN ('working', 'blocked', 'quiet', 'unknown', 'gone')),
    episode_seq        INTEGER NOT NULL,
    class_obs          INTEGER NOT NULL DEFAULT 1,
    seq                INTEGER NOT NULL,
    seq_gap            INTEGER NOT NULL DEFAULT 0,
    observed_at        TEXT NOT NULL,
    received_at        TEXT NOT NULL,
    status_since       TEXT NOT NULL,
    appeared_at        TEXT NOT NULL,
    hold_until         TEXT,
    hold_reason        TEXT CHECK (hold_reason IN ('startup', 'compact')),
    jobs_state         TEXT NOT NULL CHECK (jobs_state IN ('known_zero', 'positive', 'unknown')),
    jobs_count         INTEGER,
    jobs_observed_at   TEXT,
    parser_version     TEXT,
    gate_waiting       INTEGER NOT NULL DEFAULT 0 CHECK (gate_waiting IN (0, 1)),
    gate_match         TEXT NOT NULL DEFAULT 'none' CHECK (gate_match IN ('pid', 'label', 'none')),
    signal_kind        TEXT CHECK (signal_kind IN ('dialog', 'question', 'capacity', 'model_switch', 'error')),
    signal_rule        TEXT,
    signal_observed_at TEXT,
    signal_obs         INTEGER NOT NULL DEFAULT 0,
    signal_gen         INTEGER NOT NULL DEFAULT 0,
    context_line       TEXT,
    PRIMARY KEY (host, session, name)
) WITHOUT ROWID;

-- The newest accepted sweep per (host, session): a batch at or below it is refused (stale).
CREATE TABLE lane_watch_sessions (
    host     TEXT NOT NULL,
    session  TEXT NOT NULL,
    sweep_at TEXT NOT NULL,
    PRIMARY KEY (host, session)
) WITHOUT ROWID;

CREATE TABLE lane_alerts (
    id                TEXT PRIMARY KEY,
    display_seq       INTEGER NOT NULL UNIQUE,
    host              TEXT NOT NULL,
    session           TEXT NOT NULL,
    name              TEXT NOT NULL,
    pane              TEXT NOT NULL,
    agent_session     TEXT NOT NULL,
    episode_seq       INTEGER NOT NULL,
    generation        INTEGER NOT NULL DEFAULT 0,
    kind              TEXT NOT NULL CHECK (kind IN ('blocked', 'capacity', 'model_switch', 'question', 'error',
                                                    'quiet', 'blocked_reminder')),
    category          TEXT NOT NULL,
    state             TEXT NOT NULL CHECK (state IN ('open', 'delivered', 'resolved', 'suppressed')),
    suppressed_reason TEXT CHECK (suppressed_reason IN ('background', 'gate_waiting', 'jobs_unknown', 'acked',
                                  'quieted', 'cap', 'lane_cap', 'startup', 'compact', 'no_recipient',
                                  'mode_observe', 'not_nudge_lead')),
    resolution        TEXT CHECK (resolution IN ('working', 'gone', 'restarted', 'changed')),
    lead_id           TEXT REFERENCES principals(id),
    ticket_id         TEXT REFERENCES tickets(id),
    ticket_basis      TEXT NOT NULL CHECK (ticket_basis IN ('validated', 'inferred', 'none')),
    evidence          TEXT NOT NULL CHECK (json_valid(evidence)),
    opened_at         TEXT NOT NULL,
    delivered_at      TEXT,
    resolved_at       TEXT,
    delivery_id       TEXT REFERENCES deliveries(id),
    CHECK ((state = 'suppressed') = (suppressed_reason IS NOT NULL))
);
CREATE UNIQUE INDEX idx_lane_alerts_episode
    ON lane_alerts(host, session, name, pane, agent_session, episode_seq, generation, kind);
CREATE INDEX idx_lane_alerts_lead ON lane_alerts(lead_id, display_seq);
CREATE INDEX idx_lane_alerts_lane ON lane_alerts(host, session, name, opened_at);

CREATE TABLE lane_marks (
    host          TEXT NOT NULL,
    session       TEXT NOT NULL,
    name          TEXT NOT NULL,
    agent_session TEXT NOT NULL,
    episode_seq   INTEGER,
    kind          TEXT NOT NULL CHECK (kind IN ('ack', 'quiet')),
    until         TEXT,
    by_id         TEXT NOT NULL REFERENCES principals(id),
    created_at    TEXT NOT NULL
);
CREATE INDEX idx_lane_marks_lane ON lane_marks(host, session, name, kind);

CREATE TABLE lane_watch_health (
    host          TEXT PRIMARY KEY,
    last_sweep_at TEXT NOT NULL,
    received_at   TEXT NOT NULL,
    sweep_ms      INTEGER NOT NULL DEFAULT 0,
    sessions      TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(sessions)),
    skipped_reads INTEGER NOT NULL DEFAULT 0,
    spool_rows    INTEGER NOT NULL DEFAULT 0,
    overflow      INTEGER NOT NULL DEFAULT 0 CHECK (overflow IN (0, 1)),
    stale_rejected INTEGER NOT NULL DEFAULT 0,
    notified_at   TEXT
) WITHOUT ROWID;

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
                                         'release', 'stalled', 'unblocked', 'dm', 'lane')),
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
    lane_alert_id      TEXT REFERENCES lane_alerts(id),
    CHECK ((ticket_id IS NOT NULL) + (dm_message_id IS NOT NULL) + (lane_alert_id IS NOT NULL) = 1),
    CHECK ((reason = 'dm') = (dm_message_id IS NOT NULL)),
    CHECK ((reason = 'lane') = (lane_alert_id IS NOT NULL)),
    UNIQUE (event_seq, recipient_id)
);

INSERT INTO deliveries (rowid, id, event_seq, recipient_id, ticket_id, comment_id, reason, state, attempts, attempt_id,
    attempt_started_at, lease_until, next_attempt_at, last_error, gman_notified_at, seen_at,
    created_at, updated_at, attempted_session, dm_message_id)
SELECT old_rowid, id, event_seq, recipient_id, ticket_id, comment_id, reason, state, attempts, attempt_id,
    attempt_started_at, lease_until, next_attempt_at, last_error, gman_notified_at, seen_at,
    created_at, updated_at, attempted_session, dm_message_id
FROM deliveries_bak ORDER BY old_rowid;

DROP TABLE deliveries_bak;
CREATE INDEX idx_deliveries_due ON deliveries(state, next_attempt_at);
CREATE INDEX idx_deliveries_recipient ON deliveries(recipient_id, state);
CREATE INDEX idx_deliveries_stalled ON deliveries(created_at, recipient_id, state) WHERE reason = 'stalled';
CREATE UNIQUE INDEX idx_deliveries_lane_alert ON deliveries(lane_alert_id) WHERE lane_alert_id IS NOT NULL;
