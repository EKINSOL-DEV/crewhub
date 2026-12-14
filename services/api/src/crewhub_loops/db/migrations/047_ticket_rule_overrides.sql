-- CL-115: the review and process rules a person overrode for ONE ticket (the project's own values live in `project_features`,
-- keys in `domain/rules.py`). One row per ticket, add-only: nothing on `tickets` changes. `overrides` is a JSON object
-- {rule key: value}, never empty (clearing deletes the row). Written only by a person (`domain/rules.py` re-checks that in the
-- transaction); every write has an `audit_entries` row. An archived ticket keeps its row (how it ran) but is frozen: an
-- edit is refused while the ticket or its project is archived.
CREATE TABLE ticket_rule_overrides (
    ticket_id  TEXT PRIMARY KEY REFERENCES tickets(id) ON DELETE CASCADE,
    overrides  TEXT NOT NULL CHECK (json_valid(overrides) AND json_type(overrides) = 'object' AND overrides != '{}'),
    revision   INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    set_by     TEXT NOT NULL REFERENCES principals(id),
    set_at     TEXT NOT NULL
) WITHOUT ROWID;
