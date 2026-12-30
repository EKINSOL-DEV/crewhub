-- CL-854: ADD-ONLY. A status of a plugin is a word ON TOP of a built-in status: `tickets.status` stays one of the five, and no column, index or
-- trigger of an existing table changes. One row per ticket: the word that was chosen last.
-- It counts only while the ticket has not changed its status since (`since` = `tickets.status_changed_at` at that moment) and the plugin is loaded,
-- on in the project, and still declares the word (`domain/plugin_status.py`). Every other row is read by nobody, so nothing has to clean it up.
CREATE TABLE ticket_plugin_status (
    ticket_id TEXT PRIMARY KEY REFERENCES tickets(id) ON DELETE CASCADE,
    plugin_id TEXT NOT NULL CHECK (length(plugin_id) BETWEEN 2 AND 24 AND plugin_id NOT GLOB '*[^a-z0-9-]*'),
    status_id TEXT NOT NULL CHECK (length(status_id) BETWEEN 1 AND 24 AND status_id NOT GLOB '*[^a-z0-9-]*'),
    since TEXT NOT NULL,
    -- Keep attribution after the account goes. The writer validates the current person.
    set_by TEXT NOT NULL,
    set_at TEXT NOT NULL
) WITHOUT ROWID;

-- `ticket_history.field` is a foreign key to these names (106, 107), so a new name is one INSERT. No line of history is written here.
INSERT INTO ticket_history_fields (id) VALUES ('plugin_status');
