-- The Git plugin's "Search older" results (CL-521). ADD-ONLY: one CREATE TABLE, no existing table or row is touched.
-- A person's click on a ticket's Git card asks the machine's `gh` for the commits and pull requests of the project's repo that name that ticket's key (the core's
-- fixed task `git.gh.search`); the plugin keeps ONLY the core's already checked, bounded result and the time of each try. One row per (project, ticket key), at most
-- 100 per project (the plugin drops the oldest when a new ticket is searched) and dropped 24 hours after it was kept or asked. `repo_key` is the repo and branch the row
-- was asked for (`owner/name@branch`, as in p_git_last): a row for another repo is ignored, never shown.
CREATE TABLE p_git_search (
    project_id   TEXT NOT NULL REFERENCES projects(id),
    ticket_key   TEXT NOT NULL CHECK (length(ticket_key) BETWEEN 3 AND 24),
    repo_key     TEXT NOT NULL CHECK (length(repo_key) BETWEEN 3 AND 256),
    task_id      TEXT,
    asked_at     TEXT,
    kept_result  TEXT CHECK (kept_result IS NULL OR (json_valid(kept_result) AND length(kept_result) <= 65536)),
    kept_at      TEXT,
    last_word    TEXT CHECK (last_word IS NULL OR last_word IN
                     ('ok', 'no_gh', 'not_signed_in', 'timeout', 'too_big', 'failed', 'unknown_task', 'bad_values', 'expired')),
    last_word_at TEXT,
    PRIMARY KEY (project_id, ticket_key)
) WITHOUT ROWID;
