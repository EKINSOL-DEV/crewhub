-- CL-429: the quiet trigger (CL-312 7a) reads the LAST activity time of a ticket per source and never the whole history. Each of those reads is
-- a MAX or a "newest row" on one of the partial indexes below, so its cost does not grow with the age of the ticket. Create-only: indexes, no
-- row of any table is touched. (The first index serves the people's history rows: the fields that count as activity, not written by `system`.)
CREATE INDEX idx_history_quiet ON ticket_history(ticket_id, id)
    WHERE field IN ('status', 'assignee', 'waiting_on', 'body', 'title') AND actor_id <> 'system';
CREATE INDEX idx_history_link_added ON ticket_history(ticket_id, id) WHERE field = 'link.added';
CREATE INDEX idx_comments_quiet_created ON comments(ticket_id, created_at) WHERE kind = 'normal' AND author_id <> 'system';
CREATE INDEX idx_comments_quiet_edited ON comments(ticket_id, edited_at)
    WHERE kind = 'normal' AND author_id <> 'system' AND edited_at IS NOT NULL;
CREATE INDEX idx_comments_quiet_deleted ON comments(ticket_id, deleted_at)
    WHERE kind = 'normal' AND author_id <> 'system' AND deleted_at IS NOT NULL;
CREATE INDEX idx_progress_quiet ON ticket_progress(ticket_id, id) WHERE agent_id <> 'system';
CREATE INDEX idx_attachments_bound ON attachments(ticket_id, bound_at) WHERE bound_at IS NOT NULL;
-- the live links of a ticket in the order of their creation (the link clock reads them with a LIMIT, no sort): UNIQUE (ticket_id, type, ref)
-- cannot serve an ORDER BY created_at
CREATE INDEX idx_links_ticket_created ON links(ticket_id, created_at);
