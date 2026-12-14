-- CL-233 step 3.1: the executor road is gone. An action's tokens (executor, launch, migration) and the
-- steps an executor wrote while it worked are written by nobody and read by nobody any more:
-- `action_tokens` points at `principals` and `agent_actions`, `agent_action_steps` at `agent_actions`; no
-- table points at either of them, and no trigger or view of another table names them. Their indexes and
-- triggers (`idx_action_tokens_action`, `trg_action_tokens_ins`, `trg_action_tokens_upd`,
-- `trg_action_tokens_del`) go with them. `agent_actions` stays as a frozen table with no writers
-- (audit_entries and delegations still point at it).
DROP TABLE action_tokens;
DROP TABLE agent_action_steps;
