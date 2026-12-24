CREATE TABLE p_intake_requests (
    project_id TEXT NOT NULL,
    request_id TEXT NOT NULL CHECK (length(request_id) BETWEEN 1 AND 128 AND request_id NOT LIKE '@%'),
    number INTEGER NOT NULL CHECK (typeof(number) = 'integer' AND number > 0),
    PRIMARY KEY (project_id, request_id),
    UNIQUE (project_id, number)
) WITHOUT ROWID;

CREATE TABLE p_intake_history (
    project_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    stream_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (typeof(revision) = 'integer' AND revision > 0),
    kind TEXT NOT NULL CHECK (kind IN (
        'submit', 'reply', 'assess', 'correct', 'confirm_correction', 'ask', 'escalate',
        'sensitive_review', 'accept', 'decline', 'withdraw', 'retract',
        'publish_policy', 'publish_prompt'
    )),
    actor_id TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload) AND json_type(payload) = 'object'),
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, event_id),
    UNIQUE (project_id, stream_id, revision)
) WITHOUT ROWID;

CREATE TABLE p_intake_files (
    project_id TEXT NOT NULL,
    file_id TEXT NOT NULL,
    uploader_id TEXT NOT NULL,
    filename TEXT NOT NULL CHECK (length(filename) BETWEEN 1 AND 200),
    mime TEXT NOT NULL,
    size INTEGER NOT NULL CHECK (typeof(size) = 'integer' AND size > 0),
    sha256 TEXT NOT NULL,
    storage_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    request_id TEXT,
    revision INTEGER CHECK (revision IS NULL OR (typeof(revision) = 'integer' AND revision > 0)),
    sent_at TEXT,
    PRIMARY KEY (project_id, file_id),
    CHECK ((request_id IS NULL) = (revision IS NULL) AND (request_id IS NULL) = (sent_at IS NULL))
) WITHOUT ROWID;
