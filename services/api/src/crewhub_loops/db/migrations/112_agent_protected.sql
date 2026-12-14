-- CL-491.2 (PR-2c). Add-only: ONE ADD COLUMN, no row touched (every agent reads 0). `protected = 1` marks an agent protected by a FLAG, as the
-- crewhub lead and the coordinator are by their role: a delegated write that targets it needs the owner's ticket and the owner's click
-- (`delegations.is_protected`). It restricts what is done TO the agent and gives it no authority, so it joins no role trigger
-- (048/064/074/090 guard authority). Only the owner sets it (PUT /api/agents/{name}/protected, audited `agents.protected`); this file names no agent.
ALTER TABLE agents ADD COLUMN protected INTEGER NOT NULL DEFAULT 0 CHECK (protected IN (0, 1));
