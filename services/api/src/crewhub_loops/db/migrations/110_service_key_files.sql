-- CL-762 (second half): the record of the files the running service made itself in its key folder (XC/secrets): the machine's host key, `host.id`,
-- the agents' keys and the lead's two keys (`service_provision.tick`). One row per file NAME (a bare name, never a path), with the sha256 of the exact
-- bytes the service wrote, taken from what it wrote (`service_keys._install`, `write_private`); a file made again replaces its row. The install's
-- inventory cannot hold them (the client writes it before the service runs), so `crewhub service uninstall --purge-data` reads THIS table, read-only,
-- and removes a file only when it is still exactly the recorded one AND the row's `install_id` is this install's own (the manifest's): a row of a
-- database restored from another install names that install, so its keys are never removed here. A key a person made is never in it.
-- Add-only: a new table, nothing else changes.
CREATE TABLE service_key_files (
    file_name TEXT PRIMARY KEY CHECK (length(file_name) BETWEEN 1 AND 80 AND instr(file_name, '/') = 0 AND file_name NOT IN ('.', '..')),
    sha256    TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
    install_id TEXT NOT NULL CHECK (length(install_id) BETWEEN 1 AND 64),
    made_at   TEXT NOT NULL
);
