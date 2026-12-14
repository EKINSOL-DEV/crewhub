-- CL-649 step B: the LAST rebuild of ticket_history. HOLD for deploy: a table rebuild, backup first, on the coordinator's word.
-- `field` was a CHECK list (050, rebuilt for it six times: 009, 018, 021, 032, 045, 050). From here it is a FOREIGN KEY to
-- ticket_history_fields (106, the same 23 names): the next history field is ONE add-only INSERT there, never a rebuild.
-- The recipe is 050's (a plain `_bak` copy with an explicit column list, DROP, CREATE under the SAME name, INSERT back with every id in
-- id order, DROP the copy), with the row check of 087, in the runner's ONE transaction (db/migrate.py: foreign keys OFF for the batch,
-- `foreign_key_check` by row identity before COMMIT, so a row whose field is not in ticket_history_fields refuses the whole batch):
--   * NOT renamed first and not built under another name: milestone_members_log.history_id (018) points at ticket_history by NAME,
--     and the trigger trg_tickets_park_to_parker on tickets (050) INSERTs into it by name; both stay valid because the table comes
--     back under the same name, and a rename would rewrite them (075's note);
--   * every id is kept (milestone_members_log points at it), and every column of every row is copied as it is;
--   * the row count before and after and "no id lost" are asserted: a difference makes the check table refuse its insert and the
--     WHOLE batch rolls back;
--   * ALL THREE indexes are made again TEXT FOR TEXT (DROP TABLE removes them): idx_history_ticket (050) AND the two partial
--     indexes of 081, idx_history_quiet and idx_history_link_added, which 050 never knew. No trigger is ON ticket_history.
--   * nothing else changes: the columns, their order, types, NOT NULL and the two other foreign keys are 050's.
CREATE TABLE ticket_history_bak AS SELECT id, ticket_id, actor_id, field, old, new, ts FROM ticket_history;
DROP TABLE ticket_history;

CREATE TABLE ticket_history (
    id        INTEGER PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES tickets(id),
    actor_id  TEXT NOT NULL REFERENCES principals(id),
    field     TEXT NOT NULL REFERENCES ticket_history_fields(id),
    old       TEXT,
    new       TEXT,
    ts        TEXT NOT NULL
);
INSERT INTO ticket_history (id, ticket_id, actor_id, field, old, new, ts)
    SELECT id, ticket_id, actor_id, field, old, new, ts FROM ticket_history_bak ORDER BY id;

CREATE TABLE ticket_history_rebuild_check (same_count INTEGER NOT NULL CHECK (same_count = 1));
INSERT INTO ticket_history_rebuild_check
    SELECT (SELECT count(*) FROM ticket_history_bak) = (SELECT count(*) FROM ticket_history)
       AND NOT EXISTS (SELECT 1 FROM ticket_history_bak b WHERE NOT EXISTS (SELECT 1 FROM ticket_history h WHERE h.id = b.id));
DROP TABLE ticket_history_rebuild_check;

DROP TABLE ticket_history_bak;
CREATE INDEX idx_history_ticket ON ticket_history(ticket_id, id);
CREATE INDEX idx_history_quiet ON ticket_history(ticket_id, id)
    WHERE field IN ('status', 'assignee', 'waiting_on', 'body', 'title') AND actor_id <> 'system';
CREATE INDEX idx_history_link_added ON ticket_history(ticket_id, id) WHERE field = 'link.added';
