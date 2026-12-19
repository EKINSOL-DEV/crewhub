-- CL-813: one round of questions can be withdrawn. The withdraw marks every question of the round that was not sent yet: `withdrawn_at` (when) and
-- `withdrawn_by` (who: the principal id of the caller, written in the same transaction as the mark). A marked question has no buttons, refuses an
-- answer and is never sent; the other rounds stay as they are. ADD-ONLY: two nullable columns, no rebuild, nothing moved or deleted: every existing
-- question stays unmarked (NULL), so nothing that exists changes meaning. No foreign key on `withdrawn_by`: an added key would renumber the table's
-- older constraints (db/migrate.py `_fk_mapping`) and change the table's key list that earlier migrations' tests pin; the reader joins it LEFT.
ALTER TABLE ticket_grill ADD COLUMN withdrawn_at TEXT;
ALTER TABLE ticket_grill ADD COLUMN withdrawn_by TEXT;
