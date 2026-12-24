-- How far each plugin was told of what happened (`plugins/after_events.py`). No seed: a plugin
-- hears what happens from its first start with a subscriber on, never what was before.
CREATE TABLE plugin_event_marks (
    plugin_id TEXT NOT NULL PRIMARY KEY CHECK (length(plugin_id) BETWEEN 2 AND 24 AND plugin_id NOT GLOB '*[^a-z0-9-]*'),
    seq INTEGER NOT NULL CHECK (typeof(seq) = 'integer' AND seq >= 0)
) WITHOUT ROWID;
