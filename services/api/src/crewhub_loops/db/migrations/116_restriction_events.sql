-- CL-853 S2: whether a person is restricted (an Intake requester), as a chain of events. ADD-ONLY: one new table with its index and triggers;
-- no old table or column is touched. NOTHING WRITES it at this slice: marking and conversion come with S3. A person is restricted when the
-- newest event of their id is `set`; with no event they are not.
--
-- `seq` is the installation-wide, gap-free order (the report's snapshot input reads the newest `seq`). The table is WITHOUT ROWID with `seq` as
-- its explicit primary key, so it is NOT a rowid alias: the writer gives it, and a BEFORE INSERT trigger refuses any value but max + 1. A
-- second BEFORE INSERT trigger refuses an insert under an existing `seq` (the key), so `INSERT OR REPLACE` cannot rewrite an event. UPDATE and
-- DELETE are refused. A third refuses an event that changes nothing (`set` on a restricted person, `cleared` on one who is not).
--
-- `principal_id` and `recorded_by` are TEXT without a foreign key to `principals` (audit rows keep a name; the domain checks that both exist at
-- each write). `operation_id` is the marking or conversion that spans the project revisions it wrote (`project_access_revisions.operation_id`).

CREATE TABLE restriction_events (
    seq          INTEGER NOT NULL PRIMARY KEY CHECK (typeof(seq) = 'integer' AND seq >= 1),
    principal_id TEXT NOT NULL CHECK (length(principal_id) BETWEEN 1 AND 64),
    event        TEXT NOT NULL CHECK (event IN ('set', 'cleared')),
    operation_id TEXT NOT NULL CHECK (length(operation_id) BETWEEN 1 AND 64 AND operation_id NOT GLOB '*[^A-Za-z0-9_-]*'),
    recorded_by  TEXT NOT NULL CHECK (length(recorded_by) BETWEEN 1 AND 64),
    recorded_at  TEXT NOT NULL
) WITHOUT ROWID;
-- a person's chain, newest last
CREATE INDEX idx_restriction_events_principal ON restriction_events (principal_id, seq);

-- the key: an insert under an existing seq is refused
CREATE TRIGGER trg_restriction_events_ins BEFORE INSERT ON restriction_events
WHEN EXISTS (SELECT 1 FROM restriction_events WHERE seq = NEW.seq)
BEGIN
    SELECT RAISE(ABORT, 'restriction_event_exists');
END;
-- the next seq, and only that one
CREATE TRIGGER trg_restriction_events_next BEFORE INSERT ON restriction_events
WHEN NEW.seq IS NOT (SELECT coalesce(max(seq), 0) + 1 FROM restriction_events)
BEGIN
    SELECT RAISE(ABORT, 'restriction_event_not_next');
END;
-- an event changes the person's state: the first is `set`, then they alternate
CREATE TRIGGER trg_restriction_events_change BEFORE INSERT ON restriction_events
WHEN NEW.event IS (SELECT coalesce((SELECT event FROM restriction_events WHERE principal_id = NEW.principal_id ORDER BY seq DESC LIMIT 1),
                                   'cleared'))
BEGIN
    SELECT RAISE(ABORT, 'restriction_unchanged');
END;
CREATE TRIGGER trg_restriction_events_upd BEFORE UPDATE ON restriction_events
BEGIN
    SELECT RAISE(ABORT, 'restriction_event_fixed');
END;
CREATE TRIGGER trg_restriction_events_del BEFORE DELETE ON restriction_events
BEGIN
    SELECT RAISE(ABORT, 'restriction_event_fixed');
END;
