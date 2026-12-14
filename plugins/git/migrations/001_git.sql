-- The Git plugin's own tables (CL-501 S3). ADD-ONLY: two CREATE TABLE, no existing table or row is touched.
-- Read-only toward GitHub, and the server never calls it: the machine's `gh` answers fixed host tasks, the plugin keeps ONLY the
-- core's already checked, bounded result (never a token, never gh's raw output) and the time of each try.

-- Per project, kind and history page: the task asked and not yet collected, the last `ok` result (kept: a failed try never takes it
-- away) and the last word, whatever it was, with the back-off counter. `repo_key` is the repo and branch the row was asked for
-- (`owner/name@branch`: owner 39 + repo 100 + branch 100 + two separators = 241 at most; owner and repo lowercase, the branch as given): a row for another repo is dropped, never shown.
CREATE TABLE p_git_last (
    project_id   TEXT NOT NULL REFERENCES projects(id),
    kind         TEXT NOT NULL CHECK (kind IN ('commits', 'prs', 'issues')),
    page         INTEGER NOT NULL DEFAULT 1 CHECK (page BETWEEN 1 AND 20),
    repo_key     TEXT NOT NULL CHECK (length(repo_key) BETWEEN 3 AND 256),
    task_id      TEXT,
    asked_at     TEXT,
    kept_result  TEXT CHECK (kept_result IS NULL OR (json_valid(kept_result) AND length(kept_result) <= 65536)),
    kept_at      TEXT,
    last_word    TEXT CHECK (last_word IS NULL OR last_word IN
                     ('ok', 'no_gh', 'not_signed_in', 'timeout', 'too_big', 'failed', 'unknown_task', 'bad_values', 'expired')),
    last_word_at TEXT,
    fails        INTEGER NOT NULL DEFAULT 0 CHECK (fails >= 0),
    PRIMARY KEY (project_id, kind, page)
) WITHOUT ROWID;

-- Per machine: the last reading of GitHub's allowance (`gh api rate_limit`, which GitHub does not count) and the rate task's own state.
CREATE TABLE p_git_rate (
    host_id           TEXT PRIMARY KEY REFERENCES hosts(id),
    core_remaining    INTEGER CHECK (core_remaining IS NULL OR core_remaining >= 0),
    core_reset        TEXT,
    graphql_remaining INTEGER CHECK (graphql_remaining IS NULL OR graphql_remaining >= 0),
    graphql_reset     TEXT,
    read_at           TEXT,
    task_id           TEXT,
    asked_at          TEXT,
    last_word         TEXT CHECK (last_word IS NULL OR last_word IN
                          ('ok', 'no_gh', 'not_signed_in', 'timeout', 'too_big', 'failed', 'unknown_task', 'bad_values', 'expired')),
    last_word_at      TEXT
) WITHOUT ROWID;
