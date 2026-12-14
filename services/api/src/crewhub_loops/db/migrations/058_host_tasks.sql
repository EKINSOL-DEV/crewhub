-- CL-259 step 5 (A): a plugin asks the MACHINE for a fixed, closed task (today `twg.bitbucket.prs`), and the machine's `crewhub host watch` answers it with its
-- host key, as it answers a lead-start request. A host task is assigned to ONE host when it is made; a host reads and answers only its own.
--   task        a name of the core's closed list (plugins/host_tasks.py), never free text
--   task_values the checked values of that task (workspace and repo: plain names), at most 1 KiB
--   state       open (asked), claimed (the host read it), answered (a word, incl. the server's own `expired` after 2 minutes)
--   answer      one fixed word; `result` and `version` come with `ok` and nothing else, at most 64 KiB, parsed strictly before it is stored
-- At most ONE unanswered task per plugin per host.
CREATE TABLE host_tasks (
    id          TEXT PRIMARY KEY,
    host_id     TEXT NOT NULL REFERENCES hosts(id),
    plugin      TEXT NOT NULL CHECK (length(plugin) BETWEEN 2 AND 24 AND plugin NOT GLOB '*[^a-z0-9-]*'),
    task        TEXT NOT NULL CHECK (length(task) BETWEEN 3 AND 64 AND task NOT GLOB '*[^a-z0-9.-]*'),
    task_values TEXT NOT NULL CHECK (json_valid(task_values) AND json_type(task_values) = 'object' AND length(task_values) <= 1024),
    asked_by    TEXT NOT NULL REFERENCES principals(id),
    state       TEXT NOT NULL CHECK (state IN ('open', 'claimed', 'answered')),
    requested_at TEXT NOT NULL,
    claimed_at  TEXT,
    answered_at TEXT,
    answer      TEXT CHECK (answer IS NULL OR answer IN (
        'ok', 'no_twg', 'not_signed_in', 'timeout', 'too_big', 'failed', 'unknown_task', 'bad_values', 'expired')),
    version     INTEGER CHECK (version IS NULL OR version >= 1),
    result      TEXT CHECK (result IS NULL OR (json_valid(result) AND length(result) <= 65536)),
    CHECK ((state = 'answered') = (answer IS NOT NULL AND answered_at IS NOT NULL)),
    CHECK ((answer = 'ok') = (result IS NOT NULL AND version IS NOT NULL)),
    CHECK (state = 'open' OR state = 'answered' OR claimed_at IS NOT NULL)
);
CREATE UNIQUE INDEX idx_host_tasks_open ON host_tasks(plugin, host_id) WHERE state <> 'answered';
CREATE INDEX idx_host_tasks_host ON host_tasks(host_id, state);

-- The machine's report gains one fact: `twg: {installed: true|false}` (the file at its fixed place); NULL = the report did not say (an older doctor).
ALTER TABLE host_reports ADD COLUMN twg_installed INTEGER CHECK (twg_installed IS NULL OR twg_installed IN (0, 1));
