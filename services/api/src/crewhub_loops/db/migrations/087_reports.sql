-- CL-498 S1: the reports tables, and THE ONE rebuild of `deliveries` for both CL-498 (reports) and CL-497 (scheduled tasks).
-- Back up the database before this migration rebuilds `deliveries`.
--
-- Part 1, add-only (no existing row is touched):
--   * reports, report_comments, report_revisions (append-only by trigger, like ticket_body_revisions in 065),
--   * two nullable columns on attachments (report_id, report_comment_id), the 052 pattern: no rebuild.
-- Part 2, the rebuild of `deliveries` (SQLite cannot widen a CHECK in place), the way 033_lane_watch.sql did it, with the checks of 085:
--   * new nullable pointer columns report_id, report_comment_id and scheduled_run_id. scheduled_run_id has NO foreign key: the table
--     it will point at (CL-497's runs) does not exist yet, and a foreign key cannot be added to a table later without another rebuild.
--     Until CL-497 lands nothing writes it. CL-497 validates the id in its own code (the run exists) before a delivery row is made,
--     and its table must not be deleted from while a delivery points at it. A pointer without a key is the price of ONE rebuild.
--   * new reasons report_comment and scheduled. The CHECK "exactly one pointer" counts ticket_id, dm_message_id, lane_alert_id,
--     report_id and scheduled_run_id. report_comment_id is the sub-pointer of report_id (only with it). Each of the three new-or-old
--     reasons dm, lane, report_comment, scheduled is equal to its pointer being set (the pattern of 027 and 033).
--   * the row count before and after is asserted (a check table refuses the insert on a difference and the WHOLE batch rolls back),
--     and so is "no id is missing after the copy". Rows come back with their rowids, every column of every old row is copied as it is.
--   * every index of deliveries (the four named ones) and the one trigger on it (trg_tutorial_no_delivery, 040) are made again TEXT
--     FOR TEXT in this same transaction: DROP TABLE removes them with the table. The two automatic indexes (the primary key and
--     UNIQUE (event_seq, recipient_id)) come back with the CREATE TABLE.
--   * no trigger on another table names deliveries (read from sqlite_master at version 086), so none is dropped. The six tables with a
--     foreign key to deliveries(id) (comments, dm_messages, lane_alerts, milestone_handoff_tickets, notifications, ticket_watch) refer
--     to it by name: the runner turns foreign_keys off for the batch and checks the foreign keys, by identity, before the COMMIT.
--   * nothing else about deliveries changes: not a column, a default, a state, an index, a trigger.

CREATE TABLE reports (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL REFERENCES projects(id),
    number      INTEGER NOT NULL CHECK (number >= 1),   -- per project, shown as "Report 12": the writer takes MAX(number) + 1 inside its own write transaction
    title       TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
    summary     TEXT NOT NULL CHECK (length(summary) BETWEEN 1 AND 500),
    body_json   TEXT CHECK (body_json IS NULL OR json_valid(body_json)),   -- the rich envelope, optional
    body_text   TEXT NOT NULL DEFAULT '',
    author_id   TEXT NOT NULL REFERENCES principals(id),
    source      TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'agent', 'automation', 'release', 'scheduled')),
    source_ref  TEXT,                                   -- the automation id, release id or scheduled run id: a small text, no key
    version     INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),   -- counts the edits (the revisions hold the previous values)
    created_at  TEXT NOT NULL,
    edited_at   TEXT,
    deleted_at  TEXT,
    archived_at TEXT,
    archive_batch TEXT,
    UNIQUE (project_id, number),
    CHECK (archive_batch IS NULL OR archived_at IS NOT NULL)
);
CREATE INDEX idx_reports_project ON reports(project_id, created_at);
CREATE INDEX idx_reports_feed ON reports(created_at) WHERE deleted_at IS NULL AND archived_at IS NULL;
-- one report per release, so a retried release step cannot write it twice
CREATE UNIQUE INDEX idx_reports_release_once ON reports(source_ref) WHERE source = 'release' AND source_ref IS NOT NULL;

CREATE TABLE report_comments (
    id         TEXT PRIMARY KEY,
    report_id  TEXT NOT NULL REFERENCES reports(id),
    parent_id  TEXT REFERENCES report_comments(id),
    root_id    TEXT REFERENCES report_comments(id),
    author_id  TEXT NOT NULL REFERENCES principals(id),
    body_json  TEXT NOT NULL CHECK (json_valid(body_json)),
    body_text  TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    edited_at  TEXT,
    deleted_at TEXT
);
CREATE INDEX idx_report_comments_report ON report_comments(report_id, created_at);

