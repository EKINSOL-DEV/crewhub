-- CL-120: a shared read-only key for the builders (cl-dev-N). Its authority is a flag on ONE existing agent, not a name and not a new role
-- (CL-109 precedent; `agents.role` and `agent_keys.scope` carry CHECKs, so a new role or scope would be a table rebuild): `is_builder_reader`.
-- It is set by the SEED only (`config/agents.yaml`, `builder_read: true`; `crewhub-seed --import-missing`): no API route sets it. It may sit only
-- on a `probe` agent that has no other authority, and it can never be added to an agent that has it. Add-only (one column, two triggers).
ALTER TABLE agents ADD COLUMN is_builder_reader INTEGER NOT NULL DEFAULT 0 CHECK (is_builder_reader IN (0, 1));

-- ONE principal, held by the database itself (a seed that is run again with another name cannot add a second):
CREATE UNIQUE INDEX idx_one_builder_reader ON agents(is_builder_reader) WHERE is_builder_reader = 1;

CREATE TRIGGER trg_builder_reader_insert BEFORE INSERT ON agents
WHEN NEW.is_builder_reader = 1 AND (NEW.role != 'probe' OR NEW.is_operator = 1 OR NEW.is_launcher = 1
     OR NEW.is_crewhub_lead = 1 OR NEW.is_coordinator = 1)
BEGIN
    SELECT RAISE(ABORT, 'a builder reader is a probe agent with no other authority');
END;

CREATE TRIGGER trg_builder_reader_update
BEFORE UPDATE OF is_builder_reader, role, is_operator, is_launcher, is_crewhub_lead, is_coordinator ON agents
WHEN NEW.is_builder_reader = 1 AND (NEW.role != 'probe' OR NEW.is_operator = 1 OR NEW.is_launcher = 1
     OR NEW.is_crewhub_lead = 1 OR NEW.is_coordinator = 1)
BEGIN
    SELECT RAISE(ABORT, 'a builder reader is a probe agent with no other authority');
END;
