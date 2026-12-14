-- CL-497 S2: scheduled tasks (per project: "run this instruction on this schedule"). Four new tables, CREATE only: no ALTER, no existing
-- row touched. S2 stores and shows them; NOTHING RUNS (the sweep and the delivery are slice S4). `scheduled_task_runs` stays empty until
-- S4; it exists now so the later slice needs no migration. The deliveries pointer `scheduled_run_id` and the reason `scheduled` came with
-- migration 087 (it has no foreign key to this table). Note: docs/notes/cl497-scheduled-tasks.md.
--   * scheduled_tasks: one row per task of a project. The JSON columns are validated by ONE server function (domain/scheduled_tasks.py).
--     `version` is the compare-and-swap number (409 on a stale save). A delete is SOFT (`deleted_at`). `saved_by` is the admin whose save
--     made the task runnable (a lead's proposal, S3, has none). `fast` is derived by the validator (an interval under 2 minutes).
--     `next_run_at` is UTC and set only while the task is `on`. `mcp_names_json` is empty and unused until a later slice (Q6).
--   * scheduled_tasks_settings: the per-project switch. No row = off.
--   * scheduled_task_revisions: append-only by trigger (like automation_revisions, 071): the task before and after every change.
--   * scheduled_task_runs: one row per slot (S4). UNIQUE (task_id, due_at): a slot fires once, a property of the table.
-- The install-wide emergency brake is NOT a table: it is the global feature `scheduled_tasks_paused` (the existing global_features rows)
-- and the environment variable CHL_SCHEDULED_TASKS_FORCE_OFF, like lane_wakes.
CREATE TABLE scheduled_tasks (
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
    change_of        TEXT REFERENCES scheduled_tasks(id),
    saved_by         TEXT REFERENCES principals(id),
    saved_at         TEXT,
    created_by       TEXT NOT NULL REFERENCES principals(id),
    created_at       TEXT NOT NULL,
    updated_by       TEXT NOT NULL REFERENCES principals(id),
    updated_at       TEXT NOT NULL,
    deleted_at       TEXT
);
CREATE INDEX idx_scheduled_tasks_project ON scheduled_tasks(project_id, deleted_at);
-- what the sweep reads: the tasks that are on, oldest due first; and the cheap "is a fast tick needed" question
CREATE INDEX idx_scheduled_tasks_due ON scheduled_tasks(next_run_at) WHERE state = 'on' AND deleted_at IS NULL;
CREATE INDEX idx_scheduled_tasks_fast ON scheduled_tasks(fast) WHERE state = 'on' AND deleted_at IS NULL AND fast = 1;

CREATE TABLE scheduled_tasks_settings (
    project_id TEXT PRIMARY KEY REFERENCES projects(id),
    enabled    INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    version    INTEGER NOT NULL DEFAULT 1,
    updated_by TEXT NOT NULL REFERENCES principals(id),
    updated_at TEXT NOT NULL
);

CREATE TABLE scheduled_task_revisions (
    id          INTEGER PRIMARY KEY,
    task_id     TEXT NOT NULL REFERENCES scheduled_tasks(id),
    version     INTEGER NOT NULL,
    actor_id    TEXT NOT NULL REFERENCES principals(id),
    ts          TEXT NOT NULL,
    before_json TEXT,                                   -- NULL for a create
    after_json  TEXT
);
CREATE INDEX idx_scheduled_task_revisions ON scheduled_task_revisions(task_id, id);

CREATE TRIGGER trg_scheduled_task_revisions_no_update BEFORE UPDATE ON scheduled_task_revisions
BEGIN
    SELECT RAISE(ABORT, 'scheduled_task_revisions_append_only');
END;

CREATE TRIGGER trg_scheduled_task_revisions_no_delete BEFORE DELETE ON scheduled_task_revisions
BEGIN
    SELECT RAISE(ABORT, 'scheduled_task_revisions_append_only');
END;

CREATE TABLE scheduled_task_runs (
    id          TEXT PRIMARY KEY,
    task_id     TEXT NOT NULL REFERENCES scheduled_tasks(id),
    project_id  TEXT NOT NULL REFERENCES projects(id),
    due_at      TEXT NOT NULL,                          -- the slot, UTC
    state       TEXT NOT NULL CHECK (state IN ('pending', 'running', 'done', 'nothing', 'failed', 'skipped', 'timed_out')),
    reason      TEXT,                                   -- a fixed code: agent_busy, agent_not_running, previous_run_open, switch_off, paused, hourly_cap, daily_cap, missed
    note        TEXT,                                   -- a small plain sentence (e.g. how many slots a restart passed over)
    delivery_id TEXT,
    started_at  TEXT,
    finished_at TEXT,
    summary     TEXT CHECK (summary IS NULL OR length(summary) <= 280),
    tickets     INTEGER NOT NULL DEFAULT 0,
    reports     INTEGER NOT NULL DEFAULT 0,
    chats       INTEGER NOT NULL DEFAULT 0,
    UNIQUE (task_id, due_at)
);
CREATE INDEX idx_scheduled_task_runs_project ON scheduled_task_runs(project_id, due_at);
