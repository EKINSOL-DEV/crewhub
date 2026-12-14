-- CL-649 step A: ADD-ONLY. Two small tables of names, the shape of 075 (automation_when_types) and 098 (owner_request_operations): one
-- column, the name, as the primary key, with a CHECK on its spelling. Nothing that exists is touched: no table, column, index or trigger
-- changes, and nothing reads or writes these tables yet. They are the parents of the foreign keys the two last rebuilds will make:
--   * 107 rebuilds ticket_history: `field` becomes REFERENCES ticket_history_fields(id) instead of its CHECK list (050);
--   * 108 rebuilds deliveries: `reason` becomes REFERENCES delivery_reasons(id) instead of its CHECK list (087).
-- After those, a new history field or delivery reason is ONE add-only INSERT here, never a rebuild.
-- The rows are EXACTLY the words of the two CHECK lists of today (050: 23 history fields; 087: 13 delivery reasons). The code's lists
-- (contracts/common.py HistoryField, DeliveryReason) are held equal to these rows and to the CHECK words by tests/test_migration_106.py.
CREATE TABLE ticket_history_fields (
    id TEXT PRIMARY KEY CHECK (length(id) BETWEEN 1 AND 32 AND id NOT GLOB '*[^a-z._]*')
);
INSERT INTO ticket_history_fields (id) VALUES
    ('status'), ('assignee'), ('waiting_on'), ('title'), ('priority'), ('kind'), ('labels'),
    ('body'), ('project'), ('comment.edited'), ('comment.deleted'), ('link.added'),
    ('link.removed'), ('attachment.added'), ('archived'), ('release'), ('milestone'), ('held'), ('relation'),
    ('resolution'), ('subtask'), ('parked'), ('park_kept');

CREATE TABLE delivery_reasons (
    id TEXT PRIMARY KEY CHECK (length(id) BETWEEN 1 AND 32 AND id NOT GLOB '*[^a-z._]*')
);
INSERT INTO delivery_reasons (id) VALUES
    ('new_ticket'), ('assigned'), ('comment'), ('mention'), ('quick_ask'), ('planned'),
    ('release'), ('stalled'), ('unblocked'), ('dm'), ('lane'), ('report_comment'), ('scheduled');
