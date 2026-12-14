-- A worker's status line is stored for its lead (CL-10); `worker` names the worker (NULL: the agent's own
-- line), so the change and rate rules run per worker and the displayed `<worker>: <line>` is not in `text`.
ALTER TABLE ticket_progress ADD COLUMN worker TEXT;
