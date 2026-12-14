-- CL-497 S4 (Sol FULL r1): the sweep looks up the OPEN runs (pending, running) every tick: to close the ones past their grace or limit, and
-- to ask "is the previous run of this task still open". Without an index that scan walks and sorts the run history (a 1-minute task writes
-- 1440 rows a day), so it grows with history. A PARTIAL index holds only the open rows (a handful), ordered by due time: the lookup costs
-- the number of open runs, not of rows. Add-only: one index, no table touched. The WHERE must stay word for word the one of the queries.
CREATE INDEX idx_scheduled_task_runs_open ON scheduled_task_runs(due_at, task_id) WHERE state IN ('pending', 'running');
