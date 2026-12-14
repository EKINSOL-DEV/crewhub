-- CL-312 step 7 (c): the trigger "a ticket is assigned". `automations.when_type` is a CHECK list (071); a new value needs the
-- table rebuilt because SQLite cannot alter a CHECK constraint.
-- As in 027 and 033, the runner uses a single transaction for the rebuild: make a backup copy with an explicit column list,
-- DROP the table, CREATE it again under the SAME NAME with the CHECK extended by 'assigned', INSERT the rows back (explicit columns,
-- rowid order), DROP the copy, recreate the index. `automation_revisions` and `automation_runs` (and the self reference `change_of`)
-- point at the table by NAME, so they point at the new table. NOT done on purpose: renaming the old table first: with SQLite's
-- default rename (legacy_alter_table OFF) that REWRITES the children's foreign keys to the old name, and they dangle after the drop;
-- and create-new + drop-old + rename-new fails at COMMIT (the implicit DELETE of the drop leaves deferred violations that only a
-- later insert into the SAME name cancels). `automations` has no triggers (the append-only ones sit on `automation_revisions`).
-- Back up the database before rebuilding the table, even if it contains no automation rows.
PRAGMA defer_foreign_keys = ON;

CREATE TABLE automations_bak AS
    SELECT id, project_id, name, position, state, when_type, when_from, when_to, filters_json, actions_json,
           stop_after, version, proposed_by, proposal_reason, change_of, created_by, created_at, updated_by,
           updated_at, deleted_at, rowid AS old_rowid
    FROM automations;
DROP TABLE automations;

CREATE TABLE automations (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(id),
    name            TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    position        INTEGER NOT NULL DEFAULT 0 CHECK (position >= 0),
    state           TEXT NOT NULL CHECK (state IN ('draft', 'on', 'off', 'proposed', 'declined')),
    when_type       TEXT NOT NULL CHECK (when_type IN ('created', 'assigned', 'moved', 'archived', 'release_published')),
    when_from       TEXT,
    when_to         TEXT,
    filters_json    TEXT NOT NULL DEFAULT '{}',
    actions_json    TEXT NOT NULL,
    stop_after      INTEGER NOT NULL DEFAULT 0 CHECK (stop_after IN (0, 1)),
    version         INTEGER NOT NULL DEFAULT 1,
    proposed_by     TEXT REFERENCES principals(id),
    proposal_reason TEXT,
    change_of       TEXT REFERENCES automations(id),
    created_by      TEXT NOT NULL REFERENCES principals(id),
    created_at      TEXT NOT NULL,
    updated_by      TEXT NOT NULL REFERENCES principals(id),
    updated_at      TEXT NOT NULL,
    deleted_at      TEXT
);
INSERT INTO automations (id, project_id, name, position, state, when_type, when_from, when_to, filters_json, actions_json,
                         stop_after, version, proposed_by, proposal_reason, change_of, created_by, created_at, updated_by,
                         updated_at, deleted_at)
    SELECT id, project_id, name, position, state, when_type, when_from, when_to, filters_json, actions_json,
           stop_after, version, proposed_by, proposal_reason, change_of, created_by, created_at, updated_by,
           updated_at, deleted_at
    FROM automations_bak ORDER BY old_rowid;
DROP TABLE automations_bak;
CREATE INDEX idx_automations_project ON automations(project_id, deleted_at);
