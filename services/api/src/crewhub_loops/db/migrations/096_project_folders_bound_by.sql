-- CL-514: a person's choice of the computer that holds a project's folders. `projects.folders_bound_by` is 'owner'
-- once an owner or admin chose (a computer, or "No computer" = `folders_host_id` NULL); NULL = nobody chose, so the
-- local host's first folder report may still bind the project. A report never changes a project that is 'owner'-bound.
-- Add-only (one nullable column).

ALTER TABLE projects ADD COLUMN folders_bound_by TEXT CHECK (folders_bound_by IS NULL OR folders_bound_by = 'owner');
