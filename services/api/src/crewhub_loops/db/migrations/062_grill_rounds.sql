-- CL-272: the Grill machinery opens to every ticket: a ticket may be asked more than once (a `round` per POST; the positions keep running across
-- rounds, so UNIQUE (ticket_id, position) stays), and a question may offer choices (`options`, a JSON list of at most 6 short labels; NULL = free text)
-- and name a recommended answer (`recommended`). Every existing row is round 1 with free text. Nothing is moved or deleted.
ALTER TABLE ticket_grill ADD COLUMN round INTEGER NOT NULL DEFAULT 1 CHECK (round >= 1);
ALTER TABLE ticket_grill ADD COLUMN options TEXT;
ALTER TABLE ticket_grill ADD COLUMN recommended TEXT;
