-- CL-159: a ticket can be "parked until <time>" with a required reason (the stalled check stays silent until then).
--
-- 1. `ticket_history.field` gains 'parked' (old/new = {until, reason, by} or NULL) and 'park_kept' (a park that outlived a change of
--    assignee: old/new = the previous and the new assignee id). Rebuilt exactly as 045 did it (plain `_bak` copy, ids kept, index
--    recreated, `milestone_members_log.history_id` points at the table: deferred check).
-- 2. `tickets` gains the park: until, reason, who, when; and, once the assignee changed under it, when and for whom it was kept.
--    "Parked" is `parked_until > now`; an expired park stays on the row as the last fact until it is cleared (a move out of In
--    progress, an unpark, a new park). The four fields are all set or all null (a trigger: ADD COLUMN cannot carry a table CHECK).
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
                  'link.removed', 'attachment.added', 'archived', 'release', 'milestone', 'held', 'relation',
                  'resolution', 'subtask', 'parked', 'park_kept')),
    old       TEXT,
    new       TEXT,
    ts        TEXT NOT NULL
);
INSERT INTO ticket_history (id, ticket_id, actor_id, field, old, new, ts)
    SELECT id, ticket_id, actor_id, field, old, new, ts FROM ticket_history_bak ORDER BY id;
DROP TABLE ticket_history_bak;
CREATE INDEX idx_history_ticket ON ticket_history(ticket_id, id);

ALTER TABLE tickets ADD COLUMN parked_until TEXT;
ALTER TABLE tickets ADD COLUMN parked_reason TEXT CHECK (parked_reason IS NULL OR length(parked_reason) BETWEEN 3 AND 300);
ALTER TABLE tickets ADD COLUMN parked_by TEXT REFERENCES principals(id);
ALTER TABLE tickets ADD COLUMN parked_at TEXT;
ALTER TABLE tickets ADD COLUMN parked_kept_at TEXT;
ALTER TABLE tickets ADD COLUMN parked_kept_for TEXT REFERENCES principals(id);
CREATE INDEX idx_tickets_parked ON tickets(parked_until) WHERE parked_until IS NOT NULL;

CREATE TRIGGER trg_tickets_park_whole BEFORE UPDATE OF parked_until, parked_reason, parked_by, parked_at ON tickets
WHEN (NEW.parked_until IS NULL) != (NEW.parked_reason IS NULL)
  OR (NEW.parked_until IS NULL) != (NEW.parked_by IS NULL)
  OR (NEW.parked_until IS NULL) != (NEW.parked_at IS NULL)
BEGIN
    SELECT RAISE(ABORT, 'park_incomplete');
END;

-- A park is about work in progress: whichever path moves the ticket out of In progress (a board move, a comment that reopens or closes,
-- a hand-off, a release) clears it, in the same statement.
CREATE TRIGGER trg_tickets_park_clear AFTER UPDATE OF status ON tickets
WHEN NEW.status != 'in_progress' AND OLD.parked_until IS NOT NULL
BEGIN
    UPDATE tickets SET parked_until = NULL, parked_reason = NULL, parked_by = NULL, parked_at = NULL,
                       parked_kept_at = NULL, parked_kept_for = NULL
    WHERE id = NEW.id;
END;

-- A park is somebody ELSE's word about the work: when the ticket goes to the one who parked it (it unassigned itself, parked, and
-- took the ticket back by a comment, a hand-off, a release, a direct write...), the park goes with it, in the same statement. Every
-- writer of `assignee_id` passes this trigger, so no path keeps or renews a park for its own assignee. The history row is the
-- trigger's (the actor of a bare write is not known to it: the parker, whose park it was, stands in); the application adds the audit
-- entry where it can (`ticket.unpark`, outcome `reassigned_to_parker`).
CREATE TRIGGER trg_tickets_park_to_parker AFTER UPDATE OF assignee_id ON tickets
WHEN NEW.parked_until IS NOT NULL AND NEW.parked_by IS NOT NULL AND NEW.assignee_id = NEW.parked_by
BEGIN
    INSERT INTO ticket_history (ticket_id, actor_id, field, old, new, ts)
    VALUES (NEW.id, NEW.parked_by, 'parked',
            json_object('until', NEW.parked_until, 'reason', NEW.parked_reason, 'by', NEW.parked_by), NULL,
            strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
    UPDATE tickets SET parked_until = NULL, parked_reason = NULL, parked_by = NULL, parked_at = NULL,
                       parked_kept_at = NULL, parked_kept_for = NULL
    WHERE id = NEW.id;
END;
