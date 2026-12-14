-- The Bitbucket plugin's own tables (CL-259 step 5, piece C). Read-only toward Bitbucket: nothing here is a secret (twg's login stays on the machine).
-- The repository a project is coupled to (workspace and repo: the core's name rule).
CREATE TABLE p_bitbucket_repos (
    project_id TEXT PRIMARY KEY REFERENCES projects(id),
    workspace  TEXT NOT NULL CHECK (length(workspace) BETWEEN 1 AND 62 AND workspace NOT GLOB '*[^A-Za-z0-9._-]*' AND workspace GLOB '[A-Za-z0-9]*'),
    repo       TEXT NOT NULL CHECK (length(repo) BETWEEN 1 AND 62 AND repo NOT GLOB '*[^A-Za-z0-9._-]*' AND repo GLOB '[A-Za-z0-9]*'),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL REFERENCES principals(id)
);

-- The ONE machine that runs twg, per installation (a single row).
CREATE TABLE p_bitbucket_machine (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    host_id    TEXT NOT NULL REFERENCES hosts(id),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL REFERENCES principals(id)
);

-- Per PROJECT: the task it asked and still waits for, the last reduced answer that was `ok` (kept: a failed refresh never takes it away) and the word of the last
-- answer, whatever it was. A project never sees another's row.
CREATE TABLE p_bitbucket_last (
    project_id   TEXT PRIMARY KEY REFERENCES projects(id),
    task_id      TEXT,
    asked_at     TEXT,
    kept_result  TEXT CHECK (kept_result IS NULL OR json_valid(kept_result)),
    kept_at      TEXT,
    last_word    TEXT,
    last_word_at TEXT
);
