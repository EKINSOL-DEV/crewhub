-- CL-969: Threads: per project a list of conversations, each with a title and the messages below it.
-- ADD-ONLY: three tables and three indexes. No existing row changes, no table or trigger is made again, and all three tables start EMPTY.
--   * tables of their own, not `comments` and not `dm_messages`: nothing that confirms, approves or answers a card reads them.
--   * a message is numbered inside its thread; the writer takes MAX(number) + 1 inside its own write transaction. That is also how far somebody has read.
--   * UNIQUE (author_id, client_id): what a program sends again after a lost connection is saved once.
--   * closed_at and closed_by are for closing a thread. Nothing removes a thread or a message.
--   * an admin can erase a text for good: then it is empty, and the row says who did it and when. The row stays, so what is sent again is not saved again.
--   * the index on `events` counts, beside `idx_events_written` of 134, what an external bot writes in an hour (`domain/external_limits.py`).
--     134's trigger stays as it is: a build that does not know these tables has no road that writes a message, so there is nothing there to count.
CREATE TABLE threads (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(id),
    title           TEXT NOT NULL,
    author_id       TEXT NOT NULL REFERENCES principals(id),
    created_at      TEXT NOT NULL,
    last_message_at TEXT NOT NULL,
    closed_at       TEXT,
    closed_by       TEXT REFERENCES principals(id),
    title_erased_at TEXT,
    title_erased_by TEXT REFERENCES principals(id),
    CHECK ((closed_at IS NULL) = (closed_by IS NULL)),
    CHECK ((title_erased_at IS NULL) = (title_erased_by IS NULL)),
    CHECK (CASE WHEN title_erased_at IS NULL THEN length(title) BETWEEN 1 AND 100 ELSE title = '' END)
);
CREATE INDEX idx_threads_project ON threads(project_id, last_message_at);

CREATE TABLE thread_messages (
    thread_id  TEXT NOT NULL REFERENCES threads(id),
    number     INTEGER NOT NULL CHECK (number >= 1),
    author_id  TEXT NOT NULL REFERENCES principals(id),      -- from the key or the login, never from the text
    client_id  TEXT NOT NULL,                                -- the sender's own id of this message
    spoken     TEXT NOT NULL,                                -- what is read aloud, at most 300 characters
    longer     TEXT NOT NULL DEFAULT '',                     -- the rest, read only when somebody asks
    created_at TEXT NOT NULL,
    erased_at  TEXT,
    erased_by  TEXT REFERENCES principals(id),
    PRIMARY KEY (thread_id, number),
    UNIQUE (author_id, client_id),
    CHECK ((erased_at IS NULL) = (erased_by IS NULL)),
    CHECK (CASE WHEN erased_at IS NULL THEN length(spoken) BETWEEN 1 AND 300 ELSE spoken = '' AND longer = '' END)
);

CREATE TABLE thread_reads (
    thread_id TEXT NOT NULL REFERENCES threads(id),
    reader_id TEXT NOT NULL REFERENCES principals(id),
    read_to   INTEGER NOT NULL,
    read_at   TEXT NOT NULL,
    PRIMARY KEY (thread_id, reader_id),
    FOREIGN KEY (thread_id, read_to) REFERENCES thread_messages(thread_id, number)
);
CREATE INDEX idx_thread_reads_reader ON thread_reads(reader_id);

CREATE INDEX idx_events_thread_written ON events(actor_id, ts) WHERE type = 'thread.written';
