-- CL-123: a subtask that is created, assigned or moved leaves a history row on its PARENT (CL-111 S2 only emitted an event).
--
-- `ticket_history.field` gains 'subtask' (old/new are JSON: the subtask key plus title, assignee id or status). One value, not
-- three, so a later kind of subtask change needs no new rebuild. Rebuilt exactly as 032 did it, through a plain `_bak` copy,
-- ids kept (the history cursor pages by id), the index recreated. `milestone_members_log.history_id` points at the table
-- (deferred check). No triggers exist on the table. Runs in the migrate batch, after the drain check.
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
                  'resolution', 'subtask')),
    old       TEXT,
    new       TEXT,
    ts        TEXT NOT NULL
);
INSERT INTO ticket_history (id, ticket_id, actor_id, field, old, new, ts)
    SELECT id, ticket_id, actor_id, field, old, new, ts FROM ticket_history_bak ORDER BY id;
DROP TABLE ticket_history_bak;
CREATE INDEX idx_history_ticket ON ticket_history(ticket_id, id);
