-- CL-851 (parts 6a and 6b of the feature state store). ADD-ONLY: CREATE TABLE, CREATE INDEX, CREATE VIEW, CREATE TRIGGER and one
-- INSERT ... SELECT. No old table or column is touched, and nothing reads the new table yet; the old tables stay the truth. One migration =
-- one transaction (db/migrate.py), so the table is made equal to its four sources and kept equal from the same moment.
--
-- ONE ROW per (project, feature ID) for every project switch: the five on/off keys of `project_features`, the automations and
-- scheduled-tasks switches, and the plugin switches. A feature without a row has never been set (no row is invented; an explicit off stays an
-- explicit off). `revision` is the source's revision (`version` for automations and scheduled tasks).
--
-- THE MEANING OF "ON" (one definition, in the view below): the truthiness of the catalogue's own reader (`features._state`: `bool(json.loads(value))`),
-- always stored as 0 or 1. `true`, a non-zero number and a non-empty string or array/object are on; `false`, `null`, 0, "" , [] and {} are off. (The
-- engines keep their own readers until steps 14 to 17: the watchdog reads `is True`, a sweep reads `= 1`, the release notes read `= 'true'`; on every
-- value a validated writer stores, they agree.)
--
-- CONSTRAINTS, each no stricter than its source column, so a trigger never fails on data a source allows:
--   project_id  NOT NULL REFERENCES projects   = NOT NULL and a foreign key in project_features and project_plugins. The two settings tables declare
--               `project_id TEXT PRIMARY KEY` in a rowid table, which SQLite lets hold NULL; no reader ever reads such a row, so the view and the
--               triggers SKIP a NULL project_id (the copy stays faithful, the constraint is not made weaker than the readers' world)
--   feature_id  2..24 chars of [a-z0-9-]       = project_plugins.plugin_id's own CHECK; the built-in IDs are fixed literals of 14 chars or less
--   enabled     NOT NULL, no CHECK              = written only by the view's expression, which is always 0 or 1
--   revision    NOT NULL, no CHECK              = the two settings tables' `version` has no CHECK (the other two: >= 1)
--   updated_at  NOT NULL                        = NOT NULL in all four
--   updated_by  NOT NULL REFERENCES principals  = NOT NULL and a foreign key in all four
--
-- THE START REFUSES, ON PURPOSE, in two cases (the batch is rolled back, `user_version` stays 112, the previous release still starts):
--   1. a dangling source row (a project_id or updated_by without its parent): the copy is a NEW foreign key the runner has not seen, and it refuses
--      new violations. The operator reads `PRAGMA foreign_key_check` for the four source tables on a copy, repairs or removes the dangling row, retries.
--   2. a `project_plugins` row whose plugin ID equals a built-in feature ID: it collides on the primary key with the built-in's row of the same
--      project. The operator reads `SELECT plugin_id FROM project_plugins` on a copy and renames or removes the row, retries.
-- (The plugin loader already refuses to load a plugin with a built-in ID.)
--
-- AFTER A TABLE REBUILD of one of the four old tables SQLite drops the triggers of that table with it: the rebuilding migration must create
-- them again. `missing_triggers()` in domain/feature_state_store.py lists any of the eight that is absent, and a test fails on it.
-- Deletes of an old row are not copied (no writer deletes one; the compare reports it).

CREATE TABLE project_feature_state (
    project_id TEXT NOT NULL REFERENCES projects(id),
    feature_id TEXT NOT NULL CHECK (length(feature_id) BETWEEN 2 AND 24 AND feature_id NOT GLOB '*[^a-z0-9-]*'),
    enabled    INTEGER NOT NULL,
    revision   INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL REFERENCES principals(id),
    PRIMARY KEY (project_id, feature_id)
) WITHOUT ROWID;

-- the feature across projects (which projects have it on)
CREATE INDEX project_feature_state_feature ON project_feature_state (feature_id, enabled);

-- THE MAPPING, once: what the four sources say, in the new table's shape. `source` and `source_key` say which row of which table it is (the
-- triggers pick their one row by them). Only the five on/off keys of `project_features` (it also holds project rules and numbers).
CREATE VIEW legacy_feature_state AS
SELECT project_id,
       CASE key WHEN 'release_report' THEN 'release-report' WHEN 'watchdog_nudge' THEN 'watchdog-nudge' ELSE key END AS feature_id,
       CASE json_type(value)
           WHEN 'true' THEN 1 WHEN 'false' THEN 0 WHEN 'null' THEN 0
           WHEN 'integer' THEN json_extract(value, '$') <> 0
           WHEN 'real' THEN json_extract(value, '$') <> 0
           WHEN 'text' THEN json_extract(value, '$') <> ''
           ELSE EXISTS (SELECT 1 FROM json_each(value))
       END AS enabled,
       revision, updated_at, updated_by, 'project_features' AS source, key AS source_key
  FROM project_features
 WHERE key IN ('releases', 'milestones', 'release_report', 'watchdog_nudge', 'deploy')
UNION ALL
SELECT project_id, 'automations', enabled, version, updated_at, updated_by, 'automation_settings', NULL
  FROM automation_settings WHERE project_id IS NOT NULL
UNION ALL
SELECT project_id, 'scheduled-tasks', enabled, version, updated_at, updated_by, 'scheduled_tasks_settings', NULL
  FROM scheduled_tasks_settings WHERE project_id IS NOT NULL
