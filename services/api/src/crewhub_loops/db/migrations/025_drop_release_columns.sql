-- CL-26 T44b (P5): the release repo and its scheme live in `project_repos` (022). Nothing reads or writes
-- `projects.release_scheme` / `projects.release_repo` any more (every reader goes through
-- `domain.projects.release_target`), and 022 took their values over, so the two columns go.
-- `app_note`, `next_release_number` and `release_seeded_at` stay on `projects`.
-- DROP COLUMN needs SQLite >= 3.35. The rows of `projects` and everything that refers to them stay as they are.
ALTER TABLE projects DROP COLUMN release_scheme;
ALTER TABLE projects DROP COLUMN release_repo;
