-- CL-500 S1: start a new project from a GitHub repo. One row per project that was made with `startFrom`: the repo (and optional branch)
-- the lead's first start clones, and the outcome `crewhub lead new` reported (one closed word, the branch it checked out, a 12-hex head id).
-- The server never calls GitHub and holds no token, no path, no URL, no output: only these facts. `cloned` is final (the report writes with
-- WHERE state != 'cloned'). `reports_window_at` / `reports_in_window` bound the reports: at most 3 per project per hour.
-- This migration adds one table without changing existing rows or rebuilding any tables.
-- Back up the live database before applying the migration.
CREATE TABLE project_starts (
    project_id        TEXT PRIMARY KEY REFERENCES projects(id),
    owner             TEXT NOT NULL,
    repo              TEXT NOT NULL,
    branch            TEXT,
    state             TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'cloned', 'stopped', 'failed')),
    word              TEXT CHECK (word IN ('cloned', 'not_empty', 'no_gh', 'not_signed_in', 'no_folder', 'unsafe_folder',
                                           'exists_not_folder', 'failed', 'timeout', 'too_big')),
    branch_done       TEXT,
    head              TEXT CHECK (head IS NULL OR (length(head) = 12 AND head NOT GLOB '*[^0-9a-f]*')),
    reported_by       TEXT REFERENCES principals(id),
    reported_at       TEXT,
    reports_window_at TEXT,
    reports_in_window INTEGER NOT NULL DEFAULT 0 CHECK (reports_in_window >= 0),
    created_by        TEXT NOT NULL REFERENCES principals(id),
    created_at        TEXT NOT NULL,
    CHECK (
        (state = 'pending' AND word IS NULL AND branch_done IS NULL AND head IS NULL)
        OR (state = 'cloned' AND word = 'cloned' AND branch_done IS NOT NULL AND head IS NOT NULL)
        OR (state = 'stopped' AND word IN ('not_empty', 'no_gh', 'not_signed_in', 'no_folder', 'unsafe_folder', 'exists_not_folder')
            AND branch_done IS NULL AND head IS NULL)
        OR (state = 'failed' AND word IN ('failed', 'timeout', 'too_big') AND branch_done IS NULL AND head IS NULL)
    )
);
