-- Host-owned deferred automation references. Only the opening row carries the
-- original snapshot. Keep attribution even if the actor or event later disappears.
CREATE TABLE automation_recovery (
    project_id TEXT NOT NULL REFERENCES projects(id),
    revision INTEGER NOT NULL CHECK (typeof(revision) = 'integer' AND revision > 0),
    event_seq INTEGER NOT NULL CHECK (typeof(event_seq) = 'integer' AND event_seq > 0),
    event_at TEXT,
    event_refs TEXT,
    result TEXT NOT NULL CHECK (result IN (
        'waiting', 'missed', 'expired', 'ran', 'partial', 'failed', 'no_action', 'dismissed'
    )),
    actor_id TEXT NOT NULL CHECK (length(actor_id) BETWEEN 1 AND 64),
    saved_at TEXT NOT NULL,
    CHECK ((result = 'waiting') = (event_refs IS NOT NULL)),
    CHECK ((result = 'waiting') = (event_at IS NOT NULL)),
    CHECK (event_refs IS NULL OR (length(CAST(event_refs AS BLOB)) BETWEEN 1 AND 65536
                                  AND json_valid(event_refs))),
    CHECK ((result = 'dismissed') = (actor_id <> 'system')),
    PRIMARY KEY (project_id, revision)
) WITHOUT ROWID;
CREATE INDEX idx_automation_recovery_event
    ON automation_recovery(project_id, event_seq, revision DESC);

-- The project revision also rejects INSERT OR REPLACE against any earlier entry.
CREATE TRIGGER automation_recovery_next BEFORE INSERT ON automation_recovery
WHEN NEW.revision IS NOT (
    SELECT coalesce(max(revision), 0) + 1 FROM automation_recovery WHERE project_id = NEW.project_id
) OR NOT CASE coalesce((
    SELECT result FROM automation_recovery
    WHERE project_id = NEW.project_id AND event_seq = NEW.event_seq
    ORDER BY revision DESC LIMIT 1
), 'absent')
    WHEN 'absent' THEN NEW.result = 'waiting' AND EXISTS (
        SELECT 1 FROM events
        WHERE seq = NEW.event_seq AND ts = NEW.event_at AND project_id = NEW.project_id
    )
    WHEN 'waiting' THEN NEW.result NOT IN ('waiting', 'dismissed')
    WHEN 'missed' THEN NEW.result IN ('expired', 'dismissed')
    WHEN 'expired' THEN NEW.result = 'dismissed'
    ELSE 0
END
BEGIN
    SELECT RAISE(ABORT, 'automation_recovery_not_next');
END;
CREATE TRIGGER automation_recovery_fixed_update BEFORE UPDATE ON automation_recovery
BEGIN
    SELECT RAISE(ABORT, 'automation_recovery_fixed');
END;
CREATE TRIGGER automation_recovery_fixed_delete BEFORE DELETE ON automation_recovery
BEGIN
    SELECT RAISE(ABORT, 'automation_recovery_fixed');
END;
