-- The project switch of scheduled tasks gets ONE home: `project_feature_state`, which holds it already
-- (migration 113). The old settings table stays as it is, but nothing follows it any more.
-- NOT a migration yet: `rehearse.py` runs it on a copy. It becomes a core migration in the release
-- that also reads and writes the switch in its one home (every reader of `scheduled_tasks_settings`,
-- and the compare of the old and the new side, which then knows nine triggers instead of twelve).
DROP TRIGGER project_feature_state_scheduled_move;
DROP TRIGGER project_feature_state_scheduled_ins;
DROP TRIGGER project_feature_state_scheduled_upd;
DROP VIEW legacy_feature_state;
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
SELECT project_id, plugin_id, enabled, revision, updated_at, updated_by, 'project_plugins', plugin_id
  FROM project_plugins
 WHERE plugin_id NOT IN ('releases', 'milestones', 'release-report', 'watchdog-nudge', 'deploy', 'automations', 'scheduled-tasks');
