-- CL-373 part (a): a ticket remembers the template it was made from. Written once, at creation, when the request names a live
-- template; a ticket made without one has no row. Nothing reads it yet but the ticket's detail (`template: {name, version}`): the
-- automations' "made from template X" filter (CL-312) will. The version is the template's version AT THAT MOMENT (its later
-- edits do not move it). Create-only: one new table, no row of any other table touched.
CREATE TABLE ticket_template_use (
    ticket_id        TEXT PRIMARY KEY REFERENCES tickets(id),
    template_name    TEXT NOT NULL REFERENCES ticket_templates(name),
    template_version INTEGER NOT NULL CHECK (template_version >= 1),
    made_by          TEXT NOT NULL REFERENCES principals(id),
    made_at          TEXT NOT NULL
);
CREATE INDEX idx_ticket_template_use_template ON ticket_template_use(template_name);
