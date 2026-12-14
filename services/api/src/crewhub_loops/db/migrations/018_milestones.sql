-- CL-37 M1: milestones (PLAN-crewhub-loops-milestones §1.1).
-- 1. `ticket_history` is rebuilt (copy of 009): `field` gains 'milestone' and 'held'. SQLite cannot alter a CHECK, so
--    the rows go to a new table with their ids (the history cursor pages by id), the old one is dropped, the new one
--    renamed and the index recreated. No table has a foreign key that points at ticket_history yet: the first one
--    is `milestone_members_log` below, created AFTER the rebuild. A later rebuild must defer foreign keys (see 012).
-- 2. milestones (a collector between projects and tickets), tickets.milestone_id / held_at, the membership log, the
--    hand-off record and the burn-up cache (never a source of truth).
CREATE TABLE ticket_history_new (
    id        INTEGER PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES tickets(id),
    actor_id  TEXT NOT NULL REFERENCES principals(id),
    field     TEXT NOT NULL CHECK (field IN (
                  'status', 'assignee', 'waiting_on', 'title', 'priority', 'kind', 'labels',
                  'body', 'project', 'comment.edited', 'comment.deleted', 'link.added',
                  'link.removed', 'attachment.added', 'archived', 'release', 'milestone', 'held')),
    old       TEXT,
    new       TEXT,
    ts        TEXT NOT NULL
);

INSERT INTO ticket_history_new (id, ticket_id, actor_id, field, old, new, ts)
    SELECT id, ticket_id, actor_id, field, old, new, ts FROM ticket_history;

DROP TABLE ticket_history;
ALTER TABLE ticket_history_new RENAME TO ticket_history;
CREATE INDEX idx_history_ticket ON ticket_history(ticket_id, id);

CREATE TABLE milestones (
    id               TEXT PRIMARY KEY,                                   -- ms_...
    project_id       TEXT NOT NULL REFERENCES projects(id),
    number           INTEGER NOT NULL CHECK (number >= 1),
    title            TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
    description_json TEXT,
    description_text TEXT NOT NULL DEFAULT '',
    state            TEXT NOT NULL DEFAULT 'planned' CHECK (state IN ('planned', 'active', 'done', 'cancelled')),
    -- Exactly YYYY-MM-DD (ASCII digits, years 0001-9999) and a real calendar date. SQLite's date() normalises an
    -- impossible day (2026-02-30 -> 2026-03-02) and returns NULL for junk, so the value must survive date()
    -- unchanged; `IS` (not `=`) because a NULL check result would pass. The GLOB refuses every other shape (a sign,
    -- a time, spaces, short parts). The DTO validates first: this is the last line of defence.
    target_date      TEXT CHECK (target_date IS NULL OR (
                         target_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                         AND target_date >= '0001-01-01'
                         AND date(target_date) IS target_date)),
    position         REAL NOT NULL DEFAULT 0,
    owner_id         TEXT REFERENCES principals(id),                     -- the milestone lead; default recipient
    created_by       TEXT NOT NULL REFERENCES principals(id),
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    started_at       TEXT,
    completed_at     TEXT,
    archived_at      TEXT,
    archived_by      TEXT REFERENCES principals(id),
    revision         INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    UNIQUE (project_id, number),
    CHECK ((state IN ('done', 'cancelled')) = (completed_at IS NOT NULL)),
    -- only a finished milestone can be archived (restoring clears archived_at and keeps the state)
    CHECK (archived_at IS NULL OR state IN ('done', 'cancelled'))
);
CREATE INDEX idx_milestones_project ON milestones(project_id, archived_at, position);
ALTER TABLE projects ADD COLUMN next_milestone_number INTEGER NOT NULL DEFAULT 1 CHECK (next_milestone_number >= 1);

ALTER TABLE tickets ADD COLUMN milestone_id TEXT REFERENCES milestones(id);
ALTER TABLE tickets ADD COLUMN held_at TEXT;                               -- prepared: routes nothing
CREATE INDEX idx_tickets_milestone ON tickets(milestone_id, status) WHERE milestone_id IS NOT NULL;
CREATE INDEX idx_tickets_held ON tickets(project_id) WHERE held_at IS NOT NULL;

-- A ticket belongs only to a milestone of ITS OWN project. `ALTER TABLE ADD COLUMN` cannot add the composite foreign key
-- (milestone_id, project_id) -> milestones(id, project_id) and rebuilding `tickets` for it would be far riskier, so
-- triggers enforce the same rule on every path: a ticket gets a milestone (insert or update), a ticket changes
-- project while it has one, and a milestone changes project (update, or insert / replace under its id) while it has members.
CREATE TRIGGER trg_tickets_milestone_project_ins BEFORE INSERT ON tickets
WHEN NEW.milestone_id IS NOT NULL
 AND (SELECT project_id FROM milestones WHERE id = NEW.milestone_id) IS NOT NEW.project_id
