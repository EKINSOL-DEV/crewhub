-- AG6: scoped keys and durable idempotency for validated, non-executing actions.
ALTER TABLE agent_keys ADD COLUMN scope TEXT NOT NULL DEFAULT 'agent'
    CHECK (scope IN ('agent', 'admin'));
ALTER TABLE agent_actions ADD COLUMN client_id TEXT;
CREATE UNIQUE INDEX uq_action_client ON agent_actions(requested_by, client_id)
    WHERE client_id IS NOT NULL;
ALTER TABLE delegations ADD COLUMN declined_at TEXT;
ALTER TABLE delegations ADD COLUMN confirmation_clicked INTEGER NOT NULL DEFAULT 0
    CHECK (confirmation_clicked IN (0, 1));
CREATE TRIGGER trg_admin_key_disabled AFTER UPDATE OF disabled, is_crewhub_lead ON agents
WHEN NEW.disabled = 1 OR NEW.is_crewhub_lead = 0
BEGIN
    UPDATE agent_keys SET revoked_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    WHERE agent_id = NEW.principal_id AND scope = 'admin' AND revoked_at IS NULL;
END;

CREATE TRIGGER trg_action_client_bound BEFORE UPDATE OF client_id ON agent_actions
WHEN NEW.client_id IS NOT OLD.client_id
BEGIN
    SELECT RAISE(ABORT, 'agent_action_bound');
END;
CREATE TRIGGER trg_key_scope_bound BEFORE UPDATE OF scope ON agent_keys
WHEN NEW.scope IS NOT OLD.scope
BEGIN
    SELECT RAISE(ABORT, 'key_scope_bound');
END;
