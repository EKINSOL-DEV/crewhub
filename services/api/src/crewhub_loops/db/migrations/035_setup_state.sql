-- CL-43 O2a: first-start setup state, in `meta`. Add-only (inserts and one new trigger, no table rebuild): safe in the
-- drain-checked batch. Decided here for what can be known before any seed runs:
--   any user row                        -> closed by `system` (an install from before setup: it has its admin)
--   wholly empty (no user, agent, project, ticket, adoption marker) -> open
--   no user but other data              -> undecided; the start-up hook (auth/setup.py) closes it unless
--                                          CHL_SETUP_ALLOW_LEGACY=1 (an environment variable a migration cannot read)
-- Once written the state is never derived again: deleting or disabling users never reopens setup.
INSERT OR IGNORE INTO meta (key, value, updated_at)
SELECT 'setup_state', 'closed', strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE EXISTS (SELECT 1 FROM users);
INSERT OR IGNORE INTO meta (key, value, updated_at)
SELECT 'setup_completed_at', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE EXISTS (SELECT 1 FROM users);
INSERT OR IGNORE INTO meta (key, value, updated_at)
SELECT 'setup_completed_by', 'system', strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE EXISTS (SELECT 1 FROM users);
INSERT OR IGNORE INTO meta (key, value, updated_at)
SELECT 'setup_state', 'open', strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE NOT EXISTS (SELECT 1 FROM users) AND NOT EXISTS (SELECT 1 FROM agents) AND NOT EXISTS (SELECT 1 FROM projects)
  AND NOT EXISTS (SELECT 1 FROM tickets) AND NOT EXISTS (SELECT 1 FROM meta WHERE key = 'seed_adopted_at');

-- Closing is durable and atomic with EVERY user insert, whatever path makes it (the API, a CLI, the users.yaml seed, setup
-- itself): the lowest choke point there is. Once a person exists setup is closed by `system` and the token is gone in the
-- same transaction, so deleting that person later never leaves a retained token able to make another admin (Sol, PR #199).
CREATE TRIGGER trg_users_close_setup AFTER INSERT ON users
WHEN NOT EXISTS (SELECT 1 FROM meta WHERE key = 'setup_state' AND value = 'closed')
BEGIN
    -- plain DELETE then INSERT (not OR REPLACE): an outer INSERT OR IGNORE/ABORT on users must not change what this does.
    -- Also fires while the state is still undecided (no row): a person made by a CLI decides it, closed.
    DELETE FROM meta WHERE key IN ('setup_state', 'setup_completed_at', 'setup_completed_by', 'setup_token_digest', 'setup_token_expires_at');
    INSERT INTO meta (key, value, updated_at) VALUES ('setup_state', 'closed', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
    INSERT INTO meta (key, value, updated_at) VALUES ('setup_completed_at', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
    INSERT INTO meta (key, value, updated_at) VALUES ('setup_completed_by', 'system', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
END;
