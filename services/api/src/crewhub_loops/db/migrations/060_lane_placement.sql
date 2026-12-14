-- CL-286: where a lane's agent is started the next time: `split` (a pane beside the anchor, what every lane did so far),
-- `tab` (a new tab of the lane's space) or `space` (a new space). It is the lane's own fact, written with the lane
-- (`PUT /api/agents/{name}/lane`, optional `where`) and handed to the host's lead start; the files that restore the
-- lanes (agents.tsv) neither carry nor touch it. Every existing row reads `split`.
-- The answer of a lead start grows by ONE word, `no_session` (herdr has no session of that name: the person makes it in a
-- terminal with `crewhub setup --session NAME`). SQLite cannot widen a CHECK in place: lead_start_requests is rebuilt
-- (no table has a foreign key to it; its two indexes are made again).
ALTER TABLE agent_lanes ADD COLUMN placement TEXT NOT NULL DEFAULT 'split'
    CHECK (placement IN ('split', 'tab', 'space'));

CREATE TABLE lead_start_requests_new (
    id           TEXT PRIMARY KEY,
    agent_id     TEXT NOT NULL REFERENCES agents(principal_id),
    requested_by TEXT NOT NULL REFERENCES principals(id),
    requested_at TEXT NOT NULL,
    claimed_by   TEXT REFERENCES hosts(id),
    claimed_at   TEXT,
    answered_at  TEXT,
    answer       TEXT CHECK (answer IS NULL OR answer IN (
        'ok', 'no_herdr', 'no_program', 'not_logged_in', 'no_api', 'no_key', 'pane_busy', 'name_taken',
        'not_your_team', 'old_python', 'folder_untrusted', 'start_unproven', 'no_lane', 'no_session',
        'expired')),
    CHECK ((answered_at IS NULL) = (answer IS NULL)),
    CHECK ((claimed_by IS NULL) = (claimed_at IS NULL))
);
INSERT INTO lead_start_requests_new SELECT id, agent_id, requested_by, requested_at, claimed_by, claimed_at,
    answered_at, answer FROM lead_start_requests;
DROP TABLE lead_start_requests;
ALTER TABLE lead_start_requests_new RENAME TO lead_start_requests;
CREATE UNIQUE INDEX idx_lead_start_open ON lead_start_requests(agent_id) WHERE answered_at IS NULL;
CREATE INDEX idx_lead_start_agent ON lead_start_requests(agent_id, requested_at);
