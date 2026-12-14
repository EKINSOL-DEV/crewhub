-- CL-43 O8a: the tutorial (PLAN-onboarding §5, R25). Add-only (one column, two tables, one label, triggers; nothing rebuilt).
--
-- A tutorial run owns a project (`projects.tutorial_run_id`) whose tickets reach no agent and no notification, whatever made them (the web,
-- the CLI, quick-ask, an import script, raw SQL): the guarantee sits in the database, as triggers, because a guard that lives in each
-- domain function is only as good as the next function. The domain code adds the refusals a trigger cannot say well (409 tutorial_locked).
--
--   ticket INSERT into a tutorial project -> joins the run and carries the global labels `smoke` and `tutorial` (same statement, so before
--                                            any routing; routing already skips a `smoke` ticket)
--   ticket moved INTO or OUT OF a tutorial project -> refused (a real ticket moved in would go silent unseen; a run's ticket must stay)
--   delivery or notification INSERT for a ticket of a tutorial project -> ignored (no row)
--   rename or delete of the labels `smoke` / `tutorial` once a run exists -> refused

ALTER TABLE projects ADD COLUMN tutorial_run_id TEXT;

CREATE TABLE tutorial_runs (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL REFERENCES projects(id),
    started_by  TEXT NOT NULL REFERENCES principals(id),
    started_at  TEXT NOT NULL,
    seen_at     TEXT,
    archived_at TEXT
);
-- One open run at a time.
CREATE UNIQUE INDEX uq_tutorial_open_run ON tutorial_runs((1)) WHERE archived_at IS NULL;

CREATE TABLE tutorial_run_tickets (
    run_id    TEXT NOT NULL REFERENCES tutorial_runs(id),
    ticket_id TEXT NOT NULL REFERENCES tickets(id),
    joined_at TEXT NOT NULL,
    seeded    INTEGER NOT NULL DEFAULT 0 CHECK (seeded IN (0, 1)),
    PRIMARY KEY (run_id, ticket_id)
);
CREATE INDEX idx_tutorial_run_tickets_ticket ON tutorial_run_tickets(ticket_id);

-- `tutorial` is a reserved label name like `smoke`: the GLOBAL label of that name is the only one that counts.
INSERT INTO labels (id, project_id, name, color, created_at)
SELECT 'lb_tutorial', NULL, 'tutorial', 'mist', strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE NOT EXISTS (SELECT 1 FROM labels WHERE project_id IS NULL AND lower(name) = 'tutorial');

CREATE TRIGGER trg_tutorial_ticket_join AFTER INSERT ON tickets
WHEN EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id AND p.tutorial_run_id IS NOT NULL)
BEGIN
    INSERT OR IGNORE INTO tutorial_run_tickets (run_id, ticket_id, joined_at, seeded)
    SELECT p.tutorial_run_id, NEW.id, NEW.created_at, 0 FROM projects p WHERE p.id = NEW.project_id;
    INSERT OR IGNORE INTO ticket_labels (ticket_id, label_id)
    SELECT NEW.id, l.id FROM labels l WHERE l.project_id IS NULL AND lower(l.name) IN ('smoke', 'tutorial');
END;

CREATE TRIGGER trg_tutorial_ticket_stays BEFORE UPDATE OF project_id ON tickets
WHEN OLD.project_id IS NOT NEW.project_id
 AND EXISTS (SELECT 1 FROM projects p WHERE p.id IN (OLD.project_id, NEW.project_id) AND p.tutorial_run_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'tutorial_locked');
END;

CREATE TRIGGER trg_tutorial_no_delivery BEFORE INSERT ON deliveries
WHEN (NEW.ticket_id IS NOT NULL
      AND EXISTS (SELECT 1 FROM tickets t JOIN projects p ON p.id = t.project_id
                  WHERE t.id = NEW.ticket_id AND p.tutorial_run_id IS NOT NULL))
  OR (NEW.lane_alert_id IS NOT NULL
      AND EXISTS (SELECT 1 FROM lane_alerts la JOIN tickets t ON t.id = la.ticket_id
                  JOIN projects p ON p.id = t.project_id
                  WHERE la.id = NEW.lane_alert_id AND p.tutorial_run_id IS NOT NULL))
