-- CL-314: what an external bot that writes may do: which agents its writes wake, and how many comments and new tickets it writes in an hour.
-- ADD-ONLY: two tables, two indexes, two triggers. No existing row changes and both tables start EMPTY.
--   * no row in external_agent_wakes: a bot wakes nobody. No row in external_agent_limits: 20 an hour (`domain/external_limits.py`).
--   * the index holds only the three kinds of event that count, by who wrote them.
--   * the triggers are the lock for a ROLLBACK, as in 064: the previous build on this database (CHL_ALLOW_NEWER_SCHEMA=1) does not know the tables.
--     This build asks `domain/external_limits.py` first and says why it refuses, so here they only stand behind it. They ask nothing of a write by
--     anybody who is not an external agent.
--   * whoever makes `deliveries` or `events` again (as 108 did) makes their trigger again.
CREATE TABLE external_agent_limits (
    agent_id TEXT PRIMARY KEY REFERENCES agents(principal_id) ON DELETE CASCADE,
    per_hour INTEGER NOT NULL CHECK (per_hour BETWEEN 1 AND 120)
);

CREATE TABLE external_agent_wakes (
    agent_id TEXT NOT NULL REFERENCES agents(principal_id) ON DELETE CASCADE,
    lead_id  TEXT NOT NULL REFERENCES agents(principal_id) ON DELETE CASCADE,
    PRIMARY KEY (agent_id, lead_id)
);
CREATE INDEX idx_external_agent_wakes_lead ON external_agent_wakes(lead_id);

CREATE INDEX idx_events_written ON events(actor_id, ts) WHERE type IN ('comment.created', 'ticket.created', 'report.commented');

-- Ignored and not refused: `Tx.add_delivery` of every build takes a delivery that was not made (`trg_tutorial_no_delivery`), and the write goes on.
CREATE TRIGGER trg_external_agent_wakes BEFORE INSERT ON deliveries
WHEN EXISTS (SELECT 1 FROM events e JOIN agents a ON a.principal_id = e.actor_id AND a.external = 1
             WHERE e.seq = NEW.event_seq
               AND NOT EXISTS (SELECT 1 FROM external_agent_wakes w WHERE w.agent_id = e.actor_id AND w.lead_id = NEW.recipient_id))
BEGIN
    SELECT RAISE(IGNORE);
END;

CREATE TRIGGER trg_external_agent_limit BEFORE INSERT ON events
WHEN NEW.type IN ('comment.created', 'ticket.created', 'report.commented')
 AND EXISTS (SELECT 1 FROM agents WHERE principal_id = NEW.actor_id AND external = 1)
 AND (SELECT count(*) FROM events
      WHERE actor_id = NEW.actor_id AND type IN ('comment.created', 'ticket.created', 'report.commented')
        AND ts > strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-1 hour'))
     >= COALESCE((SELECT per_hour FROM external_agent_limits WHERE agent_id = NEW.actor_id), 20)
BEGIN
    SELECT RAISE(ABORT, 'an external agent wrote its number of comments and tickets for this hour');
END;
