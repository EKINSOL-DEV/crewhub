-- CL-319: the previous text of a ticket's DESCRIPTION is kept. A body change used to leave one history row with a 500-character
-- snippet of the old and the new text (who and when, never the whole old text). Now the same transaction also keeps the previous
-- envelope and its plain text, with who replaced it, when, and the ticket version the text had.
--   * ONLY the text of the description: its envelope (TipTap JSON) and its plain text. Never an attachment's bytes (an image is in the
--     envelope by its attachment id; the revision does not copy or pin the file), never comments, never other fields.
--   * append-only: an update or a delete is refused by trigger (like audit_entries).
-- Bundled (CL-316): an admin-scope key can never end up on an external agent by MOVING a key row either (064 refuses the INSERT).
-- Create-only: no existing row is touched.
CREATE TABLE ticket_body_revisions (
    id        INTEGER PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES tickets(id),
    version   INTEGER NOT NULL,                 -- the ticket version this text had before the change
    actor_id  TEXT NOT NULL REFERENCES principals(id),   -- who replaced it
    ts        TEXT NOT NULL,
    body_json TEXT,                             -- the previous envelope, whole (NULL: there was no description)
    body_text TEXT NOT NULL DEFAULT ''          -- its plain text
);
CREATE INDEX idx_body_revisions_ticket ON ticket_body_revisions(ticket_id, id);

CREATE TRIGGER trg_body_revisions_no_update BEFORE UPDATE ON ticket_body_revisions
BEGIN
    SELECT RAISE(ABORT, 'body_revisions_append_only');
END;

CREATE TRIGGER trg_body_revisions_no_delete BEFORE DELETE ON ticket_body_revisions
BEGIN
    SELECT RAISE(ABORT, 'body_revisions_append_only');
END;

CREATE TRIGGER trg_external_agent_no_admin_key_move BEFORE UPDATE OF agent_id, scope ON agent_keys
WHEN NEW.scope = 'admin' AND EXISTS (SELECT 1 FROM agents WHERE principal_id = NEW.agent_id AND external = 1)
BEGIN
    SELECT RAISE(ABORT, 'an external agent has no admin-scope key');
END;