-- the PREVIOUS title, summary and body of a report, one row per real edit, written by the one edit function in its own transaction
CREATE TABLE report_revisions (
    id        INTEGER PRIMARY KEY,
    report_id TEXT NOT NULL REFERENCES reports(id),
    version   INTEGER NOT NULL,                         -- the report version these values had before the change
    actor_id  TEXT NOT NULL REFERENCES principals(id),  -- who changed them
    ts        TEXT NOT NULL,
    title     TEXT NOT NULL,
    summary   TEXT NOT NULL,
    body_json TEXT,
    body_text TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_report_revisions_report ON report_revisions(report_id, id);
CREATE TRIGGER trg_report_revisions_no_update BEFORE UPDATE ON report_revisions
BEGIN
    SELECT RAISE(ABORT, 'report_revisions_append_only');
END;
CREATE TRIGGER trg_report_revisions_no_delete BEFORE DELETE ON report_revisions
BEGIN
    SELECT RAISE(ABORT, 'report_revisions_append_only');
END;

ALTER TABLE attachments ADD COLUMN report_id TEXT REFERENCES reports(id);
ALTER TABLE attachments ADD COLUMN report_comment_id TEXT REFERENCES report_comments(id);
CREATE INDEX idx_attachments_report ON attachments(report_id) WHERE report_id IS NOT NULL;
CREATE INDEX idx_attachments_report_comment ON attachments(report_comment_id) WHERE report_comment_id IS NOT NULL;
-- One home only: a report's attachment is not a ticket's, a ticket comment's or a chat message's.
CREATE TRIGGER trg_attachments_report_home_ins BEFORE INSERT ON attachments
WHEN (NEW.report_id IS NOT NULL OR NEW.report_comment_id IS NOT NULL)
 AND (NEW.ticket_id IS NOT NULL OR NEW.comment_id IS NOT NULL OR NEW.dm_message_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'an attachment is on a report or on a ticket, not both');
END;
CREATE TRIGGER trg_attachments_report_home_upd BEFORE UPDATE OF report_id, report_comment_id, ticket_id, comment_id, dm_message_id ON attachments
WHEN (NEW.report_id IS NOT NULL OR NEW.report_comment_id IS NOT NULL)
 AND (NEW.ticket_id IS NOT NULL OR NEW.comment_id IS NOT NULL OR NEW.dm_message_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'an attachment is on a report or on a ticket, not both');
END;

-- Part 2: deliveries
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
                                         'release', 'stalled', 'unblocked', 'dm', 'lane', 'report_comment', 'scheduled')),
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
    report_id          TEXT REFERENCES reports(id),
    report_comment_id  TEXT REFERENCES report_comments(id),
    scheduled_run_id   TEXT,
    CHECK ((ticket_id IS NOT NULL) + (dm_message_id IS NOT NULL) + (lane_alert_id IS NOT NULL)
           + (report_id IS NOT NULL) + (scheduled_run_id IS NOT NULL) = 1),
    CHECK ((reason = 'dm') = (dm_message_id IS NOT NULL)),
    CHECK ((reason = 'lane') = (lane_alert_id IS NOT NULL)),
    CHECK ((reason = 'report_comment') = (report_id IS NOT NULL)),
    CHECK ((reason = 'scheduled') = (scheduled_run_id IS NOT NULL)),
    CHECK (report_comment_id IS NULL OR report_id IS NOT NULL),
    UNIQUE (event_seq, recipient_id)
);

INSERT INTO deliveries (rowid, id, event_seq, recipient_id, ticket_id, comment_id, reason, state, attempts, attempt_id,
    attempt_started_at, lease_until, next_attempt_at, last_error, gman_notified_at, seen_at,
    created_at, updated_at, attempted_session, dm_message_id, lane_alert_id)
SELECT old_rowid, id, event_seq, recipient_id, ticket_id, comment_id, reason, state, attempts, attempt_id,
    attempt_started_at, lease_until, next_attempt_at, last_error, gman_notified_at, seen_at,
    created_at, updated_at, attempted_session, dm_message_id, lane_alert_id
FROM deliveries_bak ORDER BY old_rowid;

-- the row count before = after, and no id lost: a difference makes this insert fail and the whole batch rolls back
CREATE TABLE deliveries_rebuild_check (same_count INTEGER NOT NULL CHECK (same_count = 1));
INSERT INTO deliveries_rebuild_check
    SELECT (SELECT count(*) FROM deliveries_bak) = (SELECT count(*) FROM deliveries)
       AND NOT EXISTS (SELECT 1 FROM deliveries_bak b WHERE NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.id = b.id AND d.rowid = b.old_rowid));
DROP TABLE deliveries_rebuild_check;

DROP TABLE deliveries_bak;
CREATE INDEX idx_deliveries_due ON deliveries(state, next_attempt_at);
CREATE INDEX idx_deliveries_recipient ON deliveries(recipient_id, state);
CREATE INDEX idx_deliveries_stalled ON deliveries(created_at, recipient_id, state) WHERE reason = 'stalled';
CREATE UNIQUE INDEX idx_deliveries_lane_alert ON deliveries(lane_alert_id) WHERE lane_alert_id IS NOT NULL;
CREATE TRIGGER trg_tutorial_no_delivery BEFORE INSERT ON deliveries
WHEN (NEW.ticket_id IS NOT NULL
      AND EXISTS (SELECT 1 FROM tickets t JOIN projects p ON p.id = t.project_id
                  WHERE t.id = NEW.ticket_id AND p.tutorial_run_id IS NOT NULL))
  OR (NEW.lane_alert_id IS NOT NULL
      AND EXISTS (SELECT 1 FROM lane_alerts la JOIN tickets t ON t.id = la.ticket_id
                  JOIN projects p ON p.id = t.project_id
                  WHERE la.id = NEW.lane_alert_id AND p.tutorial_run_id IS NOT NULL))
BEGIN
    SELECT RAISE(IGNORE);
END;
