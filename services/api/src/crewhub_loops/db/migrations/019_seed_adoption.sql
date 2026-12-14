-- CL-26 T48a (P3): `agents.revision`, the compare-and-swap of an agent's fields (the agent administration, T48b,
-- reads and bumps it). The adoption marker `meta.seed_adopted_at` is written by the seed itself, not here: a
-- migration cannot tell a fresh database from an adopted one.
ALTER TABLE agents ADD COLUMN revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1);
