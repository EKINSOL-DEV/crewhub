-- Sidebar favourites and order (CL-16), per user. `position` is the order within the whole list; the
-- favourite group is the favourite rows in that order. Projects without a row sort after the stored ones.
CREATE TABLE user_project_prefs (
    user_id    TEXT NOT NULL REFERENCES users(principal_id) ON DELETE CASCADE,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    favorite   INTEGER NOT NULL DEFAULT 0 CHECK (favorite IN (0, 1)),
    position   INTEGER NOT NULL,
    PRIMARY KEY (user_id, project_id)
);
CREATE INDEX idx_user_project_prefs_project ON user_project_prefs(project_id);
