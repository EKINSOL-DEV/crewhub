-- CL-41 AG1a (CL-49): the schema for lanes, policy and audit (PLAN-crewhub-loops-agents §2.1).
--
-- Nothing here rebuilds a table: `agents` gains two columns, everything else is new. No reader or writer of
-- today changes, so the API answers as before until the later steps (AG1b and on) use these tables.
--
-- What the database enforces, and what it leaves to `domain/agent_validation.py`:
--   * here: keys, references, the closed sets that §2.1 names (kind, lifecycle, scope, source, right, purpose, action
--     kind), the shape of every value that a restore script or agentctl later expands (names, sessions, panes,
--     paths, models: a character set, a first character that is never `-`, a length), and the rules that must
--     hold on every path (the triggers below);
--   * in the module: the sets that may widen without a rebuild (effort, permission mode, the env keys), the model
--     against the profiles, reserved names, and the state names of an action (AG6 and AG7a own those).
-- A trigger is cheap to replace in a later migration; a CHECK needs a rebuild. Rules that a later step may have to
-- adjust are therefore triggers.
--
-- Lane ids are `la_…`, not the `ln_…` of the plan: `ln_` is the prefix of a link (`ids.py`), and an audit
-- `target_id` must name one thing (cl-lead, 30/9).

-- One row of the MODELS.md role table. A row with two kinds is two rows (variants); a product row has no kind and
-- no effort (F20).
CREATE TABLE agent_profiles (
    id           TEXT PRIMARY KEY,
    key          TEXT NOT NULL CHECK (length(key) BETWEEN 1 AND 40 AND key NOT GLOB '*[^a-z0-9_-]*'),
    variant      TEXT NOT NULL DEFAULT ''
                 CHECK (length(variant) <= 40 AND variant NOT GLOB '*[^a-z0-9_-]*'),
    label        TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 200),
    kind         TEXT CHECK (kind IN ('claude', 'codex', 'opencode')),
    model        TEXT NOT NULL
                 CHECK (length(model) BETWEEN 1 AND 80
                        AND model NOT GLOB '*[^]A-Za-z0-9._/:[-]*'
                        AND model GLOB '[A-Za-z0-9]*'),
    effort       TEXT CHECK (length(effort) BETWEEN 1 AND 16 AND effort NOT GLOB '*[^a-z]*'),
    members_text TEXT NOT NULL DEFAULT '' CHECK (length(members_text) <= 1000),
    sort         INTEGER NOT NULL DEFAULT 0,
    revision     INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    UNIQUE (key, variant)
);

-- The Claude subscriptions. `config_dir` NULL = the default account (start without CLAUDE_CONFIG_DIR); a value is
-- absolute and never the default `~/.claude` (OPS/MODELS.md: account 1 reads `~/.claude.json` from the home).
CREATE TABLE claude_accounts (
    id         INTEGER PRIMARY KEY CHECK (id >= 1),
    label      TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 80),
    config_dir TEXT CHECK (length(config_dir) BETWEEN 2 AND 255
                           AND config_dir GLOB '/*'
                           AND config_dir NOT GLOB '*[^A-Za-z0-9._/-]*'
                           AND config_dir NOT GLOB '*/'
                           AND config_dir NOT GLOB '*//*'
                           AND instr(config_dir, '..') = 0
                           AND config_dir NOT GLOB '*/.claude'
                           AND config_dir NOT GLOB '*/.claude/*'),
    resets     TEXT CHECK (length(resets) <= 200)
);
-- Two accounts never share a directory, and only one is the default.
CREATE UNIQUE INDEX uq_claude_accounts_config_dir ON claude_accounts(coalesce(config_dir, ''));
INSERT INTO claude_accounts (id, label, config_dir) VALUES
    (1, 'Account 1', NULL),
    (2, 'Account 2 (flowz)', '/var/lib/crewhub-loops/claude-account-2');

