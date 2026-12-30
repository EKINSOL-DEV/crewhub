-- CL-966: ADD-ONLY, one row. The history of a ticket gets a line when a file is removed. `ticket_history.field` is a foreign key to these names
-- (106, 107), so a new name is one INSERT. No table, column, index or trigger changes, and no line of history is written here.
INSERT INTO ticket_history_fields (id) VALUES ('attachment.removed');
