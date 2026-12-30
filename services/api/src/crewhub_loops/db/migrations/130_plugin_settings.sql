-- The settings a plugin declares in its plugin.json (`domain/plugin_settings.py`): what an admin
-- prepares, and what counts. No seed: without a published version a section reads its defaults.
-- `project_id` is '*' for the whole installation, the only scope there is now.
CREATE TABLE plugin_setting_drafts (
    plugin_id TEXT NOT NULL CHECK (length(plugin_id) BETWEEN 2 AND 24 AND plugin_id NOT GLOB '*[^a-z0-9-]*'),
    section TEXT NOT NULL CHECK (length(section) BETWEEN 1 AND 24 AND section NOT GLOB '*[^a-z0-9-]*'),
    project_id TEXT NOT NULL DEFAULT '*',
    -- goes up at every save, discard and publish, and never back: an old page cannot save over it
    draft_rev INTEGER NOT NULL CHECK (typeof(draft_rev) = 'integer' AND draft_rev > 0),
    body_json TEXT CHECK (body_json IS NULL OR length(body_json) BETWEEN 2 AND 65536),
    based_on INTEGER NOT NULL CHECK (typeof(based_on) = 'integer' AND based_on >= 0),
    -- Keep attribution after the account goes. The writer validates the current person.
    saved_by TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    PRIMARY KEY (plugin_id, section, project_id)
) WITHOUT ROWID;

-- An INSERT OR REPLACE would start the count again.
CREATE TRIGGER plugin_setting_draft_once BEFORE INSERT ON plugin_setting_drafts
WHEN EXISTS (
    SELECT 1 FROM plugin_setting_drafts
    WHERE plugin_id = NEW.plugin_id AND section = NEW.section AND project_id = NEW.project_id
)
BEGIN
    SELECT RAISE(ABORT, 'plugin_setting_draft_exists');
END;
CREATE TRIGGER plugin_setting_draft_next BEFORE UPDATE ON plugin_setting_drafts
WHEN NEW.draft_rev IS NOT OLD.draft_rev + 1 OR NEW.plugin_id IS NOT OLD.plugin_id
    OR NEW.section IS NOT OLD.section OR NEW.project_id IS NOT OLD.project_id
BEGIN
    SELECT RAISE(ABORT, 'plugin_setting_draft_not_next');
END;
CREATE TRIGGER plugin_setting_draft_stays BEFORE DELETE ON plugin_setting_drafts
BEGIN
    SELECT RAISE(ABORT, 'plugin_setting_draft_stays');
END;

CREATE TABLE plugin_setting_revisions (
    plugin_id TEXT NOT NULL CHECK (length(plugin_id) BETWEEN 2 AND 24 AND plugin_id NOT GLOB '*[^a-z0-9-]*'),
    section TEXT NOT NULL CHECK (length(section) BETWEEN 1 AND 24 AND section NOT GLOB '*[^a-z0-9-]*'),
    project_id TEXT NOT NULL DEFAULT '*',
    revision INTEGER NOT NULL CHECK (typeof(revision) = 'integer' AND revision > 0),
    body_json TEXT NOT NULL CHECK (length(body_json) BETWEEN 2 AND 65536),
    plugin_version TEXT NOT NULL,
    back_to INTEGER CHECK (back_to IS NULL OR (typeof(back_to) = 'integer' AND back_to BETWEEN 1 AND revision - 1)),
    reason TEXT NOT NULL CHECK (length(reason) BETWEEN 1 AND 300),
    published_by TEXT NOT NULL,
    published_at TEXT NOT NULL,
    PRIMARY KEY (plugin_id, section, project_id, revision)
) WITHOUT ROWID;

-- An INSERT OR REPLACE cannot rewrite history either.
CREATE TRIGGER plugin_setting_next BEFORE INSERT ON plugin_setting_revisions
WHEN NEW.revision IS NOT (
    SELECT coalesce(max(revision), 0) + 1 FROM plugin_setting_revisions
    WHERE plugin_id = NEW.plugin_id AND section = NEW.section AND project_id = NEW.project_id
)
BEGIN
    SELECT RAISE(ABORT, 'plugin_setting_not_next');
END;
CREATE TRIGGER plugin_setting_fixed_update BEFORE UPDATE ON plugin_setting_revisions
BEGIN
    SELECT RAISE(ABORT, 'plugin_setting_fixed');
END;
CREATE TRIGGER plugin_setting_fixed_delete BEFORE DELETE ON plugin_setting_revisions
BEGIN
    SELECT RAISE(ABORT, 'plugin_setting_fixed');
END;
