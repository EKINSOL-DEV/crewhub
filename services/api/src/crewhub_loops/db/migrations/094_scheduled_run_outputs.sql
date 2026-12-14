-- CL-497 S5 (Sol narrow r1): what a scheduled run MADE. A report carries its run in `source_ref`, but a ticket has no such field, so a ticket made
-- under `--run` could be counted and never found again. One small table links a run to each thing it made (kind + id), written in the transaction
-- that makes the thing. Add-only: nothing existing is touched. The chat line of a later slice (S5b) uses the same table. Rows go with their run
-- (the hourly prune of old runs deletes these first).
CREATE TABLE scheduled_run_outputs (
    run_id     TEXT NOT NULL REFERENCES scheduled_task_runs(id),
    kind       TEXT NOT NULL CHECK (kind IN ('ticket', 'report', 'chat')),
    ref_id     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, kind, ref_id)
);
