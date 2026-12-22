-- Both early scans and the due pass look up assigned Planned tickets by
-- project and time. The query still orders all selected projects together.
CREATE INDEX idx_tickets_planned_time ON tickets (project_id, status_changed_at, id)
WHERE status = 'planned' AND archived_at IS NULL AND held_at IS NULL AND assignee_id IS NOT NULL;
