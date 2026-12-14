-- AG8a (CL-63): the old name of a renamed agent (a disabled agent with a successor) is an alias. No open work may
-- name it: a ticket, a milestone, a hand-off, a draft release, a project lead or a membership. The rule lives here,
-- in the database, so no path (a reopen, a release publication, a hand-off withdrawal, a script) can restore work to
-- an alias. The API maps the abort `agent_renamed` to 409 `agent_renamed`; the Python checks stay as the friendly
-- fast path that names the successor. The migration's own cutover moves the work first and makes the predecessor an
-- alias last, and its rollback undoes that order, so both pass.
CREATE TRIGGER trg_alias_tickets_ins BEFORE INSERT ON tickets
WHEN NEW.status != 'done' AND NEW.archived_at IS NULL
 AND (EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.assignee_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
   OR EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.waiting_on_id AND a.disabled = 1 AND a.successor_id IS NOT NULL))
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_tickets_upd BEFORE UPDATE OF assignee_id, waiting_on_id, status, archived_at ON tickets
WHEN NEW.status != 'done' AND NEW.archived_at IS NULL
 AND (EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.assignee_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
   OR EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.waiting_on_id AND a.disabled = 1 AND a.successor_id IS NOT NULL))
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_milestones_ins BEFORE INSERT ON milestones
WHEN NEW.state IN ('planned', 'active')
 AND EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.owner_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_milestones_upd BEFORE UPDATE OF owner_id, state ON milestones
WHEN NEW.state IN ('planned', 'active')
 AND EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.owner_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_handoffs_ins BEFORE INSERT ON milestone_handoffs
WHEN NEW.withdrawn_at IS NULL
 AND EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_handoffs_upd BEFORE UPDATE OF recipient_id, withdrawn_at ON milestone_handoffs
WHEN NEW.withdrawn_at IS NULL
 AND EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_releases_ins BEFORE INSERT ON releases
WHEN NEW.state = 'draft' AND NEW.deleted_at IS NULL
 AND EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.requested_lead_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_releases_upd BEFORE UPDATE OF requested_lead_id, state, deleted_at ON releases
WHEN NEW.state = 'draft' AND NEW.deleted_at IS NULL
 AND EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.requested_lead_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_projects_ins BEFORE INSERT ON projects
WHEN EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.lead_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_projects_upd BEFORE UPDATE OF lead_id ON projects
WHEN EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.lead_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_members_ins BEFORE INSERT ON agent_projects
WHEN EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.agent_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_members_upd BEFORE UPDATE OF agent_id ON agent_projects
WHEN EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.agent_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;

-- Round 4: the rest of the class. Every column that names an agent is covered by a trigger here or is history
-- (kept on purpose): the schema-walk test in tests/test_identity_migration.py fails on a new column that is neither.
CREATE TRIGGER trg_alias_notifications_ins BEFORE INSERT ON notifications
WHEN NEW.sent_at IS NULL AND NEW.claimed_at IS NULL
 AND EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_notifications_upd BEFORE UPDATE OF recipient_id ON notifications
WHEN NEW.sent_at IS NULL AND NEW.claimed_at IS NULL
 AND EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_watch_ins BEFORE INSERT ON ticket_watch
WHEN EXISTS (SELECT 1 FROM tickets t WHERE t.id = NEW.ticket_id AND t.status != 'done' AND t.archived_at IS NULL)
 AND (EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.delivery_recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
   OR EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.observed_assignee AND a.disabled = 1 AND a.successor_id IS NOT NULL))
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_watch_upd BEFORE UPDATE OF delivery_recipient_id, observed_assignee ON ticket_watch
WHEN EXISTS (SELECT 1 FROM tickets t WHERE t.id = NEW.ticket_id AND t.status != 'done' AND t.archived_at IS NULL)
 AND (EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.delivery_recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
   OR EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.observed_assignee AND a.disabled = 1 AND a.successor_id IS NOT NULL))
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_saved_ins BEFORE INSERT ON milestone_handoff_tickets
WHEN EXISTS (SELECT 1 FROM milestone_handoffs h WHERE h.id = NEW.handoff_id AND h.withdrawn_at IS NULL)
 AND EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.assignee_before AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_saved_upd BEFORE UPDATE OF assignee_before ON milestone_handoff_tickets
WHEN EXISTS (SELECT 1 FROM milestone_handoffs h WHERE h.id = NEW.handoff_id AND h.withdrawn_at IS NULL)
 AND EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.assignee_before AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_threads_ins BEFORE INSERT ON dm_threads
WHEN EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.agent_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_threads_upd BEFORE UPDATE OF agent_id ON dm_threads
WHEN EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.agent_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_lanes_ins BEFORE INSERT ON agent_lanes
WHEN EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.agent_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_lanes_upd BEFORE UPDATE OF agent_id ON agent_lanes
WHEN EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.agent_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_keys_ins BEFORE INSERT ON agent_keys
WHEN EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.agent_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_rights_ins BEFORE INSERT ON agent_rights
WHEN EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.agent_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
