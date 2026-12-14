-- L1 (CrewHub World, CL-494 step 2, F1): a VIEWER key reads only the chat where the person who MADE the key takes part. The key records its maker:
-- the id of the human admin whose session registered it. A key with no maker (made before this column, or by a road that records none) reads no
-- chat at all: fail closed. Add-only: one nullable column, no row touched, no trigger. Code from before this column ignores it.
ALTER TABLE agent_keys ADD COLUMN made_by TEXT;
