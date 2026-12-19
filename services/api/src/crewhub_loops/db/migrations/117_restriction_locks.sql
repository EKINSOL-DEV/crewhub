-- CL-853 S3: the database's own lock on restricted people (the third, after the request boundary and the domain's checks). ADD-ONLY: three
-- triggers; no table, column or index is touched.
--
-- A person is restricted when the newest `restriction_events` row of their id is `set` (migration 116). While restricted:
--   * only a MEMBER person is marked: an agent, an admin (the owner is an admin) or an unknown id is refused at the `set` itself;
--   * `users.role` cannot become `admin`: the promotion refuses with "convert first" (conversion is the only way out);
--   * no project role but `intake` is given (§2.4): an ordinary role, Triager or Sensitive reviewer is refused.

CREATE TRIGGER trg_restriction_events_member BEFORE INSERT ON restriction_events
WHEN NEW.event = 'set'
 AND NOT EXISTS (SELECT 1 FROM users WHERE principal_id = NEW.principal_id AND role = 'member')
BEGIN
    SELECT RAISE(ABORT, 'restriction_not_a_member');
END;

CREATE TRIGGER trg_users_restricted_promotion BEFORE UPDATE OF role ON users
WHEN NEW.role = 'admin' AND OLD.role IS NOT 'admin'
 AND (SELECT event FROM restriction_events WHERE principal_id = OLD.principal_id ORDER BY seq DESC LIMIT 1) IS 'set'
BEGIN
    SELECT RAISE(ABORT, 'convert_first');
END;

CREATE TRIGGER trg_project_roles_restricted BEFORE INSERT ON project_roles
WHEN NEW.role IS NOT 'intake'
 AND (SELECT event FROM restriction_events WHERE principal_id = NEW.principal_id ORDER BY seq DESC LIMIT 1) IS 'set'
BEGIN
    SELECT RAISE(ABORT, 'restricted_intake_only');
END;
