-- CL-312 S1: Automations (per project: "when a ticket ..., do ..."). Four new tables, CREATE only: no ALTER, no existing row touched.
-- S1 stores and shows them; NOTHING RUNS (the hook in write_tx is slice S4). `automation_runs` stays empty until S4; it exists now so
-- the later slice needs no migration. Contract: tasks/CL-312-S1-api-contract.md section 6.
--   * automations: one row per automation of a project. The JSON columns are validated by ONE server function (domain/automations.py)
--     at save (and at run in S4). `version` is the compare-and-swap number (409 on a stale save). A delete is SOFT (`deleted_at`): the
--     revision and run tables keep their foreign key to the row, and they are history. `proposed_by`, `proposal_reason`, `change_of`
--     belong to the lead proposals of S5 and are NULL in S1; `state` 'proposed' / 'declined' are never written in S1.
--   * automation_settings: the per-project switch. No row = off: a project works as today until a person turns it on.
--   * automation_revisions: append-only by trigger (like ticket_body_revisions, 065): the body before and after every change.
--   * automation_runs: one row per run per event (S4). UNIQUE (automation_id, event_seq): a rule fires once for an event, a property
--     of the table.
CREATE TABLE automations (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(id),
    name            TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    position        INTEGER NOT NULL DEFAULT 0 CHECK (position >= 0),
    state           TEXT NOT NULL CHECK (state IN ('draft', 'on', 'off', 'proposed', 'declined')),
    when_type       TEXT NOT NULL CHECK (when_type IN ('created', 'moved', 'archived', 'release_published')),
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
CREATE INDEX idx_automations_project ON automations(project_id, deleted_at);

CREATE TABLE automation_settings (
    project_id TEXT PRIMARY KEY REFERENCES projects(id),
    enabled    INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    version    INTEGER NOT NULL DEFAULT 1,
    updated_by TEXT NOT NULL REFERENCES principals(id),
    updated_at TEXT NOT NULL
);

CREATE TABLE automation_revisions (
    id            INTEGER PRIMARY KEY,
    automation_id TEXT NOT NULL REFERENCES automations(id),
    version       INTEGER NOT NULL,
    actor_id      TEXT NOT NULL REFERENCES principals(id),
    ts            TEXT NOT NULL,
    before_json   TEXT,                                   -- NULL for a create
    after_json    TEXT
);
CREATE INDEX idx_automation_revisions ON automation_revisions(automation_id, id);

CREATE TRIGGER trg_automation_revisions_no_update BEFORE UPDATE ON automation_revisions
BEGIN
    SELECT RAISE(ABORT, 'automation_revisions_append_only');
END;

CREATE TRIGGER trg_automation_revisions_no_delete BEFORE DELETE ON automation_revisions
BEGIN
    SELECT RAISE(ABORT, 'automation_revisions_append_only');
END;

CREATE TABLE automation_runs (
    id            TEXT PRIMARY KEY,
    automation_id TEXT NOT NULL REFERENCES automations(id),
    project_id    TEXT NOT NULL REFERENCES projects(id),
    ticket_id     TEXT NOT NULL REFERENCES tickets(id),
    event_seq     INTEGER NOT NULL,
    ts            TEXT NOT NULL,
    outcome       TEXT NOT NULL CHECK (outcome IN ('ok', 'partial', 'failed')),
    parts_json    TEXT NOT NULL DEFAULT '[]',
    needs_you     INTEGER NOT NULL DEFAULT 0 CHECK (needs_you IN (0, 1)),
    resolved_at   TEXT,
    resolved_by   TEXT REFERENCES principals(id),
    UNIQUE (automation_id, event_seq)
);
CREATE INDEX idx_automation_runs_ticket ON automation_runs(ticket_id, id);
