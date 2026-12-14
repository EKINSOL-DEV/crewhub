-- CL-377 S1: project types a person makes (the built-in ones stay in config/project-types.json). Create-only: two new tables and two triggers,
-- no ALTER, no existing row touched.
--   * project_types_made: `id` has the file's own pattern and is the stable id (`projects.type` and `ticket_template_assignments.project_type`
--     already hold a plain string, so a made type needs no change there). `skills_json` lists NAMES of folders of skills/ (the reviewed
--     skills; the API checks that each exists on every write). Archived = hidden for NEW projects; the projects that have it keep working.
--   * project_type_revisions: append-only (a trigger refuses UPDATE and DELETE, like ticket_template_revisions): the whole previous state at
--     each change, an archive and a restore included (undo, and the audit stays free of text).
CREATE TABLE project_types_made (
    id          TEXT PRIMARY KEY CHECK (length(id) BETWEEN 1 AND 32 AND id NOT GLOB '*[^a-z0-9-]*' AND id GLOB '[a-z]*'),
    label       TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 40),
    explainer   TEXT NOT NULL CHECK (length(explainer) BETWEEN 1 AND 400),
    skills_json TEXT NOT NULL DEFAULT '[]',
    version     INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    archived_at TEXT,
    created_by  TEXT NOT NULL REFERENCES principals(id),
    created_at  TEXT NOT NULL,
    updated_by  TEXT NOT NULL REFERENCES principals(id),
    updated_at  TEXT NOT NULL
);

CREATE TABLE project_type_revisions (
    id          INTEGER PRIMARY KEY,
    type_id     TEXT NOT NULL REFERENCES project_types_made(id),
    version     INTEGER NOT NULL,                       -- the version this state HAD (the state before the change)
    actor_id    TEXT NOT NULL REFERENCES principals(id),
    ts          TEXT NOT NULL,
    label       TEXT NOT NULL,
    explainer   TEXT NOT NULL,
    skills_json TEXT NOT NULL,
    archived_at TEXT                                        -- whether the state before the change was archived
);
CREATE INDEX idx_project_type_revisions ON project_type_revisions(type_id, id);

CREATE TRIGGER trg_project_type_revisions_no_update BEFORE UPDATE ON project_type_revisions
BEGIN
    SELECT RAISE(ABORT, 'project_type_revisions_append_only');
END;

CREATE TRIGGER trg_project_type_revisions_no_delete BEFORE DELETE ON project_type_revisions
BEGIN
    SELECT RAISE(ABORT, 'project_type_revisions_append_only');
END;
