-- CL-411: the reader's filter asks `grill_summaries` and nothing else (no scan of the history or of the comments per request). Since 074 the table is kept
-- by the triggers at the end of this file, on every comment insert and text update; this lists what 074 had not yet seen: a comment, written after 074 and before that
-- maintenance, whose text starts like the one that carries a person's answers (or did once: any edit or delete in the history). Create-only: the same
-- statement as 074's backfill, `INSERT OR IGNORE` into the table; no existing row is touched.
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

-- THE DATABASE keeps the table, so that NO writer can miss it (Sol r1 on #778: scripts/import-inbox.py inserts a comment's text without any
-- Python helper). A comment whose text starts with one of the two summary headings, when it is INSERTED or when its text is UPDATED to one, is listed in
-- `grill_summaries` by these triggers: the importer, the API, and any writer to come. The headings are the ones above and in `comments.ANSWERS_SUMMARY_PREFIXES`
-- (the SQL literals are the source of the table; a test reads this file and holds the Python tuple to the same two strings, and `grill._send`'s titles to them).
-- An edit that moves a comment AWAY from a heading keeps its row (the table is a lasting identity: nothing deletes from it).
CREATE TRIGGER trg_comments_summary_ins AFTER INSERT ON comments
WHEN substr(NEW.body_text, 1, 21) = 'Answers to the grill:' OR substr(NEW.body_text, 1, 25) = 'Answers to the questions:'
BEGIN
    INSERT OR IGNORE INTO grill_summaries (comment_id, ticket_id) VALUES (NEW.id, NEW.ticket_id);
END;
CREATE TRIGGER trg_comments_summary_upd AFTER UPDATE OF body_text ON comments
WHEN substr(NEW.body_text, 1, 21) = 'Answers to the grill:' OR substr(NEW.body_text, 1, 25) = 'Answers to the questions:'
   OR substr(OLD.body_text, 1, 21) = 'Answers to the grill:' OR substr(OLD.body_text, 1, 25) = 'Answers to the questions:'
BEGIN
    INSERT OR IGNORE INTO grill_summaries (comment_id, ticket_id) VALUES (NEW.id, NEW.ticket_id);
END;
