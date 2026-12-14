-- L1 (CrewHub World): a VIEWER agent for a page that only looks. `viewer = 1` marks an EXTERNAL agent (CL-314: no lane, no pane, a key made by the
-- owner in the web) whose key opens an exact table of GET routes (`auth/builder.py` VIEWER_READ_ROUTES: the projects, a project, its board, the
-- team, the agents, tickets and what hangs under them, `/api/auth/me`, the events and their stream) and NOTHING else: no write of any kind, no
-- direct message, no person, no key, no attachment bytes. Paced per key like the reader (CL-313) with its own setting, logged in
-- the same `reader_reads` table, the same page for the owner.
--   * set at creation only, by the owner in the web: the column cannot change afterwards (trigger), like `external` and `reader`;
--   * only on an external agent that holds no role, and never together with `reader` (one key, one table: the reader's is the member
--     projects' tickets, the viewer's is the whole installation's reads). Several viewers may exist.
--   * its log is AGGREGATED (F4): one `reader_reads` row per (key, method, route, status, minute) with a `hits` count, not a row per call
--     (a page that polls every second would otherwise write 26 M rows a month per key into the one shared writer). `minute` is NULL for a
--     reader's rows, which stay one per call.
-- Add-only: one column with a default (no row is touched), two columns on `reader_reads` (`hits` default 1, `minute` NULL), a partial unique
-- index on the new column only, three triggers; the reader's triggers are not changed (their conditions are
-- repeated here with the viewer's own sentence).
ALTER TABLE agents ADD COLUMN viewer INTEGER NOT NULL DEFAULT 0 CHECK (viewer IN (0, 1));

ALTER TABLE reader_reads ADD COLUMN hits INTEGER NOT NULL DEFAULT 1;
ALTER TABLE reader_reads ADD COLUMN minute TEXT;
CREATE UNIQUE INDEX idx_reader_reads_minute ON reader_reads(agent_id, fingerprint, method, route, status, minute) WHERE minute IS NOT NULL;

CREATE TRIGGER trg_agent_viewer_fixed BEFORE UPDATE OF viewer ON agents
WHEN OLD.viewer != NEW.viewer
BEGIN
    SELECT RAISE(ABORT, 'an agent is made a viewer or not at creation and never changed');
END;

CREATE TRIGGER trg_agent_viewer_insert BEFORE INSERT ON agents
WHEN NEW.viewer = 1 AND (NEW.external != 1 OR NEW.reader = 1 OR NEW.is_crewhub_lead = 1 OR NEW.is_coordinator = 1 OR NEW.is_operator = 1
                         OR NEW.is_launcher = 1 OR NEW.is_builder_reader = 1)
BEGIN
    SELECT RAISE(ABORT, 'a viewer is an external agent with no role and is not a reader');
END;

CREATE TRIGGER trg_agent_viewer_update
BEFORE UPDATE OF is_crewhub_lead, is_coordinator, is_operator, is_launcher, is_builder_reader ON agents
WHEN NEW.viewer = 1 AND (NEW.is_crewhub_lead = 1 OR NEW.is_coordinator = 1 OR NEW.is_operator = 1
                         OR NEW.is_launcher = 1 OR NEW.is_builder_reader = 1)
BEGIN
    SELECT RAISE(ABORT, 'a viewer is an external agent with no role and is not a reader');
END;
