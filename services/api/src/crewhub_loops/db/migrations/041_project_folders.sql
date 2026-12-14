-- CL-43 O7: the machine's check of a project's folders (PLAN-crewhub-loops-onboarding §4.1, §4.3).
-- `projects.folders_host_id`: the host whose checks the page shows (set to the local host at its first folder
-- report). `projects.folders_revision`: the revision at which the root or the extra folders last changed (the
-- project's own revision at creation); a check made at an OLDER revision is void, an unrelated edit does not void it.
-- `host_folder_checks`: the latest report's folders of one host, replaced with the report (like `host_tools`).
-- Add-only (two columns with defaults and one table).

ALTER TABLE projects ADD COLUMN folders_host_id TEXT REFERENCES hosts(id);
ALTER TABLE projects ADD COLUMN folders_revision INTEGER NOT NULL DEFAULT 1 CHECK (folders_revision >= 1);

CREATE TABLE host_folder_checks (
    host_id          TEXT NOT NULL REFERENCES hosts(id),
    project_id       TEXT NOT NULL REFERENCES projects(id),
    path             TEXT NOT NULL,
    role             TEXT NOT NULL CHECK (role IN ('root', 'extra')),
    project_revision INTEGER NOT NULL CHECK (project_revision >= 1),
    ok               INTEGER NOT NULL CHECK (ok IN (0, 1)),
    problem          TEXT CHECK (problem IN ('missing', 'not_directory', 'unreadable', 'symlink', 'not_owned', 'outside_roots')),
    observed_at      TEXT NOT NULL,
    PRIMARY KEY (host_id, project_id, path),
    CHECK ((ok = 1 AND problem IS NULL) OR (ok = 0 AND problem IS NOT NULL))
);
CREATE INDEX idx_host_folder_checks_project ON host_folder_checks(project_id);
