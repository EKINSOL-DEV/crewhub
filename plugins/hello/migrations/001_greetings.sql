-- One greeting per project. The only table of the hello plugin.
CREATE TABLE p_hello_greetings (
    project_id TEXT PRIMARY KEY REFERENCES projects(id),
    text       TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 200),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL REFERENCES principals(id)
);
