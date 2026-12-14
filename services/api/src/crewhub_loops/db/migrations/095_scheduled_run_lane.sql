-- CL-497 S5c: builder runs. A scheduled task whose agent is `builder:<lane>` (a worker pane such as cl-dev-3, which has no principal of its own) runs
-- on that lane. The run remembers the lane the postman must type into and the only builder who may close it. NULL = a lead run (every row
-- that exists). Two columns, nullable, no default, no index, no table rebuilt: ALTER ... ADD COLUMN is catalogue changes in SQLite, no row is
-- rewritten. HOLD: take a backup first (the rule for every migration on the live database).
-- `lane_session` is the herdr session of the lead the lane was validated against: the run routes, waits and is judged on this (lane, session)
-- pair only, so a lane of the same name in another project's session can never receive it.
ALTER TABLE scheduled_task_runs ADD COLUMN lane TEXT;
ALTER TABLE scheduled_task_runs ADD COLUMN lane_session TEXT;
