-- CL-102: the watchdog tells the assigned agent of a ticket that sits in Planned for 30 minutes, and the
-- coordinator after 2 hours. One row per (ticket, entry into Planned, level, recipient) it has told someone
-- about: the primary key is the dedupe, so a threshold is said once per ticket and recipient (a ticket given
-- to another lead inside Planned tells the new lead once). `since` is the ticket's `status_changed_at` at
-- the time, so a status change starts a new episode (the old rows are deleted by the next tick).
-- `notification_id` names the grouped notice the ticket rides in (no foreign key: an unsent notice that is no
-- longer true is deleted at the claim, together with its rows here, so what is still due is said again).
CREATE TABLE planned_notice (
    ticket_id       TEXT NOT NULL REFERENCES tickets(id),
    since           TEXT NOT NULL,
    level           TEXT NOT NULL CHECK (level IN ('agent', 'coordinator')),
    recipient_id    TEXT NOT NULL,
    notification_id TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    PRIMARY KEY (ticket_id, since, level, recipient_id)
);
CREATE INDEX idx_planned_notice_notification ON planned_notice(notification_id);