BEGIN
    SELECT RAISE(IGNORE);
END;

CREATE TRIGGER trg_tutorial_no_notification BEFORE INSERT ON notifications
WHEN NEW.ticket_id IS NOT NULL
 AND EXISTS (SELECT 1 FROM tickets t JOIN projects p ON p.id = t.project_id
             WHERE t.id = NEW.ticket_id AND p.tutorial_run_id IS NOT NULL)
BEGIN
    SELECT RAISE(IGNORE);
END;

CREATE TRIGGER trg_tutorial_labels_locked_rename BEFORE UPDATE OF name ON labels
WHEN OLD.project_id IS NULL AND lower(OLD.name) IN ('smoke', 'tutorial') AND NEW.name <> OLD.name
 AND EXISTS (SELECT 1 FROM tutorial_runs)
BEGIN
    SELECT RAISE(ABORT, 'tutorial_locked');
END;

CREATE TRIGGER trg_tutorial_labels_locked_delete BEFORE DELETE ON labels
WHEN OLD.project_id IS NULL AND lower(OLD.name) IN ('smoke', 'tutorial')
 AND EXISTS (SELECT 1 FROM tutorial_runs)
BEGIN
    SELECT RAISE(ABORT, 'tutorial_locked');
END;

-- A real ticket and a tutorial ticket never block each other: a release of the blocker would otherwise wake the real ticket's agent
-- (or, on removal, write to it).
CREATE TRIGGER trg_tutorial_relation_stays_inside BEFORE INSERT ON ticket_relations
WHEN (SELECT p.tutorial_run_id IS NOT NULL FROM tickets t JOIN projects p ON p.id = t.project_id WHERE t.id = NEW.blocker_id)
   IS NOT (SELECT p.tutorial_run_id IS NOT NULL FROM tickets t JOIN projects p ON p.id = t.project_id WHERE t.id = NEW.blocked_id)
BEGIN
    SELECT RAISE(ABORT, 'tutorial_locked');
END;

-- The sample project goes away only with its run (DELETE /api/tutorial closes the run first).
CREATE TRIGGER trg_tutorial_project_stays BEFORE UPDATE OF archived_at ON projects
WHEN OLD.tutorial_run_id IS NOT NULL AND OLD.archived_at IS NULL AND NEW.archived_at IS NOT NULL
 AND EXISTS (SELECT 1 FROM tutorial_runs r WHERE r.id = OLD.tutorial_run_id AND r.archived_at IS NULL)
BEGIN
    SELECT RAISE(ABORT, 'tutorial_locked');
END;

-- Nothing of the tutorial is for an agent: not as assignee, not as the one a ticket waits on.
CREATE TRIGGER trg_tutorial_no_agent_insert BEFORE INSERT ON tickets
WHEN EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id AND p.tutorial_run_id IS NOT NULL)
 AND EXISTS (SELECT 1 FROM principals q WHERE q.id IN (NEW.assignee_id, NEW.waiting_on_id) AND q.kind = 'agent')
BEGIN
    SELECT RAISE(ABORT, 'tutorial_locked');
END;

CREATE TRIGGER trg_tutorial_no_agent_update BEFORE UPDATE OF assignee_id, waiting_on_id ON tickets
WHEN EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id AND p.tutorial_run_id IS NOT NULL)
 AND EXISTS (SELECT 1 FROM principals q WHERE q.id IN (NEW.assignee_id, NEW.waiting_on_id) AND q.kind = 'agent')
BEGIN
    SELECT RAISE(ABORT, 'tutorial_locked');
END;

-- A removed tutorial stays removed: its project is not restored (a ticket would join an archived run).
CREATE TRIGGER trg_tutorial_project_not_restored BEFORE UPDATE OF archived_at ON projects
WHEN OLD.tutorial_run_id IS NOT NULL AND OLD.archived_at IS NOT NULL AND NEW.archived_at IS NULL
BEGIN
    SELECT RAISE(ABORT, 'tutorial_locked');
END;
