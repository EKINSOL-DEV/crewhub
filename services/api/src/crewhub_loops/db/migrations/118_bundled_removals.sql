-- CL-859 R1a (the owner's Q3-B): an admin may REMOVE one of the two bundled built-ins (`release-report`, `watchdog-nudge`), and the removal is a
-- RECORDED state the loader reads at start, so a removed built-in is told apart from a broken release (a package that is absent by accident is
-- FATAL; absent on purpose is a clean start). ADD-ONLY: one new table, its indexes and triggers; nothing existing is touched, nothing is inserted.
-- Nothing writes it yet (the removal and restore commands are slice RM): until then the table stays empty and no built-in is removed.
--
-- WITHOUT ROWID with an explicit primary key (`id`, assigned by the writer): a rowid table lets an INSERT OR REPLACE delete the LIVE record
-- WITHOUT firing the delete trigger, which would silently RESTORE a removed built-in. Without a rowid the only conflicts left are the keys, and
-- the BEFORE INSERT trigger refuses a row that conflicts on ANY of them (the id, (plugin_id, revision), or the live plugin_id).
-- History is kept: a restore sets `restored_by` and `restored_at` ONCE and nothing else; there is no DELETE. Principals are TEXT with no
-- foreign key (CL-853's convention). The names are the two exact ones, as a CHECK.
CREATE TABLE bundled_removals (
    id          TEXT NOT NULL PRIMARY KEY CHECK (length(id) BETWEEN 1 AND 64),
    plugin_id   TEXT NOT NULL CHECK (plugin_id IN ('release-report', 'watchdog-nudge')),
    removed_by  TEXT NOT NULL CHECK (length(removed_by) BETWEEN 1 AND 64),
    removed_at  TEXT NOT NULL,
    reason      TEXT NOT NULL CHECK (length(reason) BETWEEN 1 AND 300),
    revision    INTEGER NOT NULL CHECK (revision >= 1),
    restored_by TEXT CHECK (restored_by IS NULL OR length(restored_by) BETWEEN 1 AND 64),
    restored_at TEXT,
    CHECK ((restored_by IS NULL) = (restored_at IS NULL))
) WITHOUT ROWID;

CREATE UNIQUE INDEX bundled_removals_revision ON bundled_removals (plugin_id, revision);
CREATE UNIQUE INDEX bundled_removals_live ON bundled_removals (plugin_id) WHERE restored_at IS NULL;

CREATE TRIGGER bundled_removals_no_conflict BEFORE INSERT ON bundled_removals
WHEN EXISTS (SELECT 1 FROM bundled_removals WHERE id = NEW.id)
  OR EXISTS (SELECT 1 FROM bundled_removals WHERE plugin_id = NEW.plugin_id AND revision = NEW.revision)
  OR (NEW.restored_at IS NULL AND EXISTS (SELECT 1 FROM bundled_removals WHERE plugin_id = NEW.plugin_id AND restored_at IS NULL))
BEGIN
    SELECT RAISE(ABORT, 'bundled_removals: the id, the revision or the live record of this plugin already exists');
END;

-- a new record is a removal (never born restored), and its revision is the next one of its plugin
CREATE TRIGGER bundled_removals_next_revision BEFORE INSERT ON bundled_removals
WHEN NEW.restored_at IS NOT NULL
  OR NEW.revision <> COALESCE((SELECT MAX(revision) FROM bundled_removals WHERE plugin_id = NEW.plugin_id), 0) + 1
BEGIN
    SELECT RAISE(ABORT, 'bundled_removals: a new record is a removal with the next revision of its plugin');
END;

-- a restore sets restored_by and restored_at once and changes nothing else
CREATE TRIGGER bundled_removals_restore_once BEFORE UPDATE ON bundled_removals
WHEN OLD.restored_at IS NOT NULL
  OR NEW.restored_at IS NULL
  OR NEW.id IS NOT OLD.id OR NEW.plugin_id IS NOT OLD.plugin_id OR NEW.removed_by IS NOT OLD.removed_by
  OR NEW.removed_at IS NOT OLD.removed_at OR NEW.reason IS NOT OLD.reason OR NEW.revision IS NOT OLD.revision
BEGIN
    SELECT RAISE(ABORT, 'bundled_removals: a record changes once, by its restore, and nothing else');
END;

CREATE TRIGGER bundled_removals_no_delete BEFORE DELETE ON bundled_removals
BEGIN
    SELECT RAISE(ABORT, 'bundled_removals: history is kept, nothing is deleted');
END;
