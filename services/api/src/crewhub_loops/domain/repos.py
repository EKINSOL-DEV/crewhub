"""Project repos (CL-26 T44a): the rows of `project_repos`, their rules and the one writer.

A project has any number of GitHub repos; at most one live repo is its **release target** (the repo
the lead tags in, with the scheme that says how it is versioned). crewhub never calls GitHub: the
URL is derived from owner and name, never accepted, and a branch is never probed.

The rows come from the migration's backfill, from the seed (`seed/config_loader.py`) and from the
repo administration (`domain/repo_admin.py`, T44b: add, edit, retire, the choice of the target).
"""

import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from typing import Protocol

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import Reader
from crewhub_loops.ids import PREFIXES, new_id

log = logging.getLogger(__name__)

OWNER_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", re.ASCII)
NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}", re.ASCII)
BRANCH_MAX = 100
DEFAULT_BRANCH = "main"
SCHEMES = ("date", "semver")
BACKFILL_SKIPPED_KEY = "project_repos_backfill_skipped"
_BRANCH_FORBIDDEN = frozenset(" ~^:?*[\\")


class Writer(Protocol):
    """A `Tx` or a bare `sqlite3.Connection` inside a write (the seed writes on the connection)."""

    def execute(self, sql: str, params: tuple[object, ...] = ..., /) -> sqlite3.Cursor: ...


@dataclass(frozen=True)
class Repo:
    id: str
    project_id: str
    owner: str
    name: str
    default_branch: str
    release_scheme: str | None  # None = not versioned
    is_release_target: bool
    retired_at: str | None
    position: int
    revision: int

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def url(self) -> str:
        return f"https://github.com/{self.owner}/{self.name}"

    @property
    def versioned(self) -> bool:
        return self.release_scheme is not None


def repo_of(row: sqlite3.Row) -> Repo:
    return Repo(
        id=str(row["id"]),
        project_id=str(row["project_id"]),
        owner=str(row["owner"]),
        name=str(row["name"]),
        default_branch=str(row["default_branch"]),
        release_scheme=row["release_scheme"],
        is_release_target=bool(row["is_release_target"]),
        retired_at=row["retired_at"],
        position=int(row["position"]),
        revision=int(row["revision"]),
    )


# -- rules ---------------------------------------------------------------------------------------


def _invalid(field: str, message: str) -> ApiError:
    return ApiError("validation_error", message, {"field": field})


def validate_owner(owner: str) -> str:
    if not OWNER_RE.fullmatch(owner):
        raise _invalid("owner", "Invalid repo owner")
    return owner


def validate_name(name: str) -> str:
    if not NAME_RE.fullmatch(name) or name in (".", ".."):
        raise _invalid("name", "Invalid repo name")
    return name


def split_full_name(full_name: str) -> tuple[str, str]:
    """`owner/name` into its two validated parts; exactly one slash."""
    owner, slash, name = full_name.partition("/")
    if not slash:
        raise _invalid("repo", "A repo is written as owner/name")
    return validate_owner(owner), validate_name(name)


def branch_ok(branch: str) -> bool:
    """The rules of `git check-ref-format --branch`, checked here (no shell, no git): 1-100
    characters; no leading `.` or `-`; no trailing `.`, `/` or `.lock`; no `..`, `//` or `@{`; no
    control character, space or any of `~^:?*[\\`; no component starting with `.` or ending in
    `.lock`; not `@` alone."""
    if not 1 <= len(branch) <= BRANCH_MAX or branch == "@":
        return False
    if branch[0] in ".-" or branch[-1] in "./" or branch.endswith(".lock"):
        return False
    if ".." in branch or "//" in branch or "@{" in branch:
        return False
    if any(ord(c) < 32 or ord(c) == 127 or c in _BRANCH_FORBIDDEN for c in branch):
        return False
    return not any(
        part == "" or part.startswith(".") or part.endswith(".lock") for part in branch.split("/")
    )


def validate_branch(branch: str) -> str:
    if not branch_ok(branch):
        raise _invalid("defaultBranch", "Invalid branch name")
    return branch


def validate_scheme(scheme: str | None) -> str | None:
    if scheme is not None and scheme not in SCHEMES:
        raise _invalid("releaseScheme", "Invalid release scheme")
    return scheme


# -- reads ---------------------------------------------------------------------------------------


def list_repos(reader: Reader, project_id: str, *, include_retired: bool = False) -> list[Repo]:
    where = "" if include_retired else " AND retired_at IS NULL"
    rows = reader.query(
        f"SELECT * FROM project_repos WHERE project_id = ?{where} ORDER BY position, id",  # noqa: S608
        (project_id,),
    )
    return [repo_of(r) for r in rows]


