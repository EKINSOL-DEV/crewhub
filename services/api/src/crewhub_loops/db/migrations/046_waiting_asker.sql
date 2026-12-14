-- CL-134: who asked a person. `waiting_asker_id` is the agent that put the ticket's current wait on a person (a question card, a
-- `@person VRAAG` comment line, or an allowed agent's `ticket wait --on PERSON`); only it, the project lead, an operator, an admin or the
-- person asked may take that wait back. NULL: nobody is on record (a wait made by a person, at creation, or before this column).
-- Add-only (one column and one trigger). The trigger clears the asker whenever waiting_on_id changes and the same UPDATE did not set a new
-- asker, so no other writer (a person's PATCH, a reply, Done, a restore) can leave a stale asker on a different wait; the ask writes the
-- wait and then the asker in two statements.
ALTER TABLE tickets ADD COLUMN waiting_asker_id TEXT REFERENCES principals(id);
CREATE TRIGGER trg_ticket_waiting_asker_clear AFTER UPDATE OF waiting_on_id ON tickets
WHEN NEW.waiting_asker_id IS NOT NULL AND NEW.waiting_on_id IS NOT OLD.waiting_on_id
    AND NEW.waiting_asker_id IS OLD.waiting_asker_id
BEGIN
    UPDATE tickets SET waiting_asker_id = NULL WHERE id = NEW.id;
END;
