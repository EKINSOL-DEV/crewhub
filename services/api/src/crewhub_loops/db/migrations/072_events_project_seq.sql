-- CL-379: the Automations preview reads a project's NEWEST events (at most SCAN_CAP + 1). Without an index on (project_id, seq) SQLite walks the
-- whole events table backwards and filters, so the work grew with the instance's history, not with the cap (measured: 300k steps for a quiet project
-- beside 100k events of other projects). With this index the query is a range scan that stops after the cap. CREATE only; nothing else in it.
-- (Old events from before Tx.emit filled in project_id have a NULL there and are not among a project's newest events.)
CREATE INDEX idx_events_project_seq ON events(project_id, seq);