-- A lane is a herdr process. `agent_id` links it to its crewhub principal; 6 lanes have none (F19).
CREATE TABLE agent_lanes (
    id              TEXT PRIMARY KEY,
    agent_id        TEXT UNIQUE REFERENCES agents(principal_id),
    session         TEXT NOT NULL
                    CHECK (length(session) BETWEEN 1 AND 64
                           AND session NOT GLOB '*[^A-Za-z0-9._-]*'
                           AND session GLOB '[A-Za-z0-9]*'),
    name            TEXT NOT NULL
                    CHECK (length(name) BETWEEN 2 AND 32
                           AND name NOT GLOB '*[^a-z0-9-]*'
                           AND name NOT GLOB '-*'),
    kind            TEXT NOT NULL CHECK (kind IN ('claude', 'codex', 'opencode')),
    pane            TEXT CHECK (length(pane) BETWEEN 1 AND 64
                                AND pane NOT GLOB '*[^A-Za-z0-9._:@-]*'
                                AND pane GLOB '[A-Za-z0-9]*'),
    workspace       TEXT CHECK (length(workspace) BETWEEN 1 AND 64
                                AND workspace NOT GLOB '*[^A-Za-z0-9._:@-]*'
                                AND workspace GLOB '[A-Za-z0-9]*'),
    anchor_pane     TEXT CHECK (length(anchor_pane) BETWEEN 1 AND 64
                                AND anchor_pane NOT GLOB '*[^A-Za-z0-9._:@-]*'
                                AND anchor_pane GLOB '[A-Za-z0-9]*'),
    split_direction TEXT CHECK (split_direction IN ('right', 'down')),
    cwd             TEXT CHECK (length(cwd) BETWEEN 1 AND 255
                                AND cwd GLOB '/*'
                                AND cwd NOT GLOB '*[^A-Za-z0-9._/@+-]*'
                                AND cwd NOT GLOB '*//*'
                                AND instr(cwd, '..') = 0),
    resume_ids      TEXT NOT NULL DEFAULT '{}'
                    CHECK (json_valid(resume_ids) AND json_type(resume_ids) = 'object'),
    profile_id      TEXT REFERENCES agent_profiles(id),
    desired_model   TEXT CHECK (length(desired_model) BETWEEN 1 AND 80
                                AND desired_model NOT GLOB '*[^]A-Za-z0-9._/:[-]*'
                                AND desired_model GLOB '[A-Za-z0-9]*'),
    desired_effort  TEXT CHECK (length(desired_effort) BETWEEN 1 AND 16
                                AND desired_effort NOT GLOB '*[^a-z]*'),
    desired_account INTEGER REFERENCES claude_accounts(id),
    permission_mode TEXT NOT NULL DEFAULT 'default'
                    CHECK (length(permission_mode) BETWEEN 1 AND 32
                           AND permission_mode NOT GLOB '*[^A-Za-z]*'),
    env             TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(env) AND json_type(env) = 'object'),
    lifecycle       TEXT NOT NULL DEFAULT 'fixed' CHECK (lifecycle IN ('fixed', 'closed')),
    closed_at       TEXT,
    closed_note     TEXT CHECK (length(closed_note) <= 500),
    sort            INTEGER NOT NULL DEFAULT 0,
    revision        INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    UNIQUE (session, name),
    CHECK ((lifecycle = 'closed') = (closed_at IS NOT NULL)),
    CHECK ((anchor_pane IS NULL) = (split_direction IS NULL))
);
CREATE INDEX idx_agent_lanes_order ON agent_lanes(session, sort, name);

-- The crewhub lead is a flag, not a role: the role stays `lead`, so deliveries keep flowing (R12). `successor_id`
-- is set by a rename (§4.6). The third column of the plan, `revision`, exists since 019.
ALTER TABLE agents ADD COLUMN is_crewhub_lead INTEGER NOT NULL DEFAULT 0
    CHECK (is_crewhub_lead IN (0, 1) AND (is_crewhub_lead = 0 OR role = 'lead'));
ALTER TABLE agents ADD COLUMN successor_id TEXT REFERENCES agents(principal_id)
    CHECK (successor_id IS NULL OR successor_id <> principal_id);
CREATE UNIQUE INDEX uq_agents_crewhub_lead ON agents(is_crewhub_lead) WHERE is_crewhub_lead = 1;

-- Session authority: the lane is the only writer of the session. A lane that gets a session, or gets linked to an
-- agent, writes `agents.herdr_session` in the same statement, so in the same transaction. Routing keeps reading
-- `agents.herdr_session`.
CREATE TRIGGER trg_agent_lanes_session_ins AFTER INSERT ON agent_lanes
WHEN NEW.agent_id IS NOT NULL
BEGIN
    UPDATE agents SET herdr_session = NEW.session, revision = revision + 1
     WHERE principal_id = NEW.agent_id AND herdr_session IS NOT NEW.session;
