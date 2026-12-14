-- CL-41 AG4a (CL-54): the export generations (PLAN-crewhub-loops-agents §2.1, §3.3).
--
-- One bundle, one row (R13). A bundle is `agents.tsv`, `MODELS.md` and `nameplates.toml` as crewhub-loops
-- generates them. `checksums` is what identifies it: the sha256 per file, which the host writes into its marker
-- and the boot check compares. The columns of the plan are `id`, `checksums`, `exported_at`, `by`,
-- `installed_at`, `state`; added here:
--   * `sources`   the sha256 per file the bundle was made against (the files of the host at that moment);
--   * `files`     the texts of the bundle, so that `GET /api/agents/export` answers without the host. NULL once
--                 the generation is old (`domain/export.py` keeps the texts of the newest ones);
--   * `diff`      the semantic diff between the sources and the bundle, which the owner approves (AG4b);
--   * `authority` who decided when the bundle was made: a bundle of stage 1 (`files`) is never installed;
--   * `installed_by`.
-- The number of this file is given at merge (026 on main 2904579).

CREATE TABLE export_generations (
    id           TEXT PRIMARY KEY
                 CHECK (length(id) = 15 AND id GLOB 'eg_*' AND substr(id, 4) NOT GLOB '*[^0-9A-Z]*'),
    checksums    TEXT NOT NULL CHECK (json_valid(checksums) AND json_type(checksums) = 'object'),
    sources      TEXT NOT NULL CHECK (json_valid(sources) AND json_type(sources) = 'object'),
    files        TEXT CHECK (files IS NULL OR (json_valid(files) AND json_type(files) = 'object')),
    diff         TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(diff) AND json_type(diff) = 'object'),
    authority    TEXT NOT NULL CHECK (authority IN ('files', 'db')),
    exported_at  TEXT NOT NULL,
    "by"         TEXT NOT NULL REFERENCES principals(id),
    installed_at TEXT,
    installed_by TEXT REFERENCES principals(id),
    state        TEXT NOT NULL DEFAULT 'exported' CHECK (state IN ('exported', 'installed', 'superseded')),
    CHECK ((state = 'exported') = (installed_at IS NULL)),
    CHECK ((installed_at IS NULL) = (installed_by IS NULL)),
    CHECK (authority = 'db' OR state = 'exported')
);
CREATE INDEX idx_export_generations_time ON export_generations(exported_at, id);

-- What a generation is never changes: a marker on the host names these checksums. A generation is not deleted
-- either; its texts may go (`files` to NULL). An installed generation never reads as not installed again; a
-- superseded one may be installed again (the rollback of §3.3).
CREATE TRIGGER trg_export_generations_bound BEFORE UPDATE ON export_generations
WHEN NEW.id IS NOT OLD.id OR NEW.checksums IS NOT OLD.checksums OR NEW.sources IS NOT OLD.sources
  OR NEW.diff IS NOT OLD.diff OR NEW.authority IS NOT OLD.authority
  OR NEW.exported_at IS NOT OLD.exported_at OR NEW."by" IS NOT OLD."by"
  OR (NEW.files IS NOT OLD.files AND NEW.files IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'export_generation_fixed');
END;
CREATE TRIGGER trg_export_generations_state BEFORE UPDATE OF state ON export_generations
WHEN OLD.state <> 'exported' AND NEW.state = 'exported'
BEGIN
    SELECT RAISE(ABORT, 'export_generation_state');
END;
CREATE TRIGGER trg_export_generations_del BEFORE DELETE ON export_generations
BEGIN
    SELECT RAISE(ABORT, 'export_generation_fixed');
END;
