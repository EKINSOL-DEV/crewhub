-- CL-853: what a role contains in ONE project, and which action a status change needs there. ADD-ONLY: three new tables with their indexes and
-- triggers; no old table or column is touched, and no row is written. Without rows every project has the standard of the code.
--
-- Every row belongs to a revision of the project (`project_access_revisions`, whose `plan_kind` already knows `definition`), so nothing can be
-- stored in a project without a first version of its roles.
--
-- project_own_roles         a LIVE row: this role has contents of its own here. No live row: the standard of the code.
-- project_own_role_actions  the actions of those contents, read only while the role has its live row above. No action row then means EMPTY, on
--                           purpose; it never means the standard. What the code locks is never stored here. An action that began before the
--                           live row above is left over from earlier contents, and the reader does not count it.
-- project_status_rules      a LIVE row: this status change needs this action here, on top of the ceiling of its standard action, or `none`:
--                           nobody makes it. No live row: the standard.
--
-- APPEND-ONLY, as `project_roles` (migration 115): WITHOUT ROWID, a BEFORE INSERT trigger per key (so `INSERT OR REPLACE` cannot delete the row it
-- meets), a row is born live in the newest revision, is ended once in a later one, and never revives.
--
-- NO CLOSED LIST IN A CHECK: a list that grows would need a rebuild of the table. The CHECKs only bound the form of a name. The domain
-- (`domain/role_contents.py`) holds the lists of roles, actions and status changes, at every save and again at every read, where a name it does
-- not know never gives anybody more.

CREATE TABLE project_own_roles (
    project_id TEXT NOT NULL,
    role       TEXT NOT NULL CHECK (length(role) BETWEEN 1 AND 40 AND role NOT GLOB '*[^a-z_]*'),
    from_rev   INTEGER NOT NULL CHECK (typeof(from_rev) = 'integer' AND from_rev >= 1),
    to_rev     INTEGER CHECK (to_rev IS NULL OR (typeof(to_rev) = 'integer' AND to_rev > from_rev)),
    PRIMARY KEY (project_id, role, from_rev),
    FOREIGN KEY (project_id, from_rev) REFERENCES project_access_revisions (project_id, revision),
    FOREIGN KEY (project_id, to_rev) REFERENCES project_access_revisions (project_id, revision)
) WITHOUT ROWID;
CREATE UNIQUE INDEX uq_project_own_roles_live ON project_own_roles (project_id, role) WHERE to_rev IS NULL;
CREATE TRIGGER trg_project_own_roles_ins BEFORE INSERT ON project_own_roles
WHEN EXISTS (SELECT 1 FROM project_own_roles WHERE project_id = NEW.project_id AND role = NEW.role AND from_rev = NEW.from_rev)
BEGIN
    SELECT RAISE(ABORT, 'own_role_exists');
END;
CREATE TRIGGER trg_project_own_roles_ins_live BEFORE INSERT ON project_own_roles
WHEN EXISTS (SELECT 1 FROM project_own_roles WHERE project_id = NEW.project_id AND role = NEW.role AND to_rev IS NULL)
BEGIN
    SELECT RAISE(ABORT, 'own_role_live');
END;
CREATE TRIGGER trg_project_own_roles_ins_born BEFORE INSERT ON project_own_roles
WHEN NEW.to_rev IS NOT NULL
  OR NEW.from_rev IS NOT (SELECT max(revision) FROM project_access_revisions WHERE project_id = NEW.project_id)
BEGIN
    SELECT RAISE(ABORT, 'own_role_not_newest');
END;
CREATE TRIGGER trg_project_own_roles_upd BEFORE UPDATE ON project_own_roles
WHEN OLD.to_rev IS NOT NULL OR NEW.to_rev IS NULL
  OR NEW.to_rev IS NOT (SELECT max(revision) FROM project_access_revisions WHERE project_id = OLD.project_id)
  OR NEW.project_id IS NOT OLD.project_id OR NEW.role IS NOT OLD.role OR NEW.from_rev IS NOT OLD.from_rev
BEGIN
    SELECT RAISE(ABORT, 'own_role_fixed');
END;
CREATE TRIGGER trg_project_own_roles_del BEFORE DELETE ON project_own_roles
BEGIN
    SELECT RAISE(ABORT, 'own_role_fixed');
END;

CREATE TABLE project_own_role_actions (
    project_id TEXT NOT NULL,
    role       TEXT NOT NULL CHECK (length(role) BETWEEN 1 AND 40 AND role NOT GLOB '*[^a-z_]*'),
    action     TEXT NOT NULL CHECK (length(action) BETWEEN 1 AND 64 AND action NOT GLOB '*[^a-z_.]*'),
    from_rev   INTEGER NOT NULL CHECK (typeof(from_rev) = 'integer' AND from_rev >= 1),
    to_rev     INTEGER CHECK (to_rev IS NULL OR (typeof(to_rev) = 'integer' AND to_rev > from_rev)),
    PRIMARY KEY (project_id, role, action, from_rev),
    FOREIGN KEY (project_id, from_rev) REFERENCES project_access_revisions (project_id, revision),
    FOREIGN KEY (project_id, to_rev) REFERENCES project_access_revisions (project_id, revision)
) WITHOUT ROWID;
CREATE UNIQUE INDEX uq_project_own_role_actions_live ON project_own_role_actions (project_id, role, action) WHERE to_rev IS NULL;
CREATE TRIGGER trg_project_own_role_actions_ins BEFORE INSERT ON project_own_role_actions
WHEN EXISTS (SELECT 1 FROM project_own_role_actions WHERE project_id = NEW.project_id AND role = NEW.role AND action = NEW.action AND from_rev = NEW.from_rev)
BEGIN
    SELECT RAISE(ABORT, 'own_role_action_exists');