END;
CREATE TRIGGER trg_agent_lanes_session_upd AFTER UPDATE OF session, agent_id ON agent_lanes
WHEN NEW.agent_id IS NOT NULL
BEGIN
    UPDATE agents SET herdr_session = NEW.session, revision = revision + 1
     WHERE principal_id = NEW.agent_id AND herdr_session IS NOT NEW.session;
END;

-- Replaces the hand-written temporary rule of MODELS.md. Every override has an end: a moment, the quota, or both.
-- `scope_ref` is a profile key (role), a lane id (lane) or an account id (account).
CREATE TABLE policy_overrides (
    id            TEXT PRIMARY KEY,
    scope         TEXT NOT NULL CHECK (scope IN ('role', 'lane', 'account')),
    scope_ref     TEXT NOT NULL
                  CHECK (length(scope_ref) BETWEEN 1 AND 64 AND scope_ref NOT GLOB '*[^A-Za-z0-9_-]*'),
    model         TEXT CHECK (length(model) BETWEEN 1 AND 80
                              AND model NOT GLOB '*[^]A-Za-z0-9._/:[-]*'
                              AND model GLOB '[A-Za-z0-9]*'),
    effort        TEXT CHECK (length(effort) BETWEEN 1 AND 16 AND effort NOT GLOB '*[^a-z]*'),
    account_id    INTEGER REFERENCES claude_accounts(id),
    reason        TEXT NOT NULL CHECK (length(reason) BETWEEN 1 AND 500),
    until         TEXT,
    ends_on_quota INTEGER NOT NULL DEFAULT 0 CHECK (ends_on_quota IN (0, 1)),
    ticket_id     TEXT REFERENCES tickets(id),
    set_by        TEXT NOT NULL REFERENCES principals(id),
    created_at    TEXT NOT NULL,
    ended_at      TEXT,
    CHECK (until IS NOT NULL OR ends_on_quota = 1),
    CHECK (model IS NOT NULL OR effort IS NOT NULL OR account_id IS NOT NULL)
);
CREATE INDEX idx_policy_overrides_live ON policy_overrides(scope, scope_ref) WHERE ended_at IS NULL;

-- What the probe saw, or what a start used (`source`). Every value may be unknown (NULL). Fed by
-- PUT /api/team/runtime (AG3), pruned after 24 h unseen.
CREATE TABLE agent_observed (
    session         TEXT NOT NULL
                    CHECK (length(session) BETWEEN 1 AND 64 AND session NOT GLOB '*[^A-Za-z0-9._-]*'),
    name            TEXT NOT NULL
                    CHECK (length(name) BETWEEN 1 AND 64 AND name NOT GLOB '*[^A-Za-z0-9._:@-]*'),
    kind            TEXT CHECK (kind IN ('claude', 'codex', 'opencode')),
    model           TEXT CHECK (length(model) BETWEEN 1 AND 80
                                AND model NOT GLOB '*[^]A-Za-z0-9._/:[-]*'
                                AND model GLOB '[A-Za-z0-9]*'),
    effort          TEXT CHECK (length(effort) BETWEEN 1 AND 16 AND effort NOT GLOB '*[^a-z]*'),
    account         INTEGER CHECK (account >= 1),
    permission_mode TEXT CHECK (length(permission_mode) BETWEEN 1 AND 32
                                AND permission_mode NOT GLOB '*[^A-Za-z]*'),
    session_id      TEXT CHECK (length(session_id) BETWEEN 1 AND 64
                                AND session_id NOT GLOB '*[^A-Za-z0-9._:@-]*'),
    pane            TEXT CHECK (length(pane) BETWEEN 1 AND 64 AND pane NOT GLOB '*[^A-Za-z0-9._:@-]*'),
    source          TEXT NOT NULL CHECK (source IN ('probe', 'started')),
    seen_at         TEXT NOT NULL,
    PRIMARY KEY (session, name)
) WITHOUT ROWID;
CREATE INDEX idx_agent_observed_seen ON agent_observed(seen_at);

