-- CL-21 R1: archive. `ticket_history.field` gains 'archived' and 'release'. SQLite cannot alter a CHECK, so the
-- table is rebuilt: new table, rows copied with their ids (the history cursor pages by id), old table dropped,
-- new one renamed, index recreated. No table has a foreign key that points at ticket_history.
CREATE TABLE ticket_history_new (
    id        INTEGER PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES tickets(id),
    actor_id  TEXT NOT NULL REFERENCES principals(id),
    field     TEXT NOT NULL CHECK (field IN (
                  'status', 'assignee', 'waiting_on', 'title', 'priority', 'kind', 'labels',
                  'body', 'project', 'comment.edited', 'comment.deleted', 'link.added',
                  'link.removed', 'attachment.added', 'archived', 'release')),
    old       TEXT,
    new       TEXT,
    ts        TEXT NOT NULL
);

INSERT INTO ticket_history_new (id, ticket_id, actor_id, field, old, new, ts)
    SELECT id, ticket_id, actor_id, field, old, new, ts FROM ticket_history;

DROP TABLE ticket_history;
ALTER TABLE ticket_history_new RENAME TO ticket_history;
CREATE INDEX idx_history_ticket ON ticket_history(ticket_id, id);
