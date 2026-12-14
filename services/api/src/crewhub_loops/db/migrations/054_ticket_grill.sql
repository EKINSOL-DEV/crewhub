-- CL-245 Grill: a ticket type whose agent puts a SET of questions to a person, answered one by one.
-- `tickets.kind` keeps its CHECK ('question' for a grill); the added column says it is a grill and the
-- API shows kind 'grill' (domain/ticket_kind.py): no edit of the tickets table's schema text.
ALTER TABLE tickets ADD COLUMN grill INTEGER NOT NULL DEFAULT 0 CHECK (grill IN (0, 1));

-- One row per question. The question and the answer are ordinary comments (a reply for the answer):
-- this table only says which comments they are, in which order, and whether the answers were sent.
CREATE TABLE ticket_grill (
    question_comment_id TEXT PRIMARY KEY REFERENCES comments(id),
    ticket_id           TEXT NOT NULL REFERENCES tickets(id),
    asker_id            TEXT NOT NULL REFERENCES principals(id),
    question            TEXT NOT NULL,
    position            INTEGER NOT NULL CHECK (position >= 1),
    answer_comment_id   TEXT REFERENCES comments(id),
    answered_at         TEXT,
    sent_at             TEXT,
    UNIQUE (ticket_id, position)
);
CREATE INDEX idx_ticket_grill_ticket ON ticket_grill(ticket_id, position);
