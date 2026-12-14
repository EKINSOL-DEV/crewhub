-- CL-373 part (b): the tick boxes. An automation's `add_checklist` action puts ONE list on a ticket, once per (rule, ticket); a person ticks and unticks its lines.
-- CREATE only: two new tables, no row of any other table touched, no rebuild. The list itself is IMMUTABLE once made: the triggers below refuse any change of a
-- checklist row, and of an item's position, text or list, and any delete; the only thing that ever changes is an item's tick (done, done_by, done_at).
-- The ticket's own text is never edited by a rule: the list lives beside it.
CREATE TABLE ticket_checklists (
    id            TEXT PRIMARY KEY,
    ticket_id     TEXT NOT NULL REFERENCES tickets(id),
    automation_id TEXT NOT NULL REFERENCES automations(id),
    title         TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 80),
    created_at    TEXT NOT NULL,
    UNIQUE (ticket_id, automation_id)
);
CREATE INDEX idx_ticket_checklists_automation ON ticket_checklists(automation_id);

CREATE TABLE ticket_checklist_items (
    id           TEXT PRIMARY KEY,
    checklist_id TEXT NOT NULL REFERENCES ticket_checklists(id),
    position     INTEGER NOT NULL CHECK (position BETWEEN 0 AND 7),
    text         TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 120),
    done         INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1)),
    done_by      TEXT REFERENCES principals(id),
    done_at      TEXT,
    UNIQUE (checklist_id, position),
    CHECK ((done = 1) = (done_by IS NOT NULL AND done_at IS NOT NULL)),
    CHECK (done = 1 OR (done_by IS NULL AND done_at IS NULL))
);

CREATE TRIGGER ticket_checklists_fixed_update BEFORE UPDATE ON ticket_checklists
BEGIN
    SELECT RAISE(ABORT, 'checklist_fixed');
END;
CREATE TRIGGER ticket_checklists_fixed_delete BEFORE DELETE ON ticket_checklists
BEGIN
    SELECT RAISE(ABORT, 'checklist_fixed');
END;
CREATE TRIGGER ticket_checklist_items_fixed_update BEFORE UPDATE OF id, checklist_id, position, text ON ticket_checklist_items
BEGIN
    SELECT RAISE(ABORT, 'checklist_fixed');
END;
CREATE TRIGGER ticket_checklist_items_fixed_delete BEFORE DELETE ON ticket_checklist_items
BEGIN
    SELECT RAISE(ABORT, 'checklist_fixed');
END;
