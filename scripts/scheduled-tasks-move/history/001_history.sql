CREATE TABLE p_scheduled_history_revisions (
    id          INTEGER PRIMARY KEY,
    task_id     TEXT NOT NULL REFERENCES p_scheduled_tasks_tasks(id) DEFERRABLE INITIALLY DEFERRED,
    version     INTEGER NOT NULL,
    actor_id    TEXT NOT NULL REFERENCES principals(id),
    ts          TEXT NOT NULL,
    before_json TEXT,
    after_json  TEXT,
    UNIQUE (task_id, id)
);
