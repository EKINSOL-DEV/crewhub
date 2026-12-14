-- Activity "new since you last looked" (CL-25): the highest event seq a person has marked as seen.
-- Existing people start at the current tail, so history is not suddenly all new; new people start at 0.
ALTER TABLE users ADD COLUMN activity_seen_seq INTEGER NOT NULL DEFAULT 0;
UPDATE users SET activity_seen_seq = COALESCE((SELECT MAX(seq) FROM events), 0);
