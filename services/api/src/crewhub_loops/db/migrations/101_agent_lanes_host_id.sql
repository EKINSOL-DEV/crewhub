-- CL-532 slice A. Add-only: ONE ADD COLUMN. The host that owns an agent's lane (the computer whose herdr holds its pane), written ONLY by that host's own key when it
-- registers or updates the lane (lead start answer); any other write to a lane's session or pane sets it back to NULL. NULL = unknown: no terminal view opens for it.
ALTER TABLE agent_lanes ADD COLUMN host_id TEXT REFERENCES hosts(id);
