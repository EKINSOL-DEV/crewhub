-- The stored scheduled tasks, their runs and what the runs made, copied into tables of the built-in
-- plugin. The project switch is not here (`000_switch.sql`), nor the revisions (`history/`).
-- NOT a migration yet: `rehearse.py` beside this file runs it on a copy. It becomes the plugin's own
-- 001 in the release that also reads and writes these tables. The old tables stay as they are.
CREATE TABLE p_scheduled_tasks_tasks (
    id               TEXT PRIMARY KEY,
    project_id       TEXT NOT NULL REFERENCES projects(id),
    name             TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    state            TEXT NOT NULL CHECK (state IN ('draft', 'on', 'off', 'proposed', 'declined')),
    agent            TEXT NOT NULL,
    instruction      TEXT NOT NULL CHECK (length(instruction) BETWEEN 1 AND 2000),
    skill            TEXT,
    schedule_json    TEXT NOT NULL,
    fast             INTEGER NOT NULL DEFAULT 0 CHECK (fast IN (0, 1)),
    may_produce_json TEXT NOT NULL DEFAULT '[]',
    mcp_names_json   TEXT NOT NULL DEFAULT '[]',
    last_run_at      TEXT,
    next_run_at      TEXT,
    version          INTEGER NOT NULL DEFAULT 1,
    proposed_by      TEXT REFERENCES principals(id),
    proposal_reason  TEXT,
    change_of        TEXT REFERENCES p_scheduled_tasks_tasks(id) DEFERRABLE INITIALLY DEFERRED,
    saved_by         TEXT REFERENCES principals(id),
    saved_at         TEXT,
    created_by       TEXT NOT NULL REFERENCES principals(id),
    created_at       TEXT NOT NULL,
    updated_by       TEXT NOT NULL REFERENCES principals(id),
    updated_at       TEXT NOT NULL,
    deleted_at       TEXT
);
CREATE INDEX p_scheduled_tasks_idx_project ON p_scheduled_tasks_tasks(project_id, deleted_at);

CREATE INDEX p_scheduled_tasks_idx_due ON p_scheduled_tasks_tasks(next_run_at) WHERE state = 'on' AND deleted_at IS NULL;
CREATE INDEX p_scheduled_tasks_idx_fast ON p_scheduled_tasks_tasks(fast) WHERE state = 'on' AND deleted_at IS NULL AND fast = 1;

CREATE TABLE p_scheduled_tasks_runs (
    id          TEXT PRIMARY KEY,
    task_id     TEXT NOT NULL REFERENCES p_scheduled_tasks_tasks(id) DEFERRABLE INITIALLY DEFERRED,
    project_id  TEXT NOT NULL REFERENCES projects(id),
    due_at      TEXT NOT NULL,
    state       TEXT NOT NULL CHECK (state IN ('pending', 'running', 'done', 'nothing', 'failed', 'skipped', 'timed_out')),
    reason      TEXT,
    note        TEXT,
    delivery_id TEXT,
    started_at  TEXT,
    finished_at TEXT,
    summary     TEXT CHECK (summary IS NULL OR length(summary) <= 280),
    tickets     INTEGER NOT NULL DEFAULT 0,
    reports     INTEGER NOT NULL DEFAULT 0,
    chats       INTEGER NOT NULL DEFAULT 0,
    lane         TEXT,
    lane_session TEXT,
    UNIQUE (task_id, due_at)
);
CREATE INDEX p_scheduled_tasks_idx_runs_project ON p_scheduled_tasks_runs(project_id, due_at);
CREATE INDEX p_scheduled_tasks_idx_runs_open ON p_scheduled_tasks_runs(due_at, task_id) WHERE state IN ('pending', 'running');

CREATE TABLE p_scheduled_tasks_outputs (
    run_id     TEXT NOT NULL REFERENCES p_scheduled_tasks_runs(id),
    kind       TEXT NOT NULL CHECK (kind IN ('ticket', 'report', 'chat')),
    ref_id     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, kind, ref_id)
);

INSERT INTO p_scheduled_tasks_tasks SELECT * FROM scheduled_tasks;
INSERT INTO p_scheduled_tasks_runs SELECT * FROM scheduled_task_runs;
INSERT INTO p_scheduled_tasks_outputs SELECT * FROM scheduled_run_outputs;
