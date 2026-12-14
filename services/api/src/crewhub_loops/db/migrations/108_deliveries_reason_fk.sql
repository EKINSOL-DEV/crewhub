-- CL-649 step C: the LAST rebuild of deliveries. HOLD for deploy: a table rebuild, backup first, on the coordinator's word, after 107 is live.
-- `reason` was a CHECK list (rebuilt seven times: 006, 010, 012, 021, 027, 033, 087). From here it is a FOREIGN KEY to delivery_reasons
-- (106, the same 13 names): the next reason that needs no new pointer column is ONE add-only INSERT there, never a rebuild.
-- The recipe is 087's (a `_bak` copy with the rowid, DROP, CREATE under the SAME name, INSERT back in rowid order with every rowid, the
-- count and id/rowid check, DROP the copy, the indexes and the trigger made again), in the runner's ONE transaction (db/migrate.py:
-- foreign keys OFF for the batch, `foreign_key_check` by row identity before COMMIT, so a row whose reason is not in delivery_reasons
-- refuses the whole batch):
--   * EVERY ONE of the 23 columns is copied: 087's INSERT listed 21, because report_id, report_comment_id and scheduled_run_id were new
--     there; copying 087's list would drop those three (every report and scheduled delivery would lose its pointer);
--   * trg_tutorial_no_delivery (040, BEFORE INSERT, RAISE(IGNORE)) is made AFTER the copy, as 087 did: if it existed during the copy,
--     the rows of a tutorial project would be silently left out;
--   * NOT renamed and not built under another name: six tables point at deliveries(id) by NAME (comments, notifications, ticket_watch,
--     milestone_handoff_tickets, dm_messages, lane_alerts); no trigger on another table names it;
--   * the four named indexes are made again TEXT FOR TEXT; the two automatic ones (the primary key and UNIQUE (event_seq,
--     recipient_id)) come back with the CREATE TABLE;
--   * nothing else changes: the other CHECKs (state, the one pointer, the four reason/pointer pairs, the report sub-pointer), the
--     columns, their order, types, defaults and the eight other foreign keys are 087's.
CREATE TABLE deliveries_bak AS SELECT rowid AS old_rowid, * FROM deliveries;
DROP TABLE deliveries;

CREATE TABLE deliveries (
    id                 TEXT PRIMARY KEY,
    event_seq          INTEGER NOT NULL REFERENCES events(seq),
    recipient_id       TEXT NOT NULL REFERENCES principals(id),
    ticket_id          TEXT REFERENCES tickets(id),
    comment_id         TEXT REFERENCES comments(id),
    reason             TEXT NOT NULL REFERENCES delivery_reasons(id),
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
    created_at, updated_at, attempted_session, dm_message_id, lane_alert_id, report_id, report_comment_id, scheduled_run_id)
SELECT old_rowid, id, event_seq, recipient_id, ticket_id, comment_id, reason, state, attempts, attempt_id,
    attempt_started_at, lease_until, next_attempt_at, last_error, gman_notified_at, seen_at,
    created_at, updated_at, attempted_session, dm_message_id, lane_alert_id, report_id, report_comment_id, scheduled_run_id
FROM deliveries_bak ORDER BY old_rowid;

-- the row count before = after, and no id lost or moved to another rowid: a difference makes this insert fail and the whole batch rolls back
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
