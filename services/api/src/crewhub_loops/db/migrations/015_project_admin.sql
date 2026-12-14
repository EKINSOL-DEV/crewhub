-- CL-26 T42a (P1): project administration. Colour, icon and description on `projects`; `revision` is the aggregate
-- compare-and-swap of a project's fields (and, later, archive and release target); `archived_by` says who archived it.
-- Labels get a `revision` (T45) and become unique case-insensitively per scope: the two unique indexes FAIL LOUDLY when a
-- database already holds two labels whose names differ only in case (the start aborts; nothing is merged silently).
-- `meta` is a small key/value table: `project_order_revision` is the compare-and-swap of the admin project order.
ALTER TABLE projects ADD COLUMN color TEXT CHECK (color IS NULL OR color IN ('coral', 'tangerine', 'circle', 'mist', 'ink'));
ALTER TABLE projects ADD COLUMN icon TEXT;
ALTER TABLE projects ADD COLUMN description TEXT NOT NULL DEFAULT '' CHECK (length(description) <= 500);
ALTER TABLE projects ADD COLUMN revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1);
ALTER TABLE projects ADD COLUMN archived_by TEXT REFERENCES principals(id);

ALTER TABLE labels ADD COLUMN revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1);
CREATE UNIQUE INDEX uq_labels_project_lower ON labels(project_id, lower(name)) WHERE project_id IS NOT NULL;
CREATE UNIQUE INDEX uq_labels_global_lower ON labels(lower(name)) WHERE project_id IS NULL;

CREATE TABLE meta (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
) WITHOUT ROWID;
INSERT INTO meta (key, value, updated_at) VALUES ('project_order_revision', '1', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
