-- CL-253 piece 2b: a question may let the person choose SEVERAL of its options (`multiple`, 0 = one choice or free text as before). ADD-ONLY: one column with a default, no
-- rebuild, nothing moved or deleted: every existing question stays a single-choice or free-text one. The answer to a several-choice question is ordinary answer text
-- (the chosen labels, one paragraph, joined by `; `, then anything the person wrote): the pairs the agent receives stay plain text.
ALTER TABLE ticket_grill ADD COLUMN multiple INTEGER NOT NULL DEFAULT 0 CHECK (multiple IN (0, 1));
-- The labels the person chose are kept as a LIST (`chosen`, a JSON array of labels; NULL when none were chosen or the question is not a several-choice one): a label may itself contain `; `, so the
-- joined text is only for display and for the agent's plain pairs, never parsed back. ADD-ONLY, like the column above.
ALTER TABLE ticket_grill ADD COLUMN chosen TEXT;
