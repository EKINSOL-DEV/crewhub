CREATE TABLE p_intake_texts (
    id INTEGER PRIMARY KEY CHECK (id > 0),
    project_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (typeof(revision) = 'integer' AND revision > 0),
    field TEXT NOT NULL CHECK (field IN ('title', 'body', 'reason', 'quotes')),
    text TEXT NOT NULL CHECK (typeof(text) = 'text'),
    UNIQUE (project_id, request_id, revision, field)
);

CREATE TABLE p_intake_file_names (
    id INTEGER PRIMARY KEY CHECK (id > 0),
    project_id TEXT NOT NULL,
    file_id TEXT NOT NULL,
    filename TEXT NOT NULL CHECK (typeof(filename) = 'text' AND length(filename) BETWEEN 1 AND 200),
    UNIQUE (project_id, file_id)
);

CREATE TABLE p_intake_removals (
    project_id TEXT NOT NULL,
    removal_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    what TEXT NOT NULL CHECK (what IN ('text', 'file')),
    through INTEGER NOT NULL CHECK (typeof(through) = 'integer' AND through > 0),
    file_id TEXT,
    storage_key TEXT,
    actor_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, removal_id),
    CHECK ((what = 'file') = (file_id IS NOT NULL) AND (what = 'file') = (storage_key IS NOT NULL))
) WITHOUT ROWID;