-- "Member of". "Lead of" stays `projects.lead_id`.
CREATE TABLE agent_projects (
    agent_id   TEXT NOT NULL REFERENCES agents(principal_id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    added_by   TEXT NOT NULL REFERENCES principals(id),
    added_at   TEXT NOT NULL,
    PRIMARY KEY (agent_id, project_id)
) WITHOUT ROWID;
CREATE INDEX idx_agent_projects_project ON agent_projects(project_id);

-- Every nameplate entry is kept, with or without a lane (F21). A lane that goes away leaves its entry.
CREATE TABLE nameplate_entries (
    key     TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 64 AND key NOT GLOB '*[^A-Za-z0-9._-]*'),
    name    TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
    title   TEXT NOT NULL DEFAULT '' CHECK (length(title) <= 200),
    color   TEXT CHECK (length(color) BETWEEN 1 AND 32),
    links   TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(links) AND json_type(links) = 'array'),
    lane_id TEXT REFERENCES agent_lanes(id) ON DELETE SET NULL
) WITHOUT ROWID;
CREATE INDEX idx_nameplate_entries_lane ON nameplate_entries(lane_id);

-- One row per imported file (AG1b).
CREATE TABLE inventory_files (
    name        TEXT PRIMARY KEY CHECK (length(name) BETWEEN 1 AND 64 AND name NOT GLOB '*[^A-Za-z0-9._-]*'),
    sha256      TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
    imported_at TEXT NOT NULL,
    imported_by TEXT NOT NULL REFERENCES principals(id)
) WITHOUT ROWID;

-- Flags of the whole installation, the store of `project_features` (014) without the project. All off.
CREATE TABLE global_features (
    key        TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 40 AND key NOT GLOB '*[^a-z0-9_-]*'),
    value      TEXT NOT NULL CHECK (json_valid(value)),
    revision   INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL REFERENCES principals(id)
) WITHOUT ROWID;
INSERT INTO global_features (key, value, updated_at, updated_by) VALUES
    ('agents_admin', 'false', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'system'),
    ('bubbles', 'false', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'system'),
    ('cross_kind_switch', 'false', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'system');

-- CL-30: what an agent may do beyond its role. `project_id` NULL = every project. A right is revoked, never
-- deleted, and a revoked right never revives: a new grant is a new row. An agent never grants or revokes its own
-- right (CL-41-CONSTRAINTS rule 3).
CREATE TABLE agent_rights (
    id         TEXT PRIMARY KEY,
    agent_id   TEXT NOT NULL REFERENCES agents(principal_id),
    project_id TEXT REFERENCES projects(id),
    "right"    TEXT NOT NULL CHECK ("right" IN ('project_admin')),
    granted_by TEXT NOT NULL REFERENCES principals(id),
    granted_at TEXT NOT NULL,
    revoked_by TEXT REFERENCES principals(id),
    revoked_at TEXT,
    CHECK ((revoked_at IS NULL) = (revoked_by IS NULL)),
    CHECK (granted_by <> agent_id AND (revoked_by IS NULL OR revoked_by <> agent_id))
);
-- One live right per (agent, right, project), and the global right counts as one project: it cannot be doubled.
CREATE UNIQUE INDEX uq_agent_rights_live ON agent_rights(agent_id, "right", coalesce(project_id, '*'))
    WHERE revoked_at IS NULL;
CREATE INDEX idx_agent_rights_project ON agent_rights(project_id) WHERE revoked_at IS NULL;
-- INSERT OR REPLACE would delete the live row instead of being refused (and fires no delete trigger): refuse the
-- insert itself, under the id and under the live key.
CREATE TRIGGER trg_agent_rights_ins BEFORE INSERT ON agent_rights
WHEN EXISTS (SELECT 1 FROM agent_rights
              WHERE id = NEW.id
                 OR (revoked_at IS NULL AND NEW.revoked_at IS NULL
                     AND agent_id = NEW.agent_id AND "right" = NEW."right"
                     AND coalesce(project_id, '*') = coalesce(NEW.project_id, '*')))
BEGIN
    SELECT RAISE(ABORT, 'agent_right_exists');
