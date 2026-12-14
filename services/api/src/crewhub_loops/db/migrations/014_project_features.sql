-- CL-21 R6b (migration 014): a generic per-project feature store (plan A1 row 2). One row per (project, key); the keys that exist, their
-- types and defaults live in code (`domain/features.py`), a key without a row means "the default", at revision 0.
-- `value` is JSON; `revision` is the compare-and-swap counter of PUT /api/projects/{slug}/features.
CREATE TABLE project_features (
    project_id  TEXT NOT NULL REFERENCES projects(id),
    key         TEXT NOT NULL CHECK (length(key) BETWEEN 1 AND 40 AND key NOT GLOB '*[^a-z0-9_-]*'),
    value       TEXT NOT NULL CHECK (json_valid(value)),
    revision    INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    updated_at  TEXT NOT NULL,
    updated_by  TEXT NOT NULL REFERENCES principals(id),
    PRIMARY KEY (project_id, key)
) WITHOUT ROWID;
