-- CL-859 W3e-1: the EVIDENCE of the shadow of a bundled built-in (`watchdog-nudge` first). A shadow asks the plugin the question core
-- already answered, on the same frozen facts, and COMPARES; the plugin's answer is never used. These tables hold what was seen, so that a
-- window of comparison can be approved or refused later, by counts, and never by anyone's memory. ADD-ONLY: four new tables, their triggers
-- and indexes; nothing existing is touched and nothing is inserted. Nothing writes them yet (W3e-2 wires the call sites, off by default).
--
-- Append-only, WITHOUT ROWID with an explicit primary key wherever the key is the point: a rowid table lets an INSERT OR REPLACE delete a
-- row WITHOUT firing the delete trigger, which would silently rewrite a case or LOWER a count an approval names. Without a rowid the only
-- conflict left is the key, and a BEFORE INSERT trigger refuses a row that conflicts on it. No writer uses OR REPLACE or an upsert: the
-- counter is UPDATE-then-INSERT, and its update trigger refuses a count that does not go up. Principals are not named here at all: a
-- feature id, a hook, a kind (fixed words) and numbers only; never a ticket, a person or a text (a case holds a digest).

-- one row per start of the server that shadowed: `boot_id` is assigned by the database (monotonic), which a WITHOUT ROWID table cannot do,
-- so this one is a rowid table by design and the BEFORE INSERT trigger refuses an explicit existing id. `stopped_at` is set once, by a clean
-- stop; `accounted_at` once, by the window that counted the boot (a boot with no `stopped_at` is an unclean one: it restarts the window).
CREATE TABLE builtin_shadow_boots (
    boot_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at   TEXT NOT NULL,
    stopped_at   TEXT,
    accounted_at TEXT
);

CREATE TRIGGER builtin_shadow_boots_no_conflict BEFORE INSERT ON builtin_shadow_boots
WHEN NEW.boot_id IS NOT NULL AND EXISTS (SELECT 1 FROM builtin_shadow_boots WHERE boot_id = NEW.boot_id)
BEGIN
    SELECT RAISE(ABORT, 'builtin_shadow_boots: this boot already exists');
END;

CREATE TRIGGER builtin_shadow_boots_set_once BEFORE UPDATE ON builtin_shadow_boots
WHEN NEW.boot_id IS NOT OLD.boot_id OR NEW.started_at IS NOT OLD.started_at
  OR (OLD.stopped_at IS NOT NULL AND NEW.stopped_at IS NOT OLD.stopped_at)
  OR (OLD.accounted_at IS NOT NULL AND NEW.accounted_at IS NOT OLD.accounted_at)
  OR (NEW.stopped_at IS NULL AND NEW.accounted_at IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'builtin_shadow_boots: stopped_at and accounted_at are set once and nothing else changes');
END;

CREATE TRIGGER builtin_shadow_boots_no_delete BEFORE DELETE ON builtin_shadow_boots
BEGIN
    SELECT RAISE(ABORT, 'builtin_shadow_boots: history is kept, nothing is deleted');
END;

-- the counter: how many times each question was answered, by outcome, per day and boot. It only goes up.
CREATE TABLE builtin_shadow (
    feature_id TEXT    NOT NULL CHECK (feature_id IN ('watchdog-nudge', 'release-report')),
    hook       TEXT    NOT NULL CHECK (length(hook) BETWEEN 1 AND 64),
    kind       TEXT    NOT NULL CHECK (length(kind) BETWEEN 1 AND 32),
    outcome    TEXT    NOT NULL CHECK (outcome IN ('equal', 'differ', 'missing', 'error', 'skipped')),
    day        TEXT    NOT NULL CHECK (length(day) = 10),
    boot_id    INTEGER NOT NULL REFERENCES builtin_shadow_boots (boot_id),
    count      INTEGER NOT NULL CHECK (typeof(count) = 'integer' AND count >= 1),
    PRIMARY KEY (feature_id, hook, kind, outcome, day, boot_id)
) WITHOUT ROWID;

CREATE TRIGGER builtin_shadow_no_conflict BEFORE INSERT ON builtin_shadow
WHEN EXISTS (SELECT 1 FROM builtin_shadow WHERE feature_id = NEW.feature_id AND hook = NEW.hook AND kind = NEW.kind
                                               AND outcome = NEW.outcome AND day = NEW.day AND boot_id = NEW.boot_id)
BEGIN
    SELECT RAISE(ABORT, 'builtin_shadow: this counter already exists, it is raised, never replaced');
END;

