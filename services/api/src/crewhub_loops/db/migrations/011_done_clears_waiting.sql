-- CL-28 T39 (011): a ticket in Done or archived no longer waits on anyone. History first (it reads the old value),
-- then the clear; the second run finds no rows, so it is idempotent. Bumps version like any field change.
INSERT INTO ticket_history (ticket_id, actor_id, field, old, new, ts)
    SELECT id, 'system', 'waiting_on', json_quote(waiting_on_id), NULL, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    FROM tickets
    WHERE waiting_on_id IS NOT NULL AND (status = 'done' OR archived_at IS NOT NULL);

UPDATE tickets SET waiting_on_id = NULL, version = version + 1,
    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    WHERE waiting_on_id IS NOT NULL AND (status = 'done' OR archived_at IS NOT NULL);
