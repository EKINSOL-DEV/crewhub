-- CL-43 O6a: the coordinator and the operators are ROLES on an agent, not names in the code.
-- Add-only (two ALTER ... ADD COLUMN, one partial unique index, one seed UPDATE; no table rebuild),
-- safe in the migration runner's drain-checked BEGIN IMMEDIATE batch.
--   is_coordinator: At most one agent can hold this role. The coordinator receives
--                   system alerts and quick asks in the Inbox.
--   is_operator:    Any number of agents can hold the operator role.
ALTER TABLE agents ADD COLUMN is_coordinator INTEGER NOT NULL DEFAULT 0 CHECK (is_coordinator IN (0, 1));
ALTER TABLE agents ADD COLUMN is_operator INTEGER NOT NULL DEFAULT 0 CHECK (is_operator IN (0, 1));
CREATE UNIQUE INDEX uq_agents_coordinator ON agents(is_coordinator) WHERE is_coordinator = 1;

-- The drain resolves the coordinator role when it lists and claims notices, so pending
-- notices follow the role when the coordinator changes. Migrate unclaimed notices for
-- the previous coordinator except for the 30-minute reminder (`planned_stale`),
-- which stays addressed to the assignee.
ALTER TABLE notifications ADD COLUMN to_coordinator INTEGER NOT NULL DEFAULT 0 CHECK (to_coordinator IN (0, 1));
UPDATE notifications SET to_coordinator = 1
 WHERE recipient_id = 'g-man' AND code != 'planned_stale'
   AND sent_at IS NULL AND outcome IS NULL AND claimed_at IS NULL;

-- Seed: whoever held the rights by name keeps them, when that agent exists (a no-op otherwise).
UPDATE agents SET is_coordinator = 1, is_operator = 1 WHERE principal_id = 'g-man';
UPDATE agents SET is_operator = 1 WHERE principal_id = 'cl-lead';
