-- CL-516 (CL-500 S2b): an owner request can now be `project.checkout` (a terminal login asks to clone the repo a project started from, the owner approves
-- the card). The fixed operation CHECK of owner_requests is replaced by a FOREIGN KEY to a small table of the operations, `owner_request_operations`, so that
-- adding an operation requires only an INSERT into that table and no rebuild of owner_requests.
-- SQLite cannot change a CHECK in place: the table is rebuilt the way 085_owner_request_remotes.sql did (a new table, the rows copied, the old one dropped,
-- the new one renamed). Back up the database before rebuilding the table.
--   * the new table holds the seven operations of 085 and `project.checkout`; the rebuilt owner_requests REFERENCES it, and the operation stays validated in
--     code too (contracts/owner_requests.py `Operation`, domain/owner_requests.py `ADAPTERS`),
--   * the row count before and after is asserted: a difference makes the check table refuse the insert and the WHOLE batch rolls back,
--   * the two indexes and the three triggers of 063/085 are made again TEXT FOR TEXT (the no-delete trigger included: DROP TABLE removes it with the table,
--     and it is recreated before the batch ends, in this same transaction),
--   * trg_users_end_logins (on users) names owner_requests, which SQLite checks when a table is renamed: it is dropped first and made again identical at the end,
--   * no table has a foreign key to owner_requests.
CREATE TABLE owner_request_operations (
    id TEXT PRIMARY KEY CHECK (length(id) BETWEEN 3 AND 32 AND id NOT GLOB '*[^a-z.]*')
);
INSERT INTO owner_request_operations (id) VALUES
    ('project.lead'), ('lead.new'), ('lead.key'), ('lane.set'), ('agent.remove'), ('remote.add'), ('remote.remove'), ('project.checkout');

DROP TRIGGER trg_users_end_logins;

CREATE TABLE owner_requests_new (
    id           TEXT PRIMARY KEY,
    login_id     TEXT NOT NULL REFERENCES cli_logins(id),
    user_id      TEXT NOT NULL REFERENCES users(principal_id),
    session_id   TEXT NOT NULL CHECK (length(session_id) BETWEEN 1 AND 128),
    operation    TEXT NOT NULL REFERENCES owner_request_operations(id),
    target       TEXT NOT NULL CHECK (length(target) BETWEEN 1 AND 64),
    payload      TEXT NOT NULL CHECK (json_valid(payload) AND json_type(payload) = 'object'),
    expect       TEXT NOT NULL CHECK (json_valid(expect) AND json_type(expect) = 'object'),
    card         TEXT NOT NULL CHECK (json_valid(card) AND json_type(card) = 'object'),
    payload_hash TEXT NOT NULL CHECK (length(payload_hash) = 64 AND payload_hash NOT GLOB '*[^0-9a-f]*'),
    state        TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'approved', 'declined', 'expired', 'consumed')),
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    approved_at  TEXT,
    declined_at  TEXT,
    consumed_at  TEXT,
    result       TEXT CHECK (result IS NULL OR (json_valid(result) AND json_type(result) = 'object')),
    pane_state   TEXT CHECK (pane_state IS NULL OR pane_state IN ('open', 'used', 'void')),
    pane_lane_id TEXT,
    pane_revision INTEGER,
    pane_agent_stamp TEXT,                 -- the created agent's identity (principals.created_at): the continuation is for THAT agent
    pane_expires_at TEXT,
    pane_used_at TEXT,
    execute_attempts INTEGER NOT NULL DEFAULT 0 CHECK (execute_attempts >= 0),  -- charged to the OWNING login only
    CHECK ((state = 'approved') = (approved_at IS NOT NULL AND consumed_at IS NULL AND declined_at IS NULL)
           OR state IN ('declined', 'expired', 'consumed', 'pending'))
);
INSERT INTO owner_requests_new SELECT id, login_id, user_id, session_id, operation, target, payload, expect, card, payload_hash, state,
    created_at, expires_at, approved_at, declined_at, consumed_at, result, pane_state, pane_lane_id, pane_revision, pane_agent_stamp,
    pane_expires_at, pane_used_at, execute_attempts FROM owner_requests;

CREATE TABLE owner_requests_rebuild_check (same_count INTEGER NOT NULL CHECK (same_count = 1));
INSERT INTO owner_requests_rebuild_check
    SELECT (SELECT count(*) FROM owner_requests) = (SELECT count(*) FROM owner_requests_new);
DROP TABLE owner_requests_rebuild_check;

DROP TABLE owner_requests;
ALTER TABLE owner_requests_new RENAME TO owner_requests;
CREATE INDEX idx_owner_requests_login ON owner_requests(login_id, state);
CREATE INDEX idx_owner_requests_user ON owner_requests(user_id, state, expires_at);
CREATE TRIGGER trg_owner_requests_frozen BEFORE UPDATE ON owner_requests
WHEN NEW.id IS NOT OLD.id OR NEW.login_id IS NOT OLD.login_id OR NEW.user_id IS NOT OLD.user_id
  OR NEW.session_id IS NOT OLD.session_id OR NEW.operation IS NOT OLD.operation
  OR NEW.target IS NOT OLD.target OR NEW.payload IS NOT OLD.payload OR NEW.expect IS NOT OLD.expect
  OR NEW.card IS NOT OLD.card OR NEW.payload_hash IS NOT OLD.payload_hash
  OR NEW.created_at IS NOT OLD.created_at OR NEW.expires_at IS NOT OLD.expires_at
BEGIN
    SELECT RAISE(ABORT, 'an owner request never changes what the owner saw');
END;
CREATE TRIGGER trg_owner_requests_state BEFORE UPDATE OF state ON owner_requests
WHEN NEW.state IS NOT OLD.state AND NOT (
       (OLD.state = 'pending' AND NEW.state IN ('approved', 'declined', 'expired'))
    OR (OLD.state = 'approved' AND NEW.state IN ('consumed', 'expired')))
BEGIN
    SELECT RAISE(ABORT, 'an owner request only moves forward');
END;
CREATE TRIGGER trg_owner_requests_no_delete BEFORE DELETE ON owner_requests
BEGIN
    SELECT RAISE(ABORT, 'an owner request is kept as evidence');
END;
CREATE TRIGGER trg_users_end_logins AFTER UPDATE OF role, disabled ON users
WHEN NEW.role != 'admin' OR NEW.disabled != 0
BEGIN
    UPDATE cli_logins SET revoked_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE user_id = NEW.principal_id AND revoked_at IS NULL;
    UPDATE cli_login_codes SET revoked_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE user_id = NEW.principal_id AND redeemed_at IS NULL AND revoked_at IS NULL;
    UPDATE owner_requests SET state = 'expired'
        WHERE user_id = NEW.principal_id AND state IN ('pending', 'approved');
    UPDATE owner_requests SET pane_state = 'void'
        WHERE user_id = NEW.principal_id AND pane_state = 'open';
END;
