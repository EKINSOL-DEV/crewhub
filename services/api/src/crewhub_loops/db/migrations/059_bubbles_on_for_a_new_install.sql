-- Chat is ON in a NEW installation: without it an owner cannot ask their assistant anything. 024 seeded the flag off in every
-- database, so the registry default alone never applies. This flips ONLY the seeded row of a database that has no person yet (a
-- fresh install, whose migrations run before its first account exists); an install that already has people keeps whatever is
-- stored, on or off, and nobody's choice is touched.
UPDATE global_features SET value = 'true'
 WHERE key = 'bubbles' AND updated_by = 'system' AND NOT EXISTS (SELECT 1 FROM users);