def release_target_of(reader: Reader, project_id: str) -> Repo | None:
    """The live repo marked as the project's release target, if it has one."""
    row = reader.query_one(
        "SELECT * FROM project_repos WHERE project_id = ? AND is_release_target = 1"
        " AND retired_at IS NULL",
        (project_id,),
    )
    return None if row is None else repo_of(row)


def release_targets(reader: Reader) -> dict[str, Repo]:
    """Every project's release target, by project id (one query for a list of projects)."""
    rows = reader.query(
        "SELECT * FROM project_repos WHERE is_release_target = 1 AND retired_at IS NULL"
    )
    return {str(r["project_id"]): repo_of(r) for r in rows}


def repo_counts(reader: Reader) -> dict[str, int]:
    """Live repos per project id; a project without repos is absent."""
    rows = reader.query(
        "SELECT project_id, count(*) AS n FROM project_repos WHERE retired_at IS NULL"
        " GROUP BY project_id"
    )
    return {str(r["project_id"]): int(r["n"]) for r in rows}


# -- the writer ------------------------------------------------------------------------------------


def insert_repo(
    writer: Writer,
    project_id: str,
    *,
    owner: str,
    name: str,
    now: str,
    default_branch: str = DEFAULT_BRANCH,
    release_scheme: str | None = None,
    is_release_target: bool = False,
) -> str:
    """Insert a repo at the end of the project's list and return its id. Inside the caller's write
    transaction. 409 `exists {repoId}` when the project already has this repo (any case, a retired
    one included), 409 `conflict` when it would be a second release target."""
    validate_owner(owner)
    validate_name(name)
    validate_branch(default_branch)
    validate_scheme(release_scheme)
    found = writer.execute(
        "SELECT id FROM project_repos WHERE project_id = ? AND lower(owner) = lower(?)"
        " AND lower(name) = lower(?)",
        (project_id, owner, name),
    ).fetchone()
    if found is not None:
        raise ApiError("exists", "The project already has this repo", {"repoId": found["id"]})
    if is_release_target:
        target = writer.execute(
            "SELECT id FROM project_repos WHERE project_id = ? AND is_release_target = 1"
            " AND retired_at IS NULL",
            (project_id,),
        ).fetchone()
        if target is not None:
            raise ApiError(
                "conflict", "The project already has a release target", {"repoId": target["id"]}
            )
    position = writer.execute(
        "SELECT COALESCE(MAX(position), 0) + 1 FROM project_repos WHERE project_id = ?",
        (project_id,),
    ).fetchone()[0]
    repo_id = new_id(PREFIXES["repo"])
    writer.execute(
        "INSERT INTO project_repos (id, project_id, owner, name, default_branch, release_scheme,"
        " is_release_target, position, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            repo_id,
            project_id,
            owner,
            name,
            default_branch,
            release_scheme,
            1 if is_release_target else 0,
            position,
            now,
            now,
        ),
    )
    return repo_id


def adopt_default_branch(
    writer: Writer, project_id: str, owner: str, name: str, branch: str, now: str
) -> None:
    """CL-500: the branch a clone checked out becomes the live repo's default branch (the repo the
    project started from). Nothing changes when it already is. Inside the caller's transaction."""
    validate_branch(branch)
    writer.execute(
        "UPDATE project_repos SET default_branch = ?, revision = revision + 1, updated_at = ?"
        " WHERE project_id = ? AND lower(owner) = lower(?) AND lower(name) = lower(?)"
        " AND retired_at IS NULL AND default_branch != ?",
        (branch, now, project_id, owner, name, branch),
    )


# -- the backfill's report -----------------------------------------------------------------------


def report_backfill(db: Database) -> list[str]:
    """Log, once, the projects whose legacy release repo the migration could not take over (not
    `owner/name`), and return their slugs. SQL cannot log, so the migration leaves them in `meta`
    and the API reports them at its next start. Only the slug is logged, never the value: a field
    that holds something else than a repo may hold anything."""
    with db.write() as conn:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = ?", (BACKFILL_SKIPPED_KEY,)
        ).fetchone()
        if row is None:
            return []
        conn.execute("DELETE FROM meta WHERE key = ?", (BACKFILL_SKIPPED_KEY,))
    try:
        found = json.loads(row["value"])
    except ValueError:
        found = []
    slugs = [str(s) for s in found] if isinstance(found, list) else []
    for slug in slugs:
        log.warning(
            "project repos: the release repo of project %s is not a valid owner/name and was"
            " not taken over; add the repo in Settings > Projects",
            slug,
        )
    return slugs
