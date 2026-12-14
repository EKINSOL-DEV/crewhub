-- CL-26 T44a (P2): the repos of a project, the release snapshot and the project folders.
--
-- `project_repos` replaces `projects.release_scheme` / `release_repo` (010). Those two columns stay until the
-- drop migration (T44b) and nothing reads or writes them any more. A repo is retired, never deleted; at most one
-- live repo per project is the release target. The same repo may belong to several projects.
CREATE TABLE project_repos (
    id                TEXT PRIMARY KEY,
    project_id        TEXT NOT NULL REFERENCES projects(id),
    owner             TEXT NOT NULL,
    name              TEXT NOT NULL,
    default_branch    TEXT NOT NULL DEFAULT 'main',
    release_scheme    TEXT CHECK (release_scheme IN ('date', 'semver')),
    is_release_target INTEGER NOT NULL DEFAULT 0 CHECK (is_release_target IN (0, 1)),
    retired_at        TEXT,
    position          INTEGER NOT NULL DEFAULT 1,
    revision          INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
-- Retired rows count: re-adding a retired repo is refused, the admin unretires it.
CREATE UNIQUE INDEX uq_repos_name ON project_repos(project_id, lower(owner), lower(name));
CREATE UNIQUE INDEX uq_repos_release_target ON project_repos(project_id)
    WHERE is_release_target = 1 AND retired_at IS NULL;

-- Backfill: one row per project whose legacy `release_repo` is a valid `owner/name` (the rules of the repo
-- administration: owner 1-39 of [A-Za-z0-9-] without a hyphen at either end, name 1-100 of [A-Za-z0-9._-], not
-- `.` or `..`). An invalid value is skipped, never an error: the project is named in `meta` and the API logs it
-- at its next start (`domain/repos.py`). The id is `rp_` + 12 characters like `ids.new_id` makes (hex digits are Crockford characters).
CREATE TEMP TABLE legacy_repos AS
SELECT id AS project_id,
       slug,
       release_scheme,
       substr(release_repo, 1, instr(release_repo, '/') - 1) AS owner,
       substr(release_repo, instr(release_repo, '/') + 1) AS name
FROM projects
WHERE release_repo IS NOT NULL;

CREATE TEMP TABLE valid_repos AS
SELECT * FROM legacy_repos
WHERE length(owner) BETWEEN 1 AND 39
  AND owner NOT GLOB '*[^A-Za-z0-9-]*'
  AND owner NOT GLOB '-*' AND owner NOT GLOB '*-'
  AND length(name) BETWEEN 1 AND 100
  AND name NOT GLOB '*[^A-Za-z0-9._-]*'
  AND name NOT IN ('.', '..');

INSERT INTO project_repos (id, project_id, owner, name, default_branch, release_scheme, is_release_target,
    position, revision, created_at, updated_at)
SELECT 'rp_' || upper(hex(randomblob(6))),
       v.project_id, v.owner, v.name, 'main', v.release_scheme, 1, 1, 1,
       strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
FROM valid_repos v;

INSERT INTO meta (key, value, updated_at)
SELECT 'project_repos_backfill_skipped',
       (SELECT json_group_array(slug) FROM (
            SELECT slug FROM legacy_repos
            WHERE project_id NOT IN (SELECT project_id FROM valid_repos) ORDER BY slug)),
       strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE EXISTS (SELECT 1 FROM legacy_repos WHERE project_id NOT IN (SELECT project_id FROM valid_repos));

-- The release snapshot: what a release was made against. A new draft takes it from the release target at
-- creation (`domain/releases.py`); the tag link is checked against it, so a later change of the target does not
-- move a release. A NULL scheme is a release of an unversioned project.
ALTER TABLE releases ADD COLUMN repo_owner_name TEXT;
ALTER TABLE releases ADD COLUMN repo_default_branch TEXT;
ALTER TABLE releases ADD COLUMN repo_release_scheme TEXT CHECK (repo_release_scheme IN ('date', 'semver'));
ALTER TABLE releases ADD COLUMN snapshot_backfilled INTEGER NOT NULL DEFAULT 0 CHECK (snapshot_backfilled IN (0, 1));

-- Every release that exists now is a legacy one: filled from today's target and flagged, because what the target
-- was when it was made cannot be proven.
UPDATE releases SET
    snapshot_backfilled = 1,
    repo_owner_name = (SELECT v.owner || '/' || v.name FROM valid_repos v WHERE v.project_id = releases.project_id),
    repo_default_branch = (SELECT 'main' FROM valid_repos v WHERE v.project_id = releases.project_id),
    repo_release_scheme = (SELECT v.release_scheme FROM valid_repos v WHERE v.project_id = releases.project_id);

-- A published release with a tag link names its repo itself: `https://github.com/{owner}/{name}/releases/tag/…`
-- (the link was checked against the repo when it was recorded). The scheme stays the project's.
UPDATE releases SET
    repo_owner_name = substr(github_tag_url, 20, instr(github_tag_url, '/releases/tag/') - 20),
    repo_default_branch = 'main',
    repo_release_scheme = COALESCE(repo_release_scheme,
                                   (SELECT p.release_scheme FROM projects p WHERE p.id = releases.project_id))
WHERE state = 'published'
  AND github_tag_url GLOB 'https://github.com/?*/?*/releases/tag/*'
  AND instr(github_tag_url, '/releases/tag/') > 20;

DROP TABLE valid_repos;
DROP TABLE legacy_repos;

-- CL-43: where a project's agents launch (`root_folder`), plus optional extra folders (a JSON array of paths).
-- The API checks the format only, it cannot see the host; `crewhub project show` checks them on the host.
ALTER TABLE projects ADD COLUMN root_folder TEXT;
ALTER TABLE projects ADD COLUMN extra_folders TEXT NOT NULL DEFAULT '[]';
