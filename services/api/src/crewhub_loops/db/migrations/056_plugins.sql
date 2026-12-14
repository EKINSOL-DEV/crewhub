-- CL-259 plugins: the core's two tables. A plugin's OWN tables (named `p_<id>_...`) and its own migration
-- numbers (1..n in its folder) are kept apart from the core's `user_version`: `plugin_schema` says how far
-- each plugin's own migrations have run, and a checksum of the applied files so a changed applied file is refused.
CREATE TABLE plugin_schema (
    plugin_id TEXT PRIMARY KEY CHECK (length(plugin_id) BETWEEN 2 AND 24
                                      AND plugin_id NOT GLOB '*[^a-z0-9-]*'),
    version   INTEGER NOT NULL CHECK (version >= 0),
    checksum  TEXT NOT NULL
);

-- Installed = the folder is in the release; switched on = a human admin turned it on for ONE project.
-- No row means off. The row is kept when it is switched off (the plugin's data stays either way).
CREATE TABLE project_plugins (
    project_id TEXT NOT NULL REFERENCES projects(id),
    plugin_id  TEXT NOT NULL CHECK (length(plugin_id) BETWEEN 2 AND 24
                                    AND plugin_id NOT GLOB '*[^a-z0-9-]*'),
    enabled    INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    revision   INTEGER NOT NULL CHECK (revision >= 1),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL REFERENCES principals(id),
    PRIMARY KEY (project_id, plugin_id)
);
