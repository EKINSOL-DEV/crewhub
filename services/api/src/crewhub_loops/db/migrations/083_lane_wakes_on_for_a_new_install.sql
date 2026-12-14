-- CL-455: "Keep your leads going" (lane wakes, mode nudge) is ON in a NEW installation. The registry default stays `off`, so a database
-- that stores nothing for `lane_wakes` reads `off`; this INSERTS a `nudge` row, and ONLY for a database that has no person yet (a fresh
-- install, whose migrations run before its first account exists) and has no row for it. An install that already has people keeps
-- whatever it has (prod stores nudge since 1/10): nobody's choice is touched and nothing is switched silently.
INSERT INTO global_features (key, value, revision, updated_at, updated_by)
SELECT 'lane_wakes', '"nudge"', 1, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'system'
 WHERE NOT EXISTS (SELECT 1 FROM users)
   AND NOT EXISTS (SELECT 1 FROM global_features WHERE key = 'lane_wakes');
