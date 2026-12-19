-- CL-853 S2: the stored project access, per project and per revision. ADD-ONLY: two new tables with their indexes and triggers; no old table or
-- column is touched. NOTHING WRITES these tables at this slice: the installation is UNSEEDED (no revision anywhere), and the boundary and today's
-- guards alone decide. The seed (S4) writes revision 1; later slices write the other plan kinds.
--
-- APPEND-ONLY, BY THE KEYS. Both tables are WITHOUT ROWID with an explicit primary key, so no hidden rowid can be reused or aliased. Every key
-- (the primary key, and project_roles' unique live key) has its own BEFORE INSERT trigger that refuses an insert under a key that exists:
-- `INSERT OR REPLACE` would otherwise DELETE the row it collides with (without firing the delete trigger) and write the new one in its place.
-- UPDATE and DELETE are refused, except that a role row is ended once (`to_rev` set) and never revived.
--
-- Principal ids (`saved_by`, `principal_id`) are TEXT WITHOUT a foreign key to `principals`: audit rows keep a name after the principal goes,
-- and no new key points at `principals`, so the unused-agent removal and the archived-lead probe (which compare the exact set of pointing rows)
-- are unchanged. The domain checks that the principal exists at each write.

CREATE TABLE project_access_revisions (
    project_id   TEXT NOT NULL REFERENCES projects(id),
    revision     INTEGER NOT NULL CHECK (typeof(revision) = 'integer' AND revision >= 1),
    operation_id TEXT NOT NULL CHECK (length(operation_id) BETWEEN 1 AND 64 AND operation_id NOT GLOB '*[^A-Za-z0-9_-]*'),
    plan_kind    TEXT NOT NULL
                 CHECK (plan_kind IN ('seed', 'save', 'restore', 'conversion', 'marking', 'compat', 'lead_triage', 'definition')),
    saved_by     TEXT NOT NULL CHECK (length(saved_by) BETWEEN 1 AND 64),
    saved_at     TEXT NOT NULL,
    note         TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 280),
    PRIMARY KEY (project_id, revision)
) WITHOUT ROWID;
-- one operation (a seed, a conversion, a marking) spans the revisions it wrote in every project
CREATE INDEX idx_project_access_revisions_operation ON project_access_revisions (operation_id);

-- the primary key: an insert under an existing (project, revision) is refused, so a REPLACE cannot rewrite a revision
CREATE TRIGGER trg_project_access_revisions_ins BEFORE INSERT ON project_access_revisions
WHEN EXISTS (SELECT 1 FROM project_access_revisions WHERE project_id = NEW.project_id AND revision = NEW.revision)
BEGIN
    SELECT RAISE(ABORT, 'access_revision_exists');
END;
-- the next revision of the project, and only that one: 1 for the first, then max + 1
CREATE TRIGGER trg_project_access_revisions_next BEFORE INSERT ON project_access_revisions
WHEN NEW.revision IS NOT (SELECT coalesce(max(revision), 0) + 1 FROM project_access_revisions WHERE project_id = NEW.project_id)
BEGIN
    SELECT RAISE(ABORT, 'access_revision_not_next');
END;
CREATE TRIGGER trg_project_access_revisions_upd BEFORE UPDATE ON project_access_revisions
BEGIN
    SELECT RAISE(ABORT, 'access_revision_fixed');
END;
CREATE TRIGGER trg_project_access_revisions_del BEFORE DELETE ON project_access_revisions
BEGIN
    SELECT RAISE(ABORT, 'access_revision_fixed');
END;

-- A role a principal holds in a project, from revision `from_rev` until `to_rev` (NULL: live). The effective set is the union of the live rows
-- over all sources, so overlapping grants coexist and each ends with its own source. A row is born live in the project's NEWEST revision and is
-- ended in a later one; an ended row never revives (a new grant is a new row).
CREATE TABLE project_roles (
    project_id   TEXT NOT NULL,
    principal_id TEXT NOT NULL CHECK (length(principal_id) BETWEEN 1 AND 64),
    role         TEXT NOT NULL CHECK (length(role) BETWEEN 1 AND 40 AND role NOT GLOB '*[^a-z_]*'),
    source       TEXT NOT NULL CHECK (source IN ('standard', 'admin', 'legacy', 'conversion', 'auto')),
    from_rev     INTEGER NOT NULL CHECK (typeof(from_rev) = 'integer' AND from_rev >= 1),
    to_rev       INTEGER CHECK (to_rev IS NULL OR (typeof(to_rev) = 'integer' AND to_rev > from_rev)),
    PRIMARY KEY (project_id, principal_id, role, source, from_rev),
    FOREIGN KEY (project_id, from_rev) REFERENCES project_access_revisions (project_id, revision),
    FOREIGN KEY (project_id, to_rev) REFERENCES project_access_revisions (project_id, revision)
) WITHOUT ROWID;
-- the unique LIVE key: one live row per (project, principal, role, source)
CREATE UNIQUE INDEX uq_project_roles_live ON project_roles (project_id, principal_id, role, source) WHERE to_rev IS NULL;
-- a principal's live roles across projects (the marking ends them all)
CREATE INDEX idx_project_roles_principal ON project_roles (principal_id) WHERE to_rev IS NULL;

-- the primary key: an insert under an existing key is refused
CREATE TRIGGER trg_project_roles_ins BEFORE INSERT ON project_roles
WHEN EXISTS (SELECT 1 FROM project_roles
              WHERE project_id = NEW.project_id AND principal_id = NEW.principal_id AND role = NEW.role
                AND source = NEW.source AND from_rev = NEW.from_rev)
BEGIN
    SELECT RAISE(ABORT, 'access_role_exists');
END;
-- the live key: a second live row under the same (project, principal, role, source) is refused, so a REPLACE cannot end the live one by deleting it
CREATE TRIGGER trg_project_roles_ins_live BEFORE INSERT ON project_roles
WHEN EXISTS (SELECT 1 FROM project_roles
              WHERE project_id = NEW.project_id AND principal_id = NEW.principal_id AND role = NEW.role
                AND source = NEW.source AND to_rev IS NULL)
BEGIN
    SELECT RAISE(ABORT, 'access_role_live');
END;
-- born live, in the project's newest revision
CREATE TRIGGER trg_project_roles_ins_born BEFORE INSERT ON project_roles
WHEN NEW.to_rev IS NOT NULL
  OR NEW.from_rev IS NOT (SELECT max(revision) FROM project_access_revisions WHERE project_id = NEW.project_id)
BEGIN
    SELECT RAISE(ABORT, 'access_role_not_newest');
END;
-- the only change: a live row is ended once, in the project's newest revision; every other column stays
CREATE TRIGGER trg_project_roles_upd BEFORE UPDATE ON project_roles
WHEN OLD.to_rev IS NOT NULL OR NEW.to_rev IS NULL
  OR NEW.to_rev IS NOT (SELECT max(revision) FROM project_access_revisions WHERE project_id = OLD.project_id)
  OR NEW.project_id IS NOT OLD.project_id OR NEW.principal_id IS NOT OLD.principal_id OR NEW.role IS NOT OLD.role
  OR NEW.source IS NOT OLD.source OR NEW.from_rev IS NOT OLD.from_rev
BEGIN
    SELECT RAISE(ABORT, 'access_role_fixed');
END;
CREATE TRIGGER trg_project_roles_del BEFORE DELETE ON project_roles
BEGIN
    SELECT RAISE(ABORT, 'access_role_fixed');
END;
