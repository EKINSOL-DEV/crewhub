-- CL-314: an agent for an external bot. `external = 1` marks an agent that has no lane and no pane: a bot on another machine that
-- calls the API over HTTPS with its own key. Its deliveries are made as for any agent but postman never claims them (the bot
-- reads them through GET /api/agents/me/queue and acks them with POST /api/deliveries/{id}/seen).
--   * set at creation only: the column cannot change afterwards (trigger), nothing writes it but the owner's POST /api/agents;
--   * an external agent has no lane row, and is never a project's lead (triggers: the backstop of the sentences the routes give).
-- One column with a default; no existing row is touched.
ALTER TABLE agents ADD COLUMN external INTEGER NOT NULL DEFAULT 0 CHECK (external IN (0, 1));

CREATE TRIGGER trg_agent_external_fixed BEFORE UPDATE OF external ON agents
WHEN OLD.external != NEW.external
BEGIN
    SELECT RAISE(ABORT, 'an agent is made external or not at creation and never changed');
END;

CREATE TRIGGER trg_external_agent_no_lane_insert BEFORE INSERT ON agent_lanes
WHEN NEW.agent_id IS NOT NULL AND EXISTS (SELECT 1 FROM agents WHERE principal_id = NEW.agent_id AND external = 1)
BEGIN
    SELECT RAISE(ABORT, 'an external agent has no lane');
END;

CREATE TRIGGER trg_external_agent_no_lane_update BEFORE UPDATE OF agent_id ON agent_lanes
WHEN NEW.agent_id IS NOT NULL AND EXISTS (SELECT 1 FROM agents WHERE principal_id = NEW.agent_id AND external = 1)
BEGIN
    SELECT RAISE(ABORT, 'an external agent has no lane');
END;

CREATE TRIGGER trg_external_agent_not_lead_insert BEFORE INSERT ON projects
WHEN EXISTS (SELECT 1 FROM agents WHERE principal_id = NEW.lead_id AND external = 1)
BEGIN
    SELECT RAISE(ABORT, 'an external agent is never the lead of a project');
END;

CREATE TRIGGER trg_external_agent_not_lead_update BEFORE UPDATE OF lead_id ON projects
WHEN EXISTS (SELECT 1 FROM agents WHERE principal_id = NEW.lead_id AND external = 1)
BEGIN
    SELECT RAISE(ABORT, 'an external agent is never the lead of a project');
END;

-- The lock for a ROLLBACK (the previous build run on this database with CHL_ALLOW_NEWER_SCHEMA=1): code that does not know
-- `external` cannot give an external agent a role, a successor, or an admin-scope key. (Its postman claiming the agent's
-- pending deliveries is not locked by a trigger: a failing claim would loop. The rule is the owner's: DISABLE every external agent
-- before a rollback below schema 64; disabling ends their pending deliveries silently. docs/deploy.md.)
CREATE TRIGGER trg_external_agent_no_role_insert BEFORE INSERT ON agents
WHEN NEW.external = 1 AND (NEW.is_crewhub_lead = 1 OR NEW.is_coordinator = 1 OR NEW.is_operator = 1 OR NEW.is_launcher = 1
                           OR NEW.is_builder_reader = 1)
BEGIN
    SELECT RAISE(ABORT, 'an external agent holds no role');
END;

CREATE TRIGGER trg_external_agent_no_role_update
BEFORE UPDATE OF is_crewhub_lead, is_coordinator, is_operator, is_launcher, is_builder_reader ON agents
WHEN NEW.external = 1 AND (NEW.is_crewhub_lead = 1 OR NEW.is_coordinator = 1 OR NEW.is_operator = 1 OR NEW.is_launcher = 1
                           OR NEW.is_builder_reader = 1)
BEGIN
    SELECT RAISE(ABORT, 'an external agent holds no role');
END;

CREATE TRIGGER trg_external_agent_no_successor_insert BEFORE INSERT ON agents
WHEN NEW.successor_id IS NOT NULL
 AND (NEW.external = 1 OR EXISTS (SELECT 1 FROM agents WHERE principal_id = NEW.successor_id AND external = 1))
BEGIN
    SELECT RAISE(ABORT, 'an external agent is never renamed nor the successor of a rename');
END;

CREATE TRIGGER trg_external_agent_no_successor_update BEFORE UPDATE OF successor_id ON agents
WHEN NEW.successor_id IS NOT NULL
 AND (NEW.external = 1 OR EXISTS (SELECT 1 FROM agents WHERE principal_id = NEW.successor_id AND external = 1))
BEGIN
    SELECT RAISE(ABORT, 'an external agent is never renamed nor the successor of a rename');
END;

CREATE TRIGGER trg_external_agent_no_admin_key BEFORE INSERT ON agent_keys
WHEN NEW.scope = 'admin' AND EXISTS (SELECT 1 FROM agents WHERE principal_id = NEW.agent_id AND external = 1)
BEGIN
    SELECT RAISE(ABORT, 'an external agent has no admin-scope key');
END;
