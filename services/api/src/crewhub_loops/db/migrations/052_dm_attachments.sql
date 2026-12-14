-- CL-179: an attachment can be bound to a chat message (a DM), the way one is bound to a ticket. `dm_message_id` is set in the send/reply
-- transaction and makes the attachment readable by the principals who can read that message (the thread's agent and the human admins), never
-- by anybody else; an unbound draft stays its uploader's. A bound attachment (to a ticket OR a message, never both) is never swept by the janitor
-- (it ignores rows with bound_at). Add-only (one column, one index, two triggers): no rebuild.
ALTER TABLE attachments ADD COLUMN dm_message_id TEXT REFERENCES dm_messages(id);
CREATE INDEX idx_attachments_dm_message ON attachments(dm_message_id) WHERE dm_message_id IS NOT NULL;
-- One home only: a message's attachment is not a ticket's and the other way round.
CREATE TRIGGER trg_attachments_dm_not_ticket_ins BEFORE INSERT ON attachments
WHEN NEW.dm_message_id IS NOT NULL AND NEW.ticket_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'an attachment is on a ticket or on a message, not both');
END;
CREATE TRIGGER trg_attachments_dm_not_ticket_upd BEFORE UPDATE OF dm_message_id, ticket_id ON attachments
WHEN NEW.dm_message_id IS NOT NULL AND NEW.ticket_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'an attachment is on a ticket or on a message, not both');
END;
