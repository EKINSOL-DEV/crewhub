-- CL-766: a park is allowed in Planned as well as In progress (a ticket that waits, not worked on, is quieted where it stands).
-- 050's trg_tickets_park_clear cleared a park on any write of `status` other than to In progress: it would clear a Planned park at
-- once. It is made again so that a park ends as it ends in In progress: on ANY change of status (a board move, a comment that reopens
-- or closes, a hand-off, a release), in the same statement. For a park in In progress (the only kind until now) the two conditions are
-- the same: `NEW.status != 'in_progress'` is `NEW.status != OLD.status` when OLD.status is In progress. A write of the same status keeps
-- the park, as before. Only the trigger changes: no table, column or row is touched.
DROP TRIGGER trg_tickets_park_clear;

CREATE TRIGGER trg_tickets_park_clear AFTER UPDATE OF status ON tickets
WHEN NEW.status != OLD.status AND OLD.parked_until IS NOT NULL
BEGIN
    UPDATE tickets SET parked_until = NULL, parked_reason = NULL, parked_by = NULL, parked_at = NULL,
                       parked_kept_at = NULL, parked_kept_for = NULL
    WHERE id = NEW.id;
END;
