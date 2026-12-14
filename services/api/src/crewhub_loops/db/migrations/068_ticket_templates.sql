-- CL-369 part 2: the ticket templates and the project types' template assignments become DATA an owner or an admin edits.
-- Create-only: three new tables and one trigger pair, no ALTER, no existing row touched.
--   * ticket_templates: `name` is the stable id (never renamed; what the assignments point at), `label` the name shown. The body is the
--     ticket editor's own envelope ({v:1, profile:"ticket", doc}), validated by the ticket sanitizer; `hints_json` maps a heading's text to
--     its one-line hint (placeholder text, never stored in a ticket); `kinds_json` the ticket kinds it FITS (the menu lists those first).
--   * ticket_template_revisions: append-only (a trigger refuses UPDATE and DELETE, like audit_entries): the whole previous state of a
--     template at each change (cheap undo, and the audit's "what changed" without the body in the audit entry).
--   * ticket_template_assignments: (project type, kind) -> template. `kind` is a ticket kind or '*' (the type's default). The type is
--     an id of config/project-types.json (a closed file); '' is reserved for a project without a type.
CREATE TABLE ticket_templates (
    name        TEXT PRIMARY KEY CHECK (length(name) BETWEEN 1 AND 40),
    label       TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 60),
    kinds_json  TEXT NOT NULL DEFAULT '[]',
    body_json   TEXT NOT NULL,
    hints_json  TEXT NOT NULL DEFAULT '{}',
    version     INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    archived_at TEXT,
    created_by  TEXT NOT NULL REFERENCES principals(id),
    created_at  TEXT NOT NULL,
    updated_by  TEXT NOT NULL REFERENCES principals(id),
    updated_at  TEXT NOT NULL
);

CREATE TABLE ticket_template_revisions (
    id            INTEGER PRIMARY KEY,
    template_name TEXT NOT NULL REFERENCES ticket_templates(name),
    version       INTEGER NOT NULL,             -- the version this state HAD (the state before the change)
    actor_id      TEXT NOT NULL REFERENCES principals(id),   -- who replaced it
    ts            TEXT NOT NULL,
    label         TEXT NOT NULL,
    kinds_json    TEXT NOT NULL,
    body_json     TEXT NOT NULL,
    hints_json    TEXT NOT NULL
);
CREATE INDEX idx_template_revisions ON ticket_template_revisions(template_name, id);

CREATE TRIGGER trg_template_revisions_no_update BEFORE UPDATE ON ticket_template_revisions
BEGIN
    SELECT RAISE(ABORT, 'template_revisions_append_only');
END;

CREATE TRIGGER trg_template_revisions_no_delete BEFORE DELETE ON ticket_template_revisions
BEGIN
    SELECT RAISE(ABORT, 'template_revisions_append_only');
END;

CREATE TABLE ticket_template_assignments (
    project_type  TEXT NOT NULL CHECK (length(project_type) <= 32),
    kind          TEXT NOT NULL CHECK (kind IN ('*', 'task', 'feature', 'bug', 'question', 'grill')),
    template_name TEXT NOT NULL REFERENCES ticket_templates(name),
    PRIMARY KEY (project_type, kind)
);
CREATE INDEX idx_template_assignments_template ON ticket_template_assignments(template_name);