END;
CREATE TRIGGER trg_agent_rights_upd BEFORE UPDATE ON agent_rights
WHEN OLD.revoked_at IS NOT NULL
  OR NEW.id IS NOT OLD.id OR NEW.agent_id IS NOT OLD.agent_id OR NEW.project_id IS NOT OLD.project_id
  OR NEW."right" IS NOT OLD."right" OR NEW.granted_by IS NOT OLD.granted_by
  OR NEW.granted_at IS NOT OLD.granted_at
BEGIN
    SELECT RAISE(ABORT, 'agent_right_fixed');
END;
CREATE TRIGGER trg_agent_rights_del BEFORE DELETE ON agent_rights
BEGIN
    SELECT RAISE(ABORT, 'agent_right_fixed');
END;

-- A person's chat request, bound to ONE action (R14): what, on what, with which payload, at which revision, until
-- when. `message_id` is a `dm_messages.id`; that table arrives with AG10a, so there is no reference yet. One
-- message backs one delegation. `expires_at` is at most 24 h after the message: the domain sets it (AG6), the
-- message's time is not in this row.
CREATE TABLE delegations (
    id                 TEXT PRIMARY KEY,
    message_id         TEXT NOT NULL UNIQUE CHECK (length(message_id) BETWEEN 1 AND 64),
    user_id            TEXT NOT NULL REFERENCES users(principal_id),
    action             TEXT NOT NULL
                       CHECK (length(action) BETWEEN 1 AND 64 AND action NOT GLOB '*[^a-z0-9._-]*'),
    target_id          TEXT NOT NULL CHECK (length(target_id) BETWEEN 1 AND 64),
    payload_hash       TEXT NOT NULL
                       CHECK (length(payload_hash) = 64 AND payload_hash NOT GLOB '*[^0-9a-f]*'),
    expected_revision  INTEGER CHECK (expected_revision >= 0),
    expires_at         TEXT NOT NULL,
    confirmed_by       TEXT REFERENCES users(principal_id),
    confirmed_at       TEXT,
    consumed_at        TEXT,
    consumed_by_action TEXT REFERENCES agent_actions(id),
    CHECK ((confirmed_at IS NULL) = (confirmed_by IS NULL)),
    CHECK (consumed_by_action IS NULL OR consumed_at IS NOT NULL)
);
CREATE INDEX idx_delegations_user ON delegations(user_id, expires_at);
-- The binding never changes, a used delegation is never used again, and no row goes away (a deleted row would
-- free its message for a second delegation). INSERT OR REPLACE is refused like a delete.
CREATE TRIGGER trg_delegations_ins BEFORE INSERT ON delegations
WHEN EXISTS (SELECT 1 FROM delegations WHERE id = NEW.id OR message_id = NEW.message_id)
BEGIN
    SELECT RAISE(ABORT, 'delegation_exists');
END;
CREATE TRIGGER trg_delegations_bound BEFORE UPDATE ON delegations
WHEN NEW.id IS NOT OLD.id OR NEW.message_id IS NOT OLD.message_id OR NEW.user_id IS NOT OLD.user_id
  OR NEW.action IS NOT OLD.action OR NEW.target_id IS NOT OLD.target_id
  OR NEW.payload_hash IS NOT OLD.payload_hash OR NEW.expected_revision IS NOT OLD.expected_revision
  OR NEW.expires_at IS NOT OLD.expires_at
BEGIN
    SELECT RAISE(ABORT, 'delegation_bound');
END;
CREATE TRIGGER trg_delegations_used BEFORE UPDATE ON delegations
WHEN OLD.consumed_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'delegation_used');
END;
CREATE TRIGGER trg_delegations_del BEFORE DELETE ON delegations
BEGIN
    SELECT RAISE(ABORT, 'delegation_bound');
END;

