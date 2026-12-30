-- No seed. An enabled switch, an upgrade or a channel change is never consent.
CREATE TABLE plugin_permission_receipts (
    project_id TEXT NOT NULL REFERENCES projects(id),
    receipt_id TEXT NOT NULL,
    plugin_id TEXT NOT NULL CHECK (length(plugin_id) BETWEEN 2 AND 24 AND plugin_id NOT GLOB '*[^a-z0-9-]*'),
    channel TEXT NOT NULL CHECK (channel IN ('experimental', 'alpha', 'beta', 'stable', 'nightly')),
    revision INTEGER NOT NULL CHECK (typeof(revision) = 'integer' AND revision > 0),
    decision TEXT NOT NULL CHECK (decision IN ('approve', 'opt_in', 'revoke', 'withdraw')),
    -- Keep attribution after the account goes. The writer validates the current person.
    actor_id TEXT NOT NULL CHECK (length(actor_id) BETWEEN 1 AND 64),
    saved_at TEXT NOT NULL,
    scope TEXT,
    CHECK (receipt_id = plugin_id || ':' || channel || ':' || revision),
    CHECK ((decision IN ('approve', 'opt_in')) = (scope IS NOT NULL)),
    CHECK (scope IS NULL OR length(scope) BETWEEN 1 AND 65536),
    PRIMARY KEY (project_id, receipt_id),
    UNIQUE (project_id, plugin_id, channel, revision)
) WITHOUT ROWID;

CREATE INDEX idx_plugin_receipts_by_plugin ON plugin_permission_receipts(plugin_id, project_id);

-- An INSERT OR REPLACE cannot rewrite history either.
CREATE TRIGGER plugin_receipt_next BEFORE INSERT ON plugin_permission_receipts
WHEN NEW.revision IS NOT (
    SELECT coalesce(max(revision), 0) + 1 FROM plugin_permission_receipts
    WHERE project_id = NEW.project_id AND plugin_id = NEW.plugin_id AND channel = NEW.channel
)
BEGIN
    SELECT RAISE(ABORT, 'plugin_receipt_not_next');
END;
CREATE TRIGGER plugin_receipt_fixed_update BEFORE UPDATE ON plugin_permission_receipts
BEGIN
    SELECT RAISE(ABORT, 'plugin_receipt_fixed');
END;
CREATE TRIGGER plugin_receipt_fixed_delete BEFORE DELETE ON plugin_permission_receipts
BEGIN
    SELECT RAISE(ABORT, 'plugin_receipt_fixed');
END;
