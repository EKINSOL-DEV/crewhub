-- CL-246 + CL-269: the owner's terminal login (design: tasks/CL-246-269-design-cl-dev-61.md, v3).
-- The owner makes a short CODE in Settings, types it in a terminal and the terminal gets a LOGIN: a token (`chp_`) of at most an hour,
-- bound to the web session that issued the code. The login can submit requests and nothing else; the owner approves each one (slice 2).
--   cli_login_codes  the code: a public 4-character challenge id + an 8-character secret (digest only), five wrong tries burn it.
--   cli_logins       the token (digest only). `expires_at`, `session_id`, `user_id` and the digest never change (trigger); only
--                    `revoked_at` (once) and `last_used_at` move. `session_id` is `sessions.token_hash` WITHOUT a foreign key, so a
--                    logout can still delete the session (the login then ends: it is checked on every call).
--   cli_login_failures  failed redemptions per minute: a restart-safe global budget.
-- Create-only. No existing row is touched.
CREATE TABLE cli_login_codes (
    id            TEXT PRIMARY KEY,
    challenge     TEXT NOT NULL CHECK (length(challenge) = 4 AND challenge NOT GLOB '*[^A-Z2-9]*'),
    secret_digest TEXT NOT NULL CHECK (length(secret_digest) = 64 AND secret_digest NOT GLOB '*[^0-9a-f]*'),
    user_id       TEXT NOT NULL REFERENCES users(principal_id),
    session_id    TEXT NOT NULL CHECK (length(session_id) BETWEEN 1 AND 128),
    cred_version  INTEGER NOT NULL,   -- `users.cred_version` when the owner proved the password: a change since ends the code
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL,
    attempts      INTEGER NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
    redeemed_at   TEXT,
    revoked_at    TEXT
);
-- a challenge is unique among the codes that can still be redeemed (a lapsed code is revoked before a new one is made)
CREATE UNIQUE INDEX idx_cli_code_live ON cli_login_codes(challenge)
    WHERE redeemed_at IS NULL AND revoked_at IS NULL;
CREATE INDEX idx_cli_code_user ON cli_login_codes(user_id, created_at);

CREATE TABLE cli_logins (
    id          TEXT PRIMARY KEY,
    digest      TEXT NOT NULL UNIQUE CHECK (length(digest) = 64 AND digest NOT GLOB '*[^0-9a-f]*'),
    fingerprint TEXT NOT NULL CHECK (length(fingerprint) = 12),
    user_id     TEXT NOT NULL REFERENCES users(principal_id),
    session_id  TEXT NOT NULL CHECK (length(session_id) BETWEEN 1 AND 128),
    code_id     TEXT NOT NULL UNIQUE REFERENCES cli_login_codes(id),
    cred_version INTEGER NOT NULL,    -- the owner's credential version it was made under: a change since ends the login
    label       TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 64),
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    revoked_at  TEXT,
    last_used_at TEXT
);
CREATE INDEX idx_cli_login_user ON cli_logins(user_id, expires_at);

-- R1: nothing renews a login. The binding and the expiry never change; a revocation is final.
CREATE TRIGGER trg_cli_logins_frozen BEFORE UPDATE ON cli_logins
WHEN NEW.id IS NOT OLD.id OR NEW.digest IS NOT OLD.digest OR NEW.fingerprint IS NOT OLD.fingerprint
  OR NEW.user_id IS NOT OLD.user_id OR NEW.session_id IS NOT OLD.session_id
  OR NEW.code_id IS NOT OLD.code_id OR NEW.label IS NOT OLD.label OR NEW.cred_version IS NOT OLD.cred_version
  OR NEW.created_at IS NOT OLD.created_at OR NEW.expires_at IS NOT OLD.expires_at
  OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS NOT OLD.revoked_at)
BEGIN
    SELECT RAISE(ABORT, 'a login never changes its binding or its expiry');
END;
CREATE TRIGGER trg_cli_logins_no_delete BEFORE DELETE ON cli_logins
BEGIN
    SELECT RAISE(ABORT, 'a login is kept as evidence');
END;
CREATE TRIGGER trg_cli_codes_no_delete BEFORE DELETE ON cli_login_codes
BEGIN
    SELECT RAISE(ABORT, 'a code is kept as evidence');
END;

CREATE TABLE cli_login_failures (
    bucket TEXT PRIMARY KEY,           -- the minute, `YYYY-MM-DDTHH:MM`
    n      INTEGER NOT NULL CHECK (n >= 0)
);

-- The owner REQUEST: what a terminal login asks for, shown to the owner as an exact card (the `card`), approved in the web by the
-- owner's session and executed ONCE by the same login (`POST .../execute` takes only the id). Everything the owner saw is frozen
-- here: the operation, the target, the payload, what was expected of the world (`expect`: revisions, identity stamps, absence) and
-- the card itself. Only the state moves, forward: pending -> approved | declined | expired, approved -> consumed | expired.
-- The pane continuation (a lead's pane recorded once, later) lives in the `pane_*` columns of the same row.
CREATE TABLE owner_requests (
    id           TEXT PRIMARY KEY,
    login_id     TEXT NOT NULL REFERENCES cli_logins(id),
    user_id      TEXT NOT NULL REFERENCES users(principal_id),
    session_id   TEXT NOT NULL CHECK (length(session_id) BETWEEN 1 AND 128),
    operation    TEXT NOT NULL CHECK (operation IN ('project.lead', 'lead.new', 'lead.key', 'lane.set', 'agent.remove')),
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

-- A demotion or a disablement of the owner ends every login, burns every open code and voids every open request for good:
-- restoring the role revives nothing (revoked_at is final, a void request stays expired).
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
