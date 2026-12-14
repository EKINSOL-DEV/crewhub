-- CL-27 W5: `smoke` becomes a reserved label name (a project cannot create one), so the GLOBAL `smoke` label must
-- exist on every database: the smoke tests (scripts/smoke.sh) label their tickets with it, and routing never delivers
-- a ticket that carries it. Inserted only when no global label of that name exists (case-insensitive, like the
-- unique index of 015). A project label that already has the name is left alone.
INSERT INTO labels (id, project_id, name, color, created_at)
SELECT 'lb_smoke', NULL, 'smoke', 'mist', strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE NOT EXISTS (SELECT 1 FROM labels WHERE project_id IS NULL AND lower(name) = 'smoke');
