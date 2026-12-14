-- CL-313: a READ-ONLY agent for a bot. `reader = 1` marks an EXTERNAL agent (CL-314: no lane, no pane, a key made by the owner in the web) whose key
-- opens an exact table of GET routes and nothing else (`auth/builder.py` READER_READ_ROUTES), paced per key and logged per call.
--   * set at creation only, by the owner in the web: the column cannot change afterwards (trigger), like `external`;
--   * only on an external agent that holds no role (triggers: the backstop of the sentences the routes give). Several readers may exist
--     (unlike the builder key's one flag).
-- Add-only: one column with a default (no row is touched), three triggers, one new table.
ALTER TABLE agents ADD COLUMN reader INTEGER NOT NULL DEFAULT 0 CHECK (reader IN (0, 1));

CREATE TRIGGER trg_agent_reader_fixed BEFORE UPDATE OF reader ON agents
WHEN OLD.reader != NEW.reader
BEGIN
    SELECT RAISE(ABORT, 'an agent is made a reader or not at creation and never changed');
END;

CREATE TRIGGER trg_agent_reader_insert BEFORE INSERT ON agents
WHEN NEW.reader = 1 AND (NEW.external != 1 OR NEW.is_crewhub_lead = 1 OR NEW.is_coordinator = 1 OR NEW.is_operator = 1
                         OR NEW.is_launcher = 1 OR NEW.is_builder_reader = 1)
BEGIN
    SELECT RAISE(ABORT, 'a reader is an external agent with no role');
END;

CREATE TRIGGER trg_agent_reader_update
BEFORE UPDATE OF is_crewhub_lead, is_coordinator, is_operator, is_launcher, is_builder_reader ON agents
WHEN NEW.reader = 1 AND (NEW.is_crewhub_lead = 1 OR NEW.is_coordinator = 1 OR NEW.is_operator = 1
                         OR NEW.is_launcher = 1 OR NEW.is_builder_reader = 1)
BEGIN
    SELECT RAISE(ABORT, 'a reader is an external agent with no role');
END;

-- One row per request of a reader key (the 429s and the 403s too): the route TEMPLATE, the member project's slug only when the request resolved
-- to one, the status. Never a query text, a ticket ref, a body, a header or the key. The owner reads it (GET /api/agents/{name}/reads).
CREATE TABLE reader_reads (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    agent_id    TEXT NOT NULL REFERENCES agents(principal_id),
    fingerprint TEXT NOT NULL CHECK (length(fingerprint) = 12),
    method      TEXT NOT NULL,
    route       TEXT NOT NULL,
    project     TEXT,
    status      INTEGER NOT NULL
);
CREATE INDEX idx_reader_reads_agent ON reader_reads(agent_id, id);

-- The comment the server posts with a person's grill answers keeps a lasting identity here, independent of its text (its author may edit the
-- heading away or delete it): a reader never sees a comment listed in this table, in the comments or in the history (every history entry
-- of a listed id is left out). The backfill lists the summaries that already exist, from EVERY version of a comment: its current text and
-- the old and new excerpt of every edit and delete in the ticket's history (a comment has no other revisions), so a heading removed before
-- this migration is found by the edit that removed it.
CREATE TABLE grill_summaries (
    comment_id TEXT PRIMARY KEY,
    ticket_id  TEXT NOT NULL
);
CREATE INDEX idx_grill_summaries_ticket ON grill_summaries(ticket_id);
-- BACKFILL (the test runs exactly this statement again)
INSERT OR IGNORE INTO grill_summaries (comment_id, ticket_id)
SELECT id, ticket_id FROM comments
WHERE substr(body_text, 1, 21) = 'Answers to the grill:' OR substr(body_text, 1, 25) = 'Answers to the questions:'
UNION
SELECT json_extract(v, '$.commentId'), ticket_id FROM (
    SELECT ticket_id, old AS v FROM ticket_history WHERE field IN ('comment.edited', 'comment.deleted') AND json_valid(old)
    UNION ALL
    SELECT ticket_id, new AS v FROM ticket_history WHERE field IN ('comment.edited', 'comment.deleted') AND json_valid(new)
)
WHERE json_extract(v, '$.commentId') IS NOT NULL
  AND (substr(json_extract(v, '$.text'), 1, 21) = 'Answers to the grill:' OR substr(json_extract(v, '$.text'), 1, 25) = 'Answers to the questions:');
