-- CL-524 step 2: how far a person has read a ticket's comments, per person per ticket. `read_up_to` is the rowid of the newest comment the person has seen; it only moves forward (the
-- route's UPSERT). Only a person has a row: an agent, a reader key and a viewer never write or read one. Add-only: one table and its index.
CREATE TABLE ticket_reads (
    user_id    TEXT NOT NULL REFERENCES users(principal_id) ON DELETE CASCADE,
    ticket_id  TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    read_up_to INTEGER NOT NULL,
    read_at    TEXT NOT NULL,
    PRIMARY KEY (user_id, ticket_id)
);
CREATE INDEX idx_ticket_reads_ticket ON ticket_reads(ticket_id);
