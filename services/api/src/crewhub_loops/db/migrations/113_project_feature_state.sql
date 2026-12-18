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
-- THE START REFUSES, ON PURPOSE, in one case (the batch is rolled back, `user_version` stays 112, the previous release still starts):
--   a dangling source row (a project_id or updated_by without its parent): the copy is a NEW foreign key the runner has not seen, and it refuses
--   new violations. The operator reads `PRAGMA foreign_key_check` for the four source tables on a copy, repairs or removes the dangling row, retries.
--
-- A PLUGIN ROW WITH A BUILT-IN ID (releases, milestones, release-report, watchdog-nudge, deploy, automations, scheduled-tasks) is SKIPPED, by the
-- backfill and by the triggers (the view leaves it out). It never overwrites a built-in's row and never refuses the start. The plugin loader already
-- refuses to load such a plugin, so the row is dead; the compare flags it (`reserved_plugin_id`, the loader's wider set of reserved IDs).
--
-- A CHANGE OF A ROW'S IDENTITY (its project_id, its key or plugin_id, or a move out of the mirrored set: a key outside the five, a NULL project_id)
-- removes the mirror row of the OLD identity (an AFTER UPDATE trigger, so an `UPDATE OR IGNORE` that the source skips removes nothing, and only when no source row still holds that identity)
-- and the insert/update trigger upserts the new one. The removal only deletes from the new table. A DELETE of an old row is not copied (no writer deletes one).
--
-- AFTER A TABLE REBUILD of one of the four old tables SQLite drops the triggers of that table with it, and a rename re-parses the view, which names all
-- four tables: the rebuilding migration first drops the views `legacy_feature_state` and `legacy_feature_key`, and after the rename creates them and that table's three
-- triggers again. `missing_triggers()` in domain/feature_state_store.py lists any of the twelve that is absent, and a test fails on it.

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

-- THE MAPPING, once: `legacy_feature_key` (the five keys and their IDs) and `legacy_feature_state` (what the four sources say, in the new table's shape). `source` and `source_key` say which row of which table it is (the
-- triggers pick their one row by them). Only the five on/off keys of `project_features` (it also holds project rules and numbers).
CREATE VIEW legacy_feature_key AS
SELECT 'releases' AS key, 'releases' AS feature_id
UNION ALL SELECT 'milestones', 'milestones'
UNION ALL SELECT 'release_report', 'release-report'
UNION ALL SELECT 'watchdog_nudge', 'watchdog-nudge'
UNION ALL SELECT 'deploy', 'deploy';

CREATE VIEW legacy_feature_state AS
SELECT f.project_id AS project_id,
       k.feature_id AS feature_id,
       CASE json_type(f.value)
           WHEN 'true' THEN 1 WHEN 'false' THEN 0 WHEN 'null' THEN 0
           WHEN 'integer' THEN json_extract(f.value, '$') <> 0
           WHEN 'real' THEN json_extract(f.value, '$') <> 0
           WHEN 'text' THEN json_extract(f.value, '$') <> ''
           ELSE EXISTS (SELECT 1 FROM json_each(f.value))
       END AS enabled,
       f.revision AS revision, f.updated_at AS updated_at, f.updated_by AS updated_by,
       'project_features' AS source, f.key AS source_key
  FROM project_features f JOIN legacy_feature_key k ON k.key = f.key
UNION ALL
SELECT project_id, 'automations', enabled, version, updated_at, updated_by, 'automation_settings', NULL
  FROM automation_settings WHERE project_id IS NOT NULL
UNION ALL
SELECT project_id, 'scheduled-tasks', enabled, version, updated_at, updated_by, 'scheduled_tasks_settings', NULL
  FROM scheduled_tasks_settings WHERE project_id IS NOT NULL
UNION ALL
SELECT project_id, plugin_id, enabled, revision, updated_at, updated_by, 'project_plugins', plugin_id
  FROM project_plugins
 WHERE plugin_id NOT IN ('releases', 'milestones', 'release-report', 'watchdog-nudge', 'deploy', 'automations', 'scheduled-tasks');

-- the backfill: a collision of two sources on one ID fails on the primary key, inside this transaction
INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
SELECT project_id, feature_id, enabled, revision, updated_at, updated_by FROM legacy_feature_state;

-- the triggers: after every insert and update of a source row, its one row is derived again from the view and upserted (never a failure on a
-- row of an earlier write)
-- a change of identity: after the update really happened (an `UPDATE OR IGNORE` that is skipped fires nothing), the OLD identity's mirror row goes,
-- unless a source row still holds that identity. A key outside the five, a NULL project_id and a plugin row with a built-in ID never had a mirror row.
CREATE TRIGGER project_feature_state_features_move AFTER UPDATE ON project_features
WHEN OLD.project_id IS NOT NEW.project_id OR OLD.key IS NOT NEW.key
BEGIN
    DELETE FROM project_feature_state
     WHERE project_id = OLD.project_id
       AND feature_id = (SELECT feature_id FROM legacy_feature_key WHERE key = OLD.key)
       AND NOT EXISTS (SELECT 1 FROM project_features WHERE project_id = OLD.project_id AND key = OLD.key);
END;

CREATE TRIGGER project_feature_state_plugins_move AFTER UPDATE ON project_plugins
WHEN (OLD.project_id IS NOT NEW.project_id OR OLD.plugin_id IS NOT NEW.plugin_id)
 AND OLD.plugin_id NOT IN ('releases', 'milestones', 'release-report', 'watchdog-nudge', 'deploy', 'automations', 'scheduled-tasks')
BEGIN
    DELETE FROM project_feature_state
     WHERE project_id = OLD.project_id AND feature_id = OLD.plugin_id
       AND NOT EXISTS (SELECT 1 FROM project_plugins WHERE project_id = OLD.project_id AND plugin_id = OLD.plugin_id);
END;

CREATE TRIGGER project_feature_state_automations_move AFTER UPDATE ON automation_settings
WHEN OLD.project_id IS NOT NEW.project_id AND OLD.project_id IS NOT NULL
BEGIN
    DELETE FROM project_feature_state
     WHERE project_id = OLD.project_id AND feature_id = 'automations'
       AND NOT EXISTS (SELECT 1 FROM automation_settings WHERE project_id = OLD.project_id);
END;

CREATE TRIGGER project_feature_state_scheduled_move AFTER UPDATE ON scheduled_tasks_settings
WHEN OLD.project_id IS NOT NEW.project_id AND OLD.project_id IS NOT NULL
BEGIN
    DELETE FROM project_feature_state
     WHERE project_id = OLD.project_id AND feature_id = 'scheduled-tasks'
       AND NOT EXISTS (SELECT 1 FROM scheduled_tasks_settings WHERE project_id = OLD.project_id);
END;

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

