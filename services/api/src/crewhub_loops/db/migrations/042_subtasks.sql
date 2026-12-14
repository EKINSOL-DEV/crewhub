-- CL-111 S1: subtasks (design: tasks/CL-111-design.md, option B). Add-only: two columns, two indexes, triggers; no rebuild.
--
-- A subtask is a ticket with a parent (`parent_id`), ONE level deep. Its display key is the parent's key and a counter (`CL-111.2`,
-- `sub_number`); its internal `number` is -(parent number * 1000 + sub_number): negative, so it can never collide with a project number
-- (`UNIQUE (project_id, number)`), and a project's `next_number` is not consumed. A subtask lives in its parent's project, carries no
-- milestone (it inherits through the parent) and never changes parent in S1 (promote/demote is a later phase).
--
-- The triggers are the backstop under the domain code (which says 409/400 with a reason, `domain/subtasks.py`), as for the tutorial (040):
--   insert  : the parent exists, has no parent itself, is in the same project, is not archived or Done; the subtask has a sub_number and no milestone
--   update  : parent_id never changes; a ticket of a family never changes project; a subtask never gets a milestone
--   done    : a ticket with an open subtask (not Done and not archived) never becomes Done; a REJECTED subtask is a Done subtask, so it counts as closed;
--             and a subtask of a Done or archived parent never leaves Done (reopen the parent first), so the rule holds from both sides
--   insert  also: the parent is not a release carrier

ALTER TABLE tickets ADD COLUMN parent_id TEXT REFERENCES tickets(id);
ALTER TABLE tickets ADD COLUMN sub_number INTEGER CHECK (sub_number IS NULL OR sub_number BETWEEN 1 AND 999);

CREATE INDEX idx_tickets_parent ON tickets(parent_id, status, position) WHERE parent_id IS NOT NULL;
CREATE UNIQUE INDEX uq_tickets_sub_number ON tickets(parent_id, sub_number) WHERE parent_id IS NOT NULL;

CREATE TRIGGER trg_subtask_insert BEFORE INSERT ON tickets
WHEN NEW.parent_id IS NOT NULL
 AND (NEW.sub_number IS NULL
      OR NEW.milestone_id IS NOT NULL
      OR NOT EXISTS (SELECT 1 FROM tickets p
                     WHERE p.id = NEW.parent_id AND p.parent_id IS NULL AND p.project_id = NEW.project_id
                       AND p.archived_at IS NULL AND p.status != 'done'
                       AND NOT EXISTS (SELECT 1 FROM releases r WHERE r.ticket_id = p.id)))
BEGIN
    SELECT RAISE(ABORT, 'subtask_parent_invalid');
END;

CREATE TRIGGER trg_subtask_parent_fixed BEFORE UPDATE OF parent_id, sub_number ON tickets
WHEN OLD.parent_id IS NOT NEW.parent_id OR OLD.sub_number IS NOT NEW.sub_number
BEGIN
    SELECT RAISE(ABORT, 'subtask_parent_fixed');
END;

CREATE TRIGGER trg_subtask_family_stays BEFORE UPDATE OF project_id ON tickets
WHEN OLD.project_id IS NOT NEW.project_id
 AND (OLD.parent_id IS NOT NULL OR EXISTS (SELECT 1 FROM tickets c WHERE c.parent_id = OLD.id))
BEGIN
    SELECT RAISE(ABORT, 'subtask_family_stays');
END;

CREATE TRIGGER trg_subtask_no_milestone BEFORE UPDATE OF milestone_id ON tickets
WHEN NEW.parent_id IS NOT NULL AND NEW.milestone_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'subtask_milestone');
END;

CREATE TRIGGER trg_subtasks_open_block_done BEFORE UPDATE OF status ON tickets
WHEN NEW.status = 'done' AND OLD.status != 'done'
 AND EXISTS (SELECT 1 FROM tickets c WHERE c.parent_id = OLD.id AND c.status != 'done' AND c.archived_at IS NULL)
BEGIN
    SELECT RAISE(ABORT, 'subtasks_open');
END;

CREATE TRIGGER trg_subtask_stays_done BEFORE UPDATE OF status ON tickets
WHEN NEW.parent_id IS NOT NULL AND OLD.status = 'done' AND NEW.status != 'done'
 AND EXISTS (SELECT 1 FROM tickets p WHERE p.id = NEW.parent_id AND (p.status = 'done' OR p.archived_at IS NOT NULL))
BEGIN
    SELECT RAISE(ABORT, 'subtask_parent_done');
END;