BEGIN
    SELECT RAISE(ABORT, 'milestone_project_mismatch');
END;
CREATE TRIGGER trg_tickets_milestone_project_upd BEFORE UPDATE OF milestone_id, project_id ON tickets
WHEN NEW.milestone_id IS NOT NULL
 AND (SELECT project_id FROM milestones WHERE id = NEW.milestone_id) IS NOT NEW.project_id
BEGIN
    SELECT RAISE(ABORT, 'milestone_project_mismatch');
END;
-- INSERT OR REPLACE deletes the old row and inserts a new one under the same id: that is an INSERT, and the tickets that
-- point at the id would silently follow it into another project. An id that tickets use keeps its project.
CREATE TRIGGER trg_milestones_project_ins BEFORE INSERT ON milestones
WHEN EXISTS (SELECT 1 FROM tickets WHERE milestone_id = NEW.id AND project_id IS NOT NEW.project_id)
BEGIN
    SELECT RAISE(ABORT, 'milestone_project_mismatch');
END;
CREATE TRIGGER trg_milestones_project_upd BEFORE UPDATE OF project_id ON milestones
WHEN NEW.project_id IS NOT OLD.project_id
 AND EXISTS (SELECT 1 FROM tickets WHERE milestone_id = NEW.id)
BEGIN
    SELECT RAISE(ABORT, 'milestone_project_mismatch');
END;

-- Membership discovery: one row per 'milestone' history row, written in the same transaction.
CREATE TABLE milestone_members_log (
    history_id   INTEGER PRIMARY KEY REFERENCES ticket_history(id),
    milestone_id TEXT NOT NULL REFERENCES milestones(id),
    ticket_id    TEXT NOT NULL REFERENCES tickets(id),
    op           TEXT NOT NULL CHECK (op IN ('attach', 'detach')),
    reason       TEXT CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 200)
);
CREATE INDEX idx_members_log_ms ON milestone_members_log(milestone_id, history_id);

-- Hand-offs: idempotent per (milestone, request id), the request hash detects a changed body under the same id.
CREATE TABLE milestone_handoffs (
    id           TEXT PRIMARY KEY,                                       -- mh_...
    milestone_id TEXT NOT NULL REFERENCES milestones(id),
    recipient_id TEXT NOT NULL REFERENCES principals(id),
    request_id   TEXT NOT NULL CHECK (length(request_id) BETWEEN 8 AND 64),
    request_hash TEXT NOT NULL,                                          -- sha256 of the canonical body
    result_json  TEXT NOT NULL CHECK (json_valid(result_json)),
    created_by   TEXT NOT NULL REFERENCES principals(id),
    created_at   TEXT NOT NULL,
    withdrawn_at TEXT,
    withdrawn_by TEXT REFERENCES principals(id),
    UNIQUE (milestone_id, request_id)
);
CREATE TABLE milestone_handoff_tickets (
    handoff_id      TEXT NOT NULL REFERENCES milestone_handoffs(id),
    ticket_id       TEXT NOT NULL REFERENCES tickets(id),
    event_seq       INTEGER NOT NULL REFERENCES events(seq),
    delivery_id     TEXT REFERENCES deliveries(id),       -- NULL only for a smoke ticket (no delivery by rule)
    version_before  INTEGER NOT NULL,
    version_after   INTEGER NOT NULL,
    status_before   TEXT NOT NULL,
    position_before REAL NOT NULL,
    assignee_before TEXT REFERENCES principals(id),
    held_before     TEXT,
    PRIMARY KEY (handoff_id, ticket_id)
) WITHOUT ROWID;
CREATE INDEX idx_handoff_tickets_delivery ON milestone_handoff_tickets(delivery_id);

-- Burn-up cache: rebuildable and versioned by `algo`; the history replay is the truth.
CREATE TABLE milestone_progress_days (
    milestone_id TEXT NOT NULL REFERENCES milestones(id),
    day          TEXT NOT NULL,                                          -- Brussels calendar day
    algo         INTEGER NOT NULL,
    scope        INTEGER NOT NULL CHECK (scope >= 0),
    started      INTEGER NOT NULL CHECK (started >= 0),
    completed    INTEGER NOT NULL CHECK (completed >= 0),
    PRIMARY KEY (milestone_id, day)
) WITHOUT ROWID;
