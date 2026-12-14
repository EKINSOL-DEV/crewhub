-- Browser notification preferences (CL-13): per-type switches as JSON (NULL = the defaults) and a
-- do-not-disturb deadline (NULL = off; an expired one counts as off).
ALTER TABLE users ADD COLUMN notify_prefs TEXT;
ALTER TABLE users ADD COLUMN dnd_until TEXT;
