-- CL-109: the create executor is started after the owner's Confirm by a small unit on the machine. Its authority is a ROLE on an
-- existing agent, not a name (CL-66, O6a precedent): `is_launcher`, set by the OWNER only, only on an enabled agent that is a router or a
-- probe and is not the crewhub lead. No seed: until the owner sets it nothing launches automatically. Add-only (one column).
ALTER TABLE agents ADD COLUMN is_launcher INTEGER NOT NULL DEFAULT 0 CHECK (is_launcher IN (0, 1));
