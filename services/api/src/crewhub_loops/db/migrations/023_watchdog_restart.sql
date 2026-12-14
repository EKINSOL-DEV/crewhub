-- CL-27 W9: the watchdog's last start, so the restart grace is a budget that restarts cannot renew.
-- `kept` = 1: a short restart (a deploy), the continuity was kept. Then nothing opens and nothing is sent before
-- `grace_until`, nor before a team snapshot that was received after `chain_started_at`. Both belong to the FIRST
-- restart of a chain: a restart inside the window, or soon after the previous start, moves `started_at` only.
CREATE TABLE watchdog_restart (
    id               INTEGER PRIMARY KEY CHECK (id = 1),
    started_at       TEXT NOT NULL,     -- the last start
    kept             INTEGER NOT NULL DEFAULT 0 CHECK (kept IN (0, 1)),
    chain_started_at TEXT NOT NULL,     -- the first start of the chain the last start belongs to
    grace_until      TEXT
);