END;
CREATE TRIGGER trg_project_own_role_actions_ins_live BEFORE INSERT ON project_own_role_actions
WHEN EXISTS (SELECT 1 FROM project_own_role_actions WHERE project_id = NEW.project_id AND role = NEW.role AND action = NEW.action AND to_rev IS NULL)
BEGIN
    SELECT RAISE(ABORT, 'own_role_action_live');
END;
CREATE TRIGGER trg_project_own_role_actions_ins_born BEFORE INSERT ON project_own_role_actions
WHEN NEW.to_rev IS NOT NULL
  OR NEW.from_rev IS NOT (SELECT max(revision) FROM project_access_revisions WHERE project_id = NEW.project_id)
BEGIN
    SELECT RAISE(ABORT, 'own_role_action_not_newest');
END;
-- an action belongs to contents that count now: not without a live row of the role
CREATE TRIGGER trg_project_own_role_actions_ins_own BEFORE INSERT ON project_own_role_actions
WHEN NOT EXISTS (SELECT 1 FROM project_own_roles WHERE project_id = NEW.project_id AND role = NEW.role AND to_rev IS NULL)
BEGIN
    SELECT RAISE(ABORT, 'own_role_not_own');
END;
CREATE TRIGGER trg_project_own_role_actions_upd BEFORE UPDATE ON project_own_role_actions
WHEN OLD.to_rev IS NOT NULL OR NEW.to_rev IS NULL
  OR NEW.to_rev IS NOT (SELECT max(revision) FROM project_access_revisions WHERE project_id = OLD.project_id)
  OR NEW.project_id IS NOT OLD.project_id OR NEW.role IS NOT OLD.role OR NEW.action IS NOT OLD.action OR NEW.from_rev IS NOT OLD.from_rev
BEGIN
    SELECT RAISE(ABORT, 'own_role_action_fixed');
END;
CREATE TRIGGER trg_project_own_role_actions_del BEFORE DELETE ON project_own_role_actions
BEGIN
    SELECT RAISE(ABORT, 'own_role_action_fixed');
END;

CREATE TABLE project_status_rules (
    project_id TEXT NOT NULL,
    change     TEXT NOT NULL CHECK (length(change) BETWEEN 1 AND 64 AND change NOT GLOB '*[^a-z_:>]*'),
    action     TEXT NOT NULL CHECK (length(action) BETWEEN 1 AND 64 AND action NOT GLOB '*[^a-z_.]*'),
    from_rev   INTEGER NOT NULL CHECK (typeof(from_rev) = 'integer' AND from_rev >= 1),
    to_rev     INTEGER CHECK (to_rev IS NULL OR (typeof(to_rev) = 'integer' AND to_rev > from_rev)),
    PRIMARY KEY (project_id, change, from_rev),
    FOREIGN KEY (project_id, from_rev) REFERENCES project_access_revisions (project_id, revision),
    FOREIGN KEY (project_id, to_rev) REFERENCES project_access_revisions (project_id, revision)
) WITHOUT ROWID;
CREATE UNIQUE INDEX uq_project_status_rules_live ON project_status_rules (project_id, change) WHERE to_rev IS NULL;
CREATE TRIGGER trg_project_status_rules_ins BEFORE INSERT ON project_status_rules
WHEN EXISTS (SELECT 1 FROM project_status_rules WHERE project_id = NEW.project_id AND change = NEW.change AND from_rev = NEW.from_rev)
BEGIN
    SELECT RAISE(ABORT, 'status_rule_exists');
END;
CREATE TRIGGER trg_project_status_rules_ins_live BEFORE INSERT ON project_status_rules
WHEN EXISTS (SELECT 1 FROM project_status_rules WHERE project_id = NEW.project_id AND change = NEW.change AND to_rev IS NULL)
BEGIN
    SELECT RAISE(ABORT, 'status_rule_live');
END;
CREATE TRIGGER trg_project_status_rules_ins_born BEFORE INSERT ON project_status_rules
WHEN NEW.to_rev IS NOT NULL
  OR NEW.from_rev IS NOT (SELECT max(revision) FROM project_access_revisions WHERE project_id = NEW.project_id)
BEGIN
    SELECT RAISE(ABORT, 'status_rule_not_newest');
END;
CREATE TRIGGER trg_project_status_rules_upd BEFORE UPDATE ON project_status_rules
WHEN OLD.to_rev IS NOT NULL OR NEW.to_rev IS NULL
  OR NEW.to_rev IS NOT (SELECT max(revision) FROM project_access_revisions WHERE project_id = OLD.project_id)
  OR NEW.project_id IS NOT OLD.project_id OR NEW.change IS NOT OLD.change OR NEW.action IS NOT OLD.action OR NEW.from_rev IS NOT OLD.from_rev
BEGIN
    SELECT RAISE(ABORT, 'status_rule_fixed');
END;
CREATE TRIGGER trg_project_status_rules_del BEFORE DELETE ON project_status_rules
BEGIN
    SELECT RAISE(ABORT, 'status_rule_fixed');
END;