-- The mutable state of a restart, switch, rename, close or start. The audit of it is `audit_entries`. `params`
-- never change after creation; an action is open until `finished_at`, and a lane has one open action. The names
-- of `state` belong to AG6 and AG7a: the database only knows open and finished.
CREATE TABLE agent_actions (
    id                TEXT PRIMARY KEY,
    kind              TEXT NOT NULL
                      CHECK (kind IN ('restart', 'switch', 'rename', 'close', 'start', 'cross_kind')),
    lane_id           TEXT NOT NULL REFERENCES agent_lanes(id),
    target_agent_id   TEXT REFERENCES agents(principal_id),
    params            TEXT NOT NULL CHECK (json_valid(params) AND json_type(params) = 'object'),
    params_hash       TEXT NOT NULL
                      CHECK (length(params_hash) = 64 AND params_hash NOT GLOB '*[^0-9a-f]*'),
    expected_revision INTEGER NOT NULL CHECK (expected_revision >= 1),
    state             TEXT NOT NULL CHECK (length(state) BETWEEN 1 AND 32 AND state NOT GLOB '*[^a-z_]*'),
    requested_by      TEXT NOT NULL REFERENCES principals(id),
    delegation_id     TEXT UNIQUE REFERENCES delegations(id),
    ticket_id         TEXT REFERENCES tickets(id),
    confirmed_by      TEXT REFERENCES users(principal_id),
    confirmed_at      TEXT,
    quiet_by          TEXT REFERENCES agents(principal_id),
    quiet_at          TEXT,
    crons             TEXT CHECK (length(crons) <= 2000),
    executor          TEXT CHECK (length(executor) BETWEEN 1 AND 64),
    attempt           INTEGER NOT NULL DEFAULT 0 CHECK (attempt >= 0),
    attempt_id        TEXT CHECK (length(attempt_id) BETWEEN 1 AND 64),
    lease_until       TEXT,
    "before"          TEXT CHECK (json_valid("before")),
    "after"           TEXT CHECK (json_valid("after")),
    result            TEXT CHECK (json_valid(result)),
    created_at        TEXT NOT NULL,
    finished_at       TEXT,
    CHECK ((confirmed_at IS NULL) = (confirmed_by IS NULL)),
    CHECK ((quiet_at IS NULL) = (quiet_by IS NULL))
);
CREATE UNIQUE INDEX uq_agent_actions_open_lane ON agent_actions(lane_id) WHERE finished_at IS NULL;
CREATE INDEX idx_agent_actions_lane ON agent_actions(lane_id, created_at);
CREATE INDEX idx_agent_actions_state ON agent_actions(state) WHERE finished_at IS NULL;
CREATE TRIGGER trg_agent_actions_ins BEFORE INSERT ON agent_actions
WHEN EXISTS (SELECT 1 FROM agent_actions
              WHERE id = NEW.id
                 OR (finished_at IS NULL AND NEW.finished_at IS NULL AND lane_id = NEW.lane_id)
                 OR (NEW.delegation_id IS NOT NULL AND delegation_id = NEW.delegation_id))
BEGIN
    SELECT RAISE(ABORT, 'agent_action_exists');
END;
CREATE TRIGGER trg_agent_actions_bound BEFORE UPDATE ON agent_actions
WHEN NEW.id IS NOT OLD.id OR NEW.kind IS NOT OLD.kind OR NEW.lane_id IS NOT OLD.lane_id
  OR NEW.target_agent_id IS NOT OLD.target_agent_id OR NEW.params IS NOT OLD.params
  OR NEW.params_hash IS NOT OLD.params_hash OR NEW.expected_revision IS NOT OLD.expected_revision
  OR NEW.requested_by IS NOT OLD.requested_by OR NEW.delegation_id IS NOT OLD.delegation_id
  OR NEW.ticket_id IS NOT OLD.ticket_id OR NEW.created_at IS NOT OLD.created_at
BEGIN
    SELECT RAISE(ABORT, 'agent_action_bound');
END;
CREATE TRIGGER trg_agent_actions_finished BEFORE UPDATE ON agent_actions
WHEN OLD.finished_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'agent_action_finished');
END;
CREATE TRIGGER trg_agent_actions_del BEFORE DELETE ON agent_actions
BEGIN
    SELECT RAISE(ABORT, 'agent_action_bound');
END;

-- The persisted step state of the controller (AG7b): one row per (action, attempt, step).
CREATE TABLE agent_action_steps (
    action_id   TEXT NOT NULL REFERENCES agent_actions(id),
    attempt     INTEGER NOT NULL CHECK (attempt >= 1),
    step        TEXT NOT NULL CHECK (length(step) BETWEEN 1 AND 32 AND step NOT GLOB '*[^a-z0-9_]*'),
    state       TEXT NOT NULL CHECK (length(state) BETWEEN 1 AND 32 AND state NOT GLOB '*[^a-z_]*'),
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    detail      TEXT CHECK (json_valid(detail)),
    PRIMARY KEY (action_id, attempt, step)
) WITHOUT ROWID;

