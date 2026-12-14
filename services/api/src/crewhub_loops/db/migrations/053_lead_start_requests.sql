-- CL-233 step 2c: the owner asks for a lead that is gone to be started again (a button in the web), the machine's host key reads the open
-- requests and runs `crewhub lead start <name>`, and says ONE fixed word back. Create-only: no existing row is touched.
--   claimed_*  who took the request (a host); a claim that nobody answered is free again after 10 minutes.
--   answer     one of the fixed words of the CLI (`ok`, `no_herdr`, ...), or `expired` (the server's own word for a request nobody answered in time);
--              never free text: the CHECK is the list.
-- At most ONE open request (not answered) per lead.
CREATE TABLE lead_start_requests (
    id           TEXT PRIMARY KEY,
    agent_id     TEXT NOT NULL REFERENCES agents(principal_id),
    requested_by TEXT NOT NULL REFERENCES principals(id),
    requested_at TEXT NOT NULL,
    claimed_by   TEXT REFERENCES hosts(id),
    claimed_at   TEXT,
    answered_at  TEXT,
    answer       TEXT CHECK (answer IS NULL OR answer IN (
        'ok', 'no_herdr', 'no_program', 'not_logged_in', 'no_api', 'no_key', 'pane_busy', 'name_taken',
        'not_your_team', 'old_python', 'folder_untrusted', 'start_unproven', 'no_lane', 'expired')),
    CHECK ((answered_at IS NULL) = (answer IS NULL)),
    CHECK ((claimed_by IS NULL) = (claimed_at IS NULL))
);
CREATE UNIQUE INDEX idx_lead_start_open ON lead_start_requests(agent_id) WHERE answered_at IS NULL;
CREATE INDEX idx_lead_start_agent ON lead_start_requests(agent_id, requested_at);
