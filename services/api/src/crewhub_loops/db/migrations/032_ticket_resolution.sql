-- CL-89: a ticket can be closed as rejected (won't do), next to Done.
--
-- The status stays 'done' (a rejected ticket is closed everywhere a Done one is: it waits on nobody, it is
-- archivable, the open counts and the watchdog skip it). `resolution` says HOW it closed: NULL = done as planned,
-- 'rejected' = a person decided not to do it, with a required short reason. Both columns are set together and
-- cleared together (moving out of Done clears them; the history keeps them). `tickets` is not rebuilt.
--
-- `ticket_history.field` gains 'resolution' (the rows of a reject and of a reopen): rebuilt exactly as 021 did it,
-- through a plain `_bak` copy, ids kept (the history cursor pages by id), the index recreated.
-- `milestone_members_log.history_id` points at it (deferred check).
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
                  'resolution')),
    old       TEXT,
    new       TEXT,
    ts        TEXT NOT NULL
);
INSERT INTO ticket_history (id, ticket_id, actor_id, field, old, new, ts)
    SELECT id, ticket_id, actor_id, field, old, new, ts FROM ticket_history_bak ORDER BY id;
DROP TABLE ticket_history_bak;
CREATE INDEX idx_history_ticket ON ticket_history(ticket_id, id);

ALTER TABLE tickets ADD COLUMN resolution TEXT CHECK (resolution IS NULL OR resolution IN ('rejected'));
-- A column CHECK may read its own row: the reason is there exactly when the resolution is, 1-280 characters.
ALTER TABLE tickets ADD COLUMN resolution_reason TEXT
    CHECK ((resolution IS NULL) = (resolution_reason IS NULL)
           AND (resolution_reason IS NULL OR length(resolution_reason) BETWEEN 1 AND 280));
-- SQLite cannot add a table CHECK on ALTER: two triggers keep "only in Done".
CREATE TRIGGER trg_ticket_resolution_ins BEFORE INSERT ON tickets
WHEN NEW.resolution IS NOT NULL AND NEW.status != 'done'
BEGIN
    SELECT RAISE(ABORT, 'a resolution needs the Done status');
END;
CREATE TRIGGER trg_ticket_resolution_upd BEFORE UPDATE OF status, resolution, resolution_reason ON tickets
WHEN NEW.resolution IS NOT NULL AND NEW.status != 'done'
BEGIN
    SELECT RAISE(ABORT, 'a resolution needs the Done status');
END;
