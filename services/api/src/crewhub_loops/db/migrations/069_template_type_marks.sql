-- CL-374: "no assignment rows" could not tell a project type that was never seeded from one a person CLEARED on purpose, so
-- 'Add starter templates' put a cleared type's defaults back. A row here says: a person set this type's template assignments (a PUT, an
-- empty one included). 'Add starter templates' never touches a marked type; an unmarked type with no rows still gets the file's.
-- Create-only: one new table, no row of any other table touched. Types already cleared before this migration cannot be told
-- apart: they get no mark, so 'starters' behaves for them as it did.
CREATE TABLE ticket_template_type_marks (
    project_type TEXT PRIMARY KEY CHECK (length(project_type) BETWEEN 1 AND 32),
    set_by       TEXT NOT NULL REFERENCES principals(id),
    set_at       TEXT NOT NULL
);
