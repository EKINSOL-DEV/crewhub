-- CL-501 S1: one unanswered host task per plugin per host PER TASK NAME, not one per plugin per host (note docs/notes/cl501-git-tab.md §4.3).
-- Recreate the unique index on open tasks to include the task name. No table is rebuilt and no rows change.
-- The Bitbucket plugin has only one task name, so it still allows one
-- open task per host. `domain/host_tasks.py` looks up open tasks by (plugin, host, task).
DROP INDEX idx_host_tasks_open;
CREATE UNIQUE INDEX idx_host_tasks_open ON host_tasks(plugin, host_id, task) WHERE state <> 'answered';
