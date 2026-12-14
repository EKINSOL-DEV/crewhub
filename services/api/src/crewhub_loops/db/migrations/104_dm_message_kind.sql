-- CL-532 slice G. Add-only: ONE ADD COLUMN. The kind of a chat message: NULL = an ordinary message; `terminal_wait` = an agent says it waits on something only its terminal can answer (the server's own fixed sentence, no link and no free field).
ALTER TABLE dm_messages ADD COLUMN kind TEXT CHECK (kind IS NULL OR kind IN ('terminal_wait'));