UNION ALL
SELECT project_id, plugin_id, enabled, revision, updated_at, updated_by, 'project_plugins', plugin_id
  FROM project_plugins;

-- the backfill: a collision of two sources on one ID fails on the primary key, inside this transaction
INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
SELECT project_id, feature_id, enabled, revision, updated_at, updated_by FROM legacy_feature_state;

-- the triggers: after every insert and update of a source row, its one row is derived again from the view and upserted (never a failure on a
-- row of an earlier write)
CREATE TRIGGER project_feature_state_features_ins AFTER INSERT ON project_features
WHEN NEW.key IN ('releases', 'milestones', 'release_report', 'watchdog_nudge', 'deploy')
BEGIN
    INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
    SELECT project_id, feature_id, enabled, revision, updated_at, updated_by FROM legacy_feature_state
     WHERE source = 'project_features' AND project_id = NEW.project_id AND source_key = NEW.key
    ON CONFLICT (project_id, feature_id) DO UPDATE SET
        enabled = excluded.enabled, revision = excluded.revision, updated_at = excluded.updated_at, updated_by = excluded.updated_by;
END;

CREATE TRIGGER project_feature_state_features_upd AFTER UPDATE ON project_features
WHEN NEW.key IN ('releases', 'milestones', 'release_report', 'watchdog_nudge', 'deploy')
BEGIN
    INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
    SELECT project_id, feature_id, enabled, revision, updated_at, updated_by FROM legacy_feature_state
     WHERE source = 'project_features' AND project_id = NEW.project_id AND source_key = NEW.key
    ON CONFLICT (project_id, feature_id) DO UPDATE SET
        enabled = excluded.enabled, revision = excluded.revision, updated_at = excluded.updated_at, updated_by = excluded.updated_by;
END;

CREATE TRIGGER project_feature_state_plugins_ins AFTER INSERT ON project_plugins
BEGIN
    INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
    SELECT project_id, feature_id, enabled, revision, updated_at, updated_by FROM legacy_feature_state
     WHERE source = 'project_plugins' AND project_id = NEW.project_id AND source_key = NEW.plugin_id
    ON CONFLICT (project_id, feature_id) DO UPDATE SET
        enabled = excluded.enabled, revision = excluded.revision, updated_at = excluded.updated_at, updated_by = excluded.updated_by;
END;

CREATE TRIGGER project_feature_state_plugins_upd AFTER UPDATE ON project_plugins
BEGIN
    INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
    SELECT project_id, feature_id, enabled, revision, updated_at, updated_by FROM legacy_feature_state
     WHERE source = 'project_plugins' AND project_id = NEW.project_id AND source_key = NEW.plugin_id
    ON CONFLICT (project_id, feature_id) DO UPDATE SET
        enabled = excluded.enabled, revision = excluded.revision, updated_at = excluded.updated_at, updated_by = excluded.updated_by;
END;

CREATE TRIGGER project_feature_state_automations_ins AFTER INSERT ON automation_settings
WHEN NEW.project_id IS NOT NULL
BEGIN
    INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
    SELECT project_id, feature_id, enabled, revision, updated_at, updated_by FROM legacy_feature_state
     WHERE source = 'automation_settings' AND project_id = NEW.project_id AND TRUE
    ON CONFLICT (project_id, feature_id) DO UPDATE SET
        enabled = excluded.enabled, revision = excluded.revision, updated_at = excluded.updated_at, updated_by = excluded.updated_by;
END;

CREATE TRIGGER project_feature_state_automations_upd AFTER UPDATE ON automation_settings
WHEN NEW.project_id IS NOT NULL
BEGIN
    INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
    SELECT project_id, feature_id, enabled, revision, updated_at, updated_by FROM legacy_feature_state
     WHERE source = 'automation_settings' AND project_id = NEW.project_id AND TRUE
    ON CONFLICT (project_id, feature_id) DO UPDATE SET
        enabled = excluded.enabled, revision = excluded.revision, updated_at = excluded.updated_at, updated_by = excluded.updated_by;
END;

CREATE TRIGGER project_feature_state_scheduled_ins AFTER INSERT ON scheduled_tasks_settings
WHEN NEW.project_id IS NOT NULL
BEGIN
    INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
    SELECT project_id, feature_id, enabled, revision, updated_at, updated_by FROM legacy_feature_state
     WHERE source = 'scheduled_tasks_settings' AND project_id = NEW.project_id AND TRUE
    ON CONFLICT (project_id, feature_id) DO UPDATE SET
        enabled = excluded.enabled, revision = excluded.revision, updated_at = excluded.updated_at, updated_by = excluded.updated_by;
END;

CREATE TRIGGER project_feature_state_scheduled_upd AFTER UPDATE ON scheduled_tasks_settings
WHEN NEW.project_id IS NOT NULL
BEGIN
    INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
    SELECT project_id, feature_id, enabled, revision, updated_at, updated_by FROM legacy_feature_state
     WHERE source = 'scheduled_tasks_settings' AND project_id = NEW.project_id AND TRUE
    ON CONFLICT (project_id, feature_id) DO UPDATE SET
        enabled = excluded.enabled, revision = excluded.revision, updated_at = excluded.updated_at, updated_by = excluded.updated_by;
END;