-- Executor and migration tokens (R16, R18): one action, a short life, only the digest is stored. A used token is
-- dead; a token never moves to another action.
CREATE TABLE action_tokens (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    action_id  TEXT NOT NULL REFERENCES agent_actions(id),
    purpose    TEXT NOT NULL CHECK (purpose IN ('executor', 'migration')),
    digest     TEXT NOT NULL UNIQUE CHECK (length(digest) = 64 AND digest NOT GLOB '*[^0-9a-f]*'),
    issued_by  TEXT NOT NULL REFERENCES principals(id),
    expires_at TEXT NOT NULL,
    used_at    TEXT
);
CREATE INDEX idx_action_tokens_action ON action_tokens(action_id, purpose);
CREATE TRIGGER trg_action_tokens_ins BEFORE INSERT ON action_tokens
WHEN EXISTS (SELECT 1 FROM action_tokens WHERE id = NEW.id OR digest = NEW.digest)
BEGIN
    SELECT RAISE(ABORT, 'action_token_exists');
END;
CREATE TRIGGER trg_action_tokens_upd BEFORE UPDATE ON action_tokens
WHEN OLD.used_at IS NOT NULL
  OR NEW.id IS NOT OLD.id OR NEW.action_id IS NOT OLD.action_id OR NEW.purpose IS NOT OLD.purpose
  OR NEW.digest IS NOT OLD.digest OR NEW.issued_by IS NOT OLD.issued_by
  OR NEW.expires_at IS NOT OLD.expires_at
BEGIN
    SELECT RAISE(ABORT, 'action_token_fixed');
END;
CREATE TRIGGER trg_action_tokens_del BEFORE DELETE ON action_tokens
BEGIN
    SELECT RAISE(ABORT, 'action_token_fixed');
END;

-- The audit: authorisation evidence, transitions, outcomes (§8). Append-only: every UPDATE and every DELETE is
-- aborted, and an insert under an id that exists or lies behind the newest row is refused too, so INSERT OR
-- REPLACE cannot rewrite a row (it would delete without firing the delete trigger). In that BEFORE trigger an id
-- that was not given reads as -1 or NULL; a given id below 1 fails the CHECK. `on_behalf_of` comes from the author
-- row of the message, never from its text. No reference here has an ON DELETE action.
CREATE TABLE audit_entries (
    id            INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id >= 1),
    ts            TEXT NOT NULL,
    actor_id      TEXT NOT NULL REFERENCES principals(id),
    on_behalf_of  TEXT REFERENCES users(principal_id),
    action        TEXT NOT NULL
                  CHECK (length(action) BETWEEN 1 AND 64 AND action NOT GLOB '*[^a-z0-9._-]*'),
    target_id     TEXT CHECK (length(target_id) BETWEEN 1 AND 64),
    delegation_id TEXT REFERENCES delegations(id),
    action_id     TEXT REFERENCES agent_actions(id),
    evidence      TEXT NOT NULL DEFAULT '{}'
                  CHECK (json_valid(evidence) AND json_type(evidence) = 'object'),
    transition    TEXT CHECK (length(transition) BETWEEN 1 AND 80),
    outcome       TEXT CHECK (length(outcome) BETWEEN 1 AND 80)
);
CREATE INDEX idx_audit_entries_target ON audit_entries(target_id, id);
CREATE INDEX idx_audit_entries_actor ON audit_entries(actor_id, id);
CREATE INDEX idx_audit_entries_action ON audit_entries(action_id) WHERE action_id IS NOT NULL;
CREATE TRIGGER trg_audit_entries_ins BEFORE INSERT ON audit_entries
WHEN NEW.id >= 1 AND NEW.id <= (SELECT coalesce(max(id), 0) FROM audit_entries)
BEGIN
    SELECT RAISE(ABORT, 'audit_append_only');
END;
CREATE TRIGGER trg_audit_entries_upd BEFORE UPDATE ON audit_entries
BEGIN
    SELECT RAISE(ABORT, 'audit_append_only');
END;
CREATE TRIGGER trg_audit_entries_del BEFORE DELETE ON audit_entries
BEGIN
    SELECT RAISE(ABORT, 'audit_append_only');
END;
