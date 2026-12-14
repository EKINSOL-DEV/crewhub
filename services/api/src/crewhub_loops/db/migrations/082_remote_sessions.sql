-- CL-459 step 1 (add-only): a REMOTE WORK SESSION binds one herdr session NAME to one SSH Host alias of a machine's own ssh configuration.
--   session   the herdr session name every lane, delivery and Team group already uses (lowercase, as the lane rule has it)
--   host_id   the machine whose ssh configuration holds the alias (the machine runs herdr --remote; the API never runs ssh)
--   alias     a Host line of that configuration: letters, digits, . _ - and a letter or digit first (never an option, never user@host, never host:port)
--   label     what the owner calls it ("Windows PC")
--   state     adding (the machine's one check was asked), ok (it answered), failed (it did not: `problem` says why)
--   problem   one fixed word; no output of any command is stored
-- No host name, address, port, user, key path or ssh option is stored anywhere: only the alias.
CREATE TABLE remote_sessions (
    session     TEXT PRIMARY KEY
                CHECK (length(session) BETWEEN 1 AND 32 AND session NOT GLOB '*[^a-z0-9_-]*' AND session GLOB '[a-z]*'),
    host_id     TEXT NOT NULL REFERENCES hosts(id),
    alias       TEXT NOT NULL
                CHECK (length(alias) BETWEEN 1 AND 64 AND alias NOT GLOB '*[^A-Za-z0-9._-]*' AND alias NOT GLOB '[^A-Za-z0-9]*'),
    label       TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 60),
    state       TEXT NOT NULL CHECK (state IN ('adding', 'ok', 'failed')),
    problem     TEXT CHECK (problem IS NULL OR problem IN
                    ('unknown_alias', 'alias_refused', 'not_reachable', 'no_herdr', 'timeout', 'failed', 'expired')),
    task_id     TEXT,
    added_by    TEXT NOT NULL REFERENCES principals(id),
    added_at    TEXT NOT NULL,
    verified_at TEXT,
    UNIQUE (host_id, alias),
    CHECK ((state = 'failed') = (problem IS NOT NULL)),
    CHECK ((state = 'ok') = (verified_at IS NOT NULL))
);

-- The machine's report gains one fact: `sshAliases`, the Host lines of its ssh configuration (names only; wildcards and patterns excluded by the machine and refused here).
-- NULL = the report did not say (an older doctor).
ALTER TABLE host_reports ADD COLUMN ssh_aliases TEXT
    CHECK (ssh_aliases IS NULL OR (json_valid(ssh_aliases) AND json_type(ssh_aliases) = 'array' AND length(ssh_aliases) <= 6144));
