-- CL-27 W2a: the watchdog's hourly per-agent cap counts `stalled` deliveries created in the last hour. A partial
-- index keeps that query off the whole delivery history (142 ms at 1M rows before). Covering: it reads
-- recipient_id and state from the index.
CREATE INDEX idx_deliveries_stalled ON deliveries(created_at, recipient_id, state) WHERE reason = 'stalled';

-- watchdog_runs is rebuilt (SQLite cannot alter a CHECK): `outcome` gains 'partial' (some candidates could not be looked
-- at) and the row gets `unmonitored` (how many), so the run outcome and /api/health do not claim "ok" for a partly
-- blind tick. Rows keep their ids.
CREATE TABLE watchdog_runs_new (
    id                 INTEGER PRIMARY KEY,
    started_at         TEXT NOT NULL,
    finished_at        TEXT,
    outcome            TEXT NOT NULL CHECK (outcome IN ('ok', 'partial', 'unavailable', 'clock_reset', 'error')),
    candidates         INTEGER NOT NULL DEFAULT 0,
    stalled            INTEGER NOT NULL DEFAULT 0,
    attention          INTEGER NOT NULL DEFAULT 0,
    nudged             INTEGER NOT NULL DEFAULT 0,
    escalated          INTEGER NOT NULL DEFAULT 0,
    resumed            INTEGER NOT NULL DEFAULT 0,
    suppressed_keyless INTEGER NOT NULL DEFAULT 0,
    unmonitored        INTEGER NOT NULL DEFAULT 0,
    error              TEXT
);
INSERT INTO watchdog_runs_new (id, started_at, finished_at, outcome, candidates, stalled, attention, nudged,
    escalated, resumed, suppressed_keyless, error)
SELECT id, started_at, finished_at, outcome, candidates, stalled, attention, nudged, escalated, resumed,
    suppressed_keyless, error FROM watchdog_runs;
DROP TABLE watchdog_runs;
ALTER TABLE watchdog_runs_new RENAME TO watchdog_runs;

-- A detected reset (restart, run gap, clock jump) that no committed tick has applied yet. Written in its own small
-- transaction before the tick, removed by the tick that applies it, so a rolled-back tick cannot lose it.
CREATE TABLE watchdog_reset_pending (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    detected_at TEXT NOT NULL
);
