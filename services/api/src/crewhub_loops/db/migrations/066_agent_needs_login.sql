-- CL-329: an agent whose tool says its login expired ("Login expired · Please run /login") is in `needs login` until the pane shows the
-- login works again. One row per episode: when it was first seen (`since`) and, once it cleared, when (`cleared_at`) and how many deliveries
-- were waiting for it then (`held`, for the one "is back" notice). Only the FACT and the agent's name: no token, account or e-mail is read or
-- kept. Why a table: the lane observation keeps the LATEST sighting only, so "since when" and "back, N messages" have nowhere else to live.
-- Create-only: no existing row is touched.
CREATE TABLE agent_login_state (
    id         INTEGER PRIMARY KEY,
    agent_id   TEXT NOT NULL REFERENCES principals(id),
    since      TEXT NOT NULL,
    cleared_at TEXT,
    held       INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX uq_agent_login_open ON agent_login_state(agent_id) WHERE cleared_at IS NULL;
