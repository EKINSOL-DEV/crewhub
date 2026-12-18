-- CL-851 (part 6a of the feature state store). Add-only: CREATE TABLE, CREATE INDEX and INSERT ... SELECT. No old table or column is
-- touched, and nothing reads the new table yet; the old tables stay the truth.
--
-- One row per (project, feature ID) for every project switch of a feature: the five on/off keys of `project_features`, the automations and
-- scheduled-tasks switches, and the plugin switches. Every constraint is no stricter than its source column (the triggers of the next
-- part must never fail on data a source allows):
--   project_id  NOT NULL REFERENCES projects      = every source's project_id (all four are NOT NULL and a foreign key to projects)
--   feature_id  2..24 chars of [a-z0-9-]          = project_plugins.plugin_id's own CHECK; the built-in IDs are fixed literals of 14 chars or less
--   enabled     NOT NULL, NO CHECK                = automation_settings / scheduled_tasks_settings have a 0/1 CHECK, project_features.value has only json_valid
--   revision    NOT NULL, NO CHECK                = automation_settings.version and scheduled_tasks_settings.version have no CHECK (the other two: >= 1)
--   updated_at  NOT NULL                          = NOT NULL in all four
--   updated_by  NOT NULL REFERENCES principals    = NOT NULL and a foreign key in all four
-- A feature without a row has never been set (no row is invented for it; an explicit off stays an explicit off). `revision` is the source's revision (`version` for automations and scheduled tasks).
CREATE TABLE project_feature_state (
    project_id TEXT NOT NULL REFERENCES projects(id),
    feature_id TEXT NOT NULL CHECK (length(feature_id) BETWEEN 2 AND 24 AND feature_id NOT GLOB '*[^a-z0-9-]*'),
    enabled    INTEGER NOT NULL,
    revision   INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL REFERENCES principals(id),
    PRIMARY KEY (project_id, feature_id)
) WITHOUT ROWID;

-- The backfill (analysis 4.4). The ID of a key is `feature_inventory.feature_id` (the same literals; the comparison test proves it).
-- Only the five on/off keys: `project_features` also holds project rules and numbers, which are not switches.
-- A collision of two sources on one ID fails on the primary key, inside this one transaction, and the start is refused.
INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
SELECT project_id,
       CASE key WHEN 'release_report' THEN 'release-report' WHEN 'watchdog_nudge' THEN 'watchdog-nudge' ELSE key END,
       COALESCE(json_extract(value, '$'), 0), revision, updated_at, updated_by
  FROM project_features
 WHERE key IN ('releases', 'milestones', 'release_report', 'watchdog_nudge', 'deploy');

INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
SELECT project_id, 'automations', enabled, version, updated_at, updated_by FROM automation_settings;

INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
SELECT project_id, 'scheduled-tasks', enabled, version, updated_at, updated_by FROM scheduled_tasks_settings;

INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at, updated_by)
SELECT project_id, plugin_id, enabled, revision, updated_at, updated_by FROM project_plugins;

-- the feature across projects (which projects have it on)
CREATE INDEX project_feature_state_feature ON project_feature_state (feature_id, enabled);
