-- AG8a follow-up (CL-72, Astra rounds 5 and 6).
--
-- 1. Notifications. 030's update trigger watched only `recipient_id`, so `sent_at` could be set with the alias as
--    recipient and cleared again: an unsent, unclaimed notification addressed to an alias, claimable by g-man's
--    drain. The trigger now fires on any update. Rows that already slipped through (unsent, unclaimed, alias
--    recipient) are repaired here: their recipient becomes the successor, hop by hop (chains are at most four
--    long). The old trigger is dropped first so the repair is not refused; the new one follows the repair.
DROP TRIGGER trg_alias_notifications_upd;
UPDATE notifications
   SET recipient_id = (SELECT a.successor_id FROM agents a WHERE a.principal_id = notifications.recipient_id)
 WHERE sent_at IS NULL AND claimed_at IS NULL
   AND recipient_id IN (SELECT principal_id FROM agents WHERE disabled = 1 AND successor_id IS NOT NULL);
UPDATE notifications
   SET recipient_id = (SELECT a.successor_id FROM agents a WHERE a.principal_id = notifications.recipient_id)
 WHERE sent_at IS NULL AND claimed_at IS NULL
   AND recipient_id IN (SELECT principal_id FROM agents WHERE disabled = 1 AND successor_id IS NOT NULL);
UPDATE notifications
   SET recipient_id = (SELECT a.successor_id FROM agents a WHERE a.principal_id = notifications.recipient_id)
 WHERE sent_at IS NULL AND claimed_at IS NULL
   AND recipient_id IN (SELECT principal_id FROM agents WHERE disabled = 1 AND successor_id IS NOT NULL);
UPDATE notifications
   SET recipient_id = (SELECT a.successor_id FROM agents a WHERE a.principal_id = notifications.recipient_id)
 WHERE sent_at IS NULL AND claimed_at IS NULL
   AND recipient_id IN (SELECT principal_id FROM agents WHERE disabled = 1 AND successor_id IS NOT NULL);
CREATE TRIGGER trg_alias_notifications_upd BEFORE UPDATE ON notifications
WHEN NEW.sent_at IS NULL AND NEW.claimed_at IS NULL
 AND EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;

-- 2. Watchers. 030 guarded only the watcher rows of open tickets, so a watcher of a Done ticket could name the
--    alias and break the watchdog after the ticket was reopened. The guard now covers every watcher row,
--    whatever the ticket's status. Existing rows that name an alias move to the successor first (hop by hop, like the notifications).
DROP TRIGGER trg_alias_watch_ins;
DROP TRIGGER trg_alias_watch_upd;
UPDATE ticket_watch
   SET delivery_recipient_id = COALESCE((SELECT a.successor_id FROM agents a WHERE a.principal_id = ticket_watch.delivery_recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL), delivery_recipient_id),
       observed_assignee = COALESCE((SELECT a.successor_id FROM agents a WHERE a.principal_id = ticket_watch.observed_assignee AND a.disabled = 1 AND a.successor_id IS NOT NULL), observed_assignee);
UPDATE ticket_watch
   SET delivery_recipient_id = COALESCE((SELECT a.successor_id FROM agents a WHERE a.principal_id = ticket_watch.delivery_recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL), delivery_recipient_id),
       observed_assignee = COALESCE((SELECT a.successor_id FROM agents a WHERE a.principal_id = ticket_watch.observed_assignee AND a.disabled = 1 AND a.successor_id IS NOT NULL), observed_assignee);
UPDATE ticket_watch
   SET delivery_recipient_id = COALESCE((SELECT a.successor_id FROM agents a WHERE a.principal_id = ticket_watch.delivery_recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL), delivery_recipient_id),
       observed_assignee = COALESCE((SELECT a.successor_id FROM agents a WHERE a.principal_id = ticket_watch.observed_assignee AND a.disabled = 1 AND a.successor_id IS NOT NULL), observed_assignee);
UPDATE ticket_watch
   SET delivery_recipient_id = COALESCE((SELECT a.successor_id FROM agents a WHERE a.principal_id = ticket_watch.delivery_recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL), delivery_recipient_id),
       observed_assignee = COALESCE((SELECT a.successor_id FROM agents a WHERE a.principal_id = ticket_watch.observed_assignee AND a.disabled = 1 AND a.successor_id IS NOT NULL), observed_assignee);
CREATE TRIGGER trg_alias_watch_ins BEFORE INSERT ON ticket_watch
WHEN EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.delivery_recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
   OR EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.observed_assignee AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
CREATE TRIGGER trg_alias_watch_upd BEFORE UPDATE ON ticket_watch
WHEN EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.delivery_recipient_id AND a.disabled = 1 AND a.successor_id IS NOT NULL)
   OR EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = NEW.observed_assignee AND a.disabled = 1 AND a.successor_id IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'agent_renamed');
END;
