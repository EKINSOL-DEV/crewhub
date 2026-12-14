-- Short agent status updates on a ticket (CL-8): from the team probe's herdr status lines
-- (`source = 'herdr'`) or explicit (`crewhub ticket progress`, `source = 'cli'`).
CREATE TABLE ticket_progress (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id  TEXT NOT NULL REFERENCES tickets(id),
    agent_id   TEXT NOT NULL REFERENCES principals(id),
    kind       TEXT NOT NULL CHECK (kind IN ('start', 'update', 'done', 'question')),
    text       TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 200),
    source     TEXT NOT NULL CHECK (source IN ('herdr', 'cli')),
    created_at TEXT NOT NULL
);
CREATE INDEX idx_ticket_progress_ticket ON ticket_progress(ticket_id, id);
CREATE INDEX idx_ticket_progress_pair ON ticket_progress(agent_id, ticket_id, id);

-- When the server received the snapshot (the probe's `ts` is its own clock): the stale guard uses this.
ALTER TABLE team_snapshot ADD COLUMN received_at TEXT;
