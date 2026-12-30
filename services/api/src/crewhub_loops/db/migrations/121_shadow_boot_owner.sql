-- Only the watchdog created boots before this migration. Even an empty boot
-- records a possible crash, so ownership cannot be inferred from its counters.
ALTER TABLE builtin_shadow_boots ADD COLUMN feature_id TEXT NOT NULL DEFAULT 'watchdog-nudge'
    CHECK (feature_id IN ('watchdog-nudge', 'release-report'));

CREATE TRIGGER builtin_shadow_boots_fixed_owner BEFORE UPDATE ON builtin_shadow_boots
WHEN NEW.feature_id IS NOT OLD.feature_id
BEGIN
    SELECT RAISE(ABORT, 'shadow boot owner cannot change');
END;

-- Each child already forbids changes to its key. Check new rows, and do
-- not allow an older, unmatched counter to be raised after the upgrade.
CREATE TRIGGER builtin_shadow_insert_owner AFTER INSERT ON builtin_shadow
WHEN NOT EXISTS (SELECT 1 FROM builtin_shadow_boots WHERE boot_id = NEW.boot_id AND feature_id = NEW.feature_id)
BEGIN
    SELECT RAISE(ABORT, 'shadow counter belongs to another boot');
END;

CREATE TRIGGER builtin_shadow_update_owner AFTER UPDATE ON builtin_shadow
WHEN NOT EXISTS (SELECT 1 FROM builtin_shadow_boots WHERE boot_id = NEW.boot_id AND feature_id = NEW.feature_id)
BEGIN
    SELECT RAISE(ABORT, 'shadow counter belongs to another boot');
END;

CREATE TRIGGER builtin_shadow_cases_owner AFTER INSERT ON builtin_shadow_cases
WHEN NOT EXISTS (SELECT 1 FROM builtin_shadow_boots WHERE boot_id = NEW.boot_id AND feature_id = NEW.feature_id)
BEGIN
    SELECT RAISE(ABORT, 'shadow case belongs to another boot');
END;

CREATE TRIGGER builtin_shadow_taints_owner AFTER INSERT ON builtin_shadow_taints
WHEN NOT EXISTS (SELECT 1 FROM builtin_shadow_boots WHERE boot_id = NEW.boot_id AND feature_id = NEW.feature_id)
BEGIN
    SELECT RAISE(ABORT, 'shadow taint belongs to another boot');
END;