CREATE TRIGGER builtin_shadow_count_only_up BEFORE UPDATE ON builtin_shadow
WHEN NEW.feature_id IS NOT OLD.feature_id OR NEW.hook IS NOT OLD.hook OR NEW.kind IS NOT OLD.kind
  OR NEW.outcome IS NOT OLD.outcome OR NEW.day IS NOT OLD.day OR NEW.boot_id IS NOT OLD.boot_id
  OR NEW.count <= OLD.count
BEGIN
    SELECT RAISE(ABORT, 'builtin_shadow: only the count changes, and only upward');
END;

CREATE TRIGGER builtin_shadow_no_delete BEFORE DELETE ON builtin_shadow
BEGIN
    SELECT RAISE(ABORT, 'builtin_shadow: evidence is kept, nothing is deleted');
END;

-- a case: ONE result that differs (or a slow one: an equal answer too), as a digest of the two answers, never the data; capped per key by the writer.
CREATE TABLE builtin_shadow_cases (
    id         TEXT    NOT NULL PRIMARY KEY CHECK (length(id) BETWEEN 1 AND 64),
    feature_id TEXT    NOT NULL CHECK (feature_id IN ('watchdog-nudge', 'release-report')),
    hook       TEXT    NOT NULL CHECK (length(hook) BETWEEN 1 AND 64),
    kind       TEXT    NOT NULL CHECK (length(kind) BETWEEN 1 AND 32),
    outcome    TEXT    NOT NULL CHECK (outcome IN ('equal', 'differ', 'missing', 'error', 'skipped')),
    slow       INTEGER NOT NULL CHECK (slow IN (0, 1)),
    digest     TEXT    NOT NULL CHECK (length(digest) = 64),
    day        TEXT    NOT NULL CHECK (length(day) = 10),
    boot_id    INTEGER NOT NULL REFERENCES builtin_shadow_boots (boot_id),
    created_at TEXT    NOT NULL,
    CHECK (outcome <> 'equal' OR slow = 1)
) WITHOUT ROWID;

CREATE INDEX builtin_shadow_cases_key ON builtin_shadow_cases (feature_id, hook, kind, outcome, boot_id);

-- a taint: evidence that was LOST (a write that did not happen, a call that was not made, a worker that did not stop). A window with a
-- taint is not approved. The reasons are the fixed words below.
CREATE TABLE builtin_shadow_taints (
    id         TEXT    NOT NULL PRIMARY KEY CHECK (length(id) BETWEEN 1 AND 64),
    feature_id TEXT    NOT NULL CHECK (feature_id IN ('watchdog-nudge', 'release-report')),
    reason     TEXT    NOT NULL CHECK (reason IN ('write_busy', 'write_failed', 'worker_hung', 'queue_full', 'budget', 'worker_failed', 'stopped_early')),
    day        TEXT    NOT NULL CHECK (length(day) = 10),
    boot_id    INTEGER NOT NULL REFERENCES builtin_shadow_boots (boot_id),
    created_at TEXT    NOT NULL
) WITHOUT ROWID;

CREATE TRIGGER builtin_shadow_cases_no_conflict BEFORE INSERT ON builtin_shadow_cases
WHEN EXISTS (SELECT 1 FROM builtin_shadow_cases WHERE id = NEW.id)
BEGIN
    SELECT RAISE(ABORT, 'builtin_shadow_cases: this case already exists');
END;

CREATE TRIGGER builtin_shadow_cases_no_update BEFORE UPDATE ON builtin_shadow_cases
BEGIN
    SELECT RAISE(ABORT, 'builtin_shadow_cases: a case is never changed');
END;

CREATE TRIGGER builtin_shadow_cases_no_delete BEFORE DELETE ON builtin_shadow_cases
BEGIN
    SELECT RAISE(ABORT, 'builtin_shadow_cases: evidence is kept, nothing is deleted');
END;

CREATE TRIGGER builtin_shadow_taints_no_conflict BEFORE INSERT ON builtin_shadow_taints
WHEN EXISTS (SELECT 1 FROM builtin_shadow_taints WHERE id = NEW.id)
BEGIN
    SELECT RAISE(ABORT, 'builtin_shadow_taints: this taint already exists');
END;

CREATE TRIGGER builtin_shadow_taints_no_update BEFORE UPDATE ON builtin_shadow_taints
BEGIN
    SELECT RAISE(ABORT, 'builtin_shadow_taints: a taint is never changed');
END;

CREATE TRIGGER builtin_shadow_taints_no_delete BEFORE DELETE ON builtin_shadow_taints
BEGIN
    SELECT RAISE(ABORT, 'builtin_shadow_taints: evidence is kept, nothing is deleted');
END;
