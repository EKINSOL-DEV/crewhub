-- CL-312 step 7 (a) rebuilds `automations` to move trigger types into a lookup table. Previously, `automations.when_type` was
-- a hard CHECK list (071, 073): every new trigger meant a rebuild. From here the list is DATA: a small lookup table
-- `automation_when_types`, seeded with the five existing types plus 'quiet' (the time trigger, built after this is live), and
-- `automations.when_type` is a foreign key to it. A later trigger is an INSERT into the lookup table, never a rebuild. (The validator in
-- `domain/automations.py` stays the gate for what a person may save; the table is the database's own closed list.)
-- Terms: ONE transaction (the runner's batch); the repo's 027/033/073 rebuild: a backup copy with an EXPLICIT column list, DROP, CREATE
-- under the SAME NAME, INSERT the rows back in rowid order, DROP the copy, recreate the index. `automation_revisions` and
-- `automation_runs` (and the self reference `change_of`) point at the table by NAME. NOT done on purpose: renaming the old table first
-- (SQLite's default rename rewrites the children's foreign keys to the old name) and create-new + drop-old + rename-new (fails at
-- COMMIT). The lookup table is created FIRST so the new foreign key has its parent. `automations` has no triggers.
CREATE TABLE automation_when_types (
    id TEXT PRIMARY KEY CHECK (length(id) BETWEEN 1 AND 32)
);
INSERT INTO automation_when_types (id) VALUES ('created'), ('assigned'), ('moved'), ('archived'), ('release_published'), ('quiet');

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
    when_type       TEXT NOT NULL REFERENCES automation_when_types(id),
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
