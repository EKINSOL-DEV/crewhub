"""The repo administration (CL-26 T44b): an admin adds, edits, retires and unretires the repos of
a project and chooses its release target.

Every write is one transaction with `require_active_project` (409 `project_archived`), a
compare-and-swap and an audit event (`repo.created|updated|retired|unretired`, the repo's id in
the payload). A repo is compared on its own `revision`; the release target is a fact of the
project, so choosing it is compared on the project's revision and bumps it together with the
revisions of the repos it touches (`project.updated`, `changed: releaseRepo, releaseScheme`).

A draft release that is tagged is frozen: its tag is in the target repo. While a project has one,
the target cannot be moved, cleared or retired (409 `release_target_locked {releaseId}`). An
untagged draft keeps the snapshot it took when it was made, so the target may change under it.

The rows, the rules of a value and the one insert are `domain/repos.py` (which `domain/projects.py`
reads, so the writes that need the project live here)."""

import sqlite3
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, revision_conflict
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delegations, request_ends, role_asks
from crewhub_loops.domain.agent_access import is_human_admin
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.delegations import delegated_write
from crewhub_loops.domain.projects import (
    UNSET,
    get_project,
    require_active_project,
)
from crewhub_loops.domain.repos import (
    DEFAULT_BRANCH,
    Repo,
    insert_repo,
    list_repos,
    release_target_of,
    repo_of,
    validate_branch,
    validate_scheme,
)
from crewhub_loops.domain.rights import (
    require_human,
    require_human_or_project_admin,
    right_evidence,
)
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.timeutil import now_iso


def project_repos(
    reader: Reader, slug: str, *, include_retired: bool = False
) -> tuple[list[Repo], int]:
    """The repos of the project in their order (the retired ones last, when asked for) and the
    project's revision. An archived project answers too: reading is never refused."""
    project = get_project(reader, slug)
    repos = list_repos(reader, str(project["id"]), include_retired=include_retired)
    return _in_order(repos), int(project["revision"])


def _in_order(repos: list[Repo]) -> list[Repo]:
    """Live repos first, retired ones after them, each group by its place."""
    return sorted(repos, key=lambda r: (r.retired_at is not None, r.position, r.id))


def _number(tx: Tx, repos: list[Repo]) -> None:
    """Write the places 1..n of `repos` as they stand. A place is not a fact an admin edits on a
    repo that moves along, so no revision changes here."""
    for place, repo in enumerate(repos, start=1):
        if repo.position != place:
            tx.execute("UPDATE project_repos SET position = ? WHERE id = ?", (place, repo.id))


def _settle(tx: Tx, project_id: str) -> None:
    """Number the project's repos again after one came, went or came back."""
    _number(tx, _in_order(list_repos(tx, project_id, include_retired=True)))


def frozen_draft(reader: Reader, project_id: str) -> str | None:
    """The id of the project's draft release that is tagged already, if it has one."""
    row = reader.query_one(
        "SELECT id FROM releases WHERE project_id = ? AND state = 'draft'"
        " AND tagged_at IS NOT NULL AND deleted_at IS NULL",
        (project_id,),
    )
    return None if row is None else str(row["id"])


def _require_unlocked(tx: Tx, project_id: str) -> None:
    release_id = frozen_draft(tx, project_id)
    if release_id is not None:
        raise ApiError(
            "release_target_locked",
            "A draft release of this project is tagged, so its release target is locked",
            {"releaseId": release_id},
        )


def _project_for_write(tx: Tx, slug: str) -> sqlite3.Row:
    project = get_project(tx, slug)
    require_active_project(tx, str(project["id"]))
    return project


def _repo_for_write(tx: Tx, slug: str, repo_id: str, revision: int) -> tuple[sqlite3.Row, Repo]:
    """The project (active) and its repo at the revision the admin saw. A repo of another project
    is not found."""
    project = _project_for_write(tx, slug)
    row = tx.query_one(
        "SELECT * FROM project_repos WHERE id = ? AND project_id = ?", (repo_id, project["id"])
    )
    if row is None:
        raise ApiError("not_found", "Repo not found")
    repo = repo_of(row)
    if repo.revision != revision:
        raise revision_conflict("repo", repo.revision)
    return project, repo


def _require_as_shown(repo: Repo, seen: tuple[str, str] | None) -> None:
    """The repository and the branch a person's page showed are what is there now."""
    if seen is not None and seen != (repo.full_name, repo.default_branch):
        raise ApiError(
            "target_changed",
            "The repository or its branch changed: look at it, then try again",
            status=409,
        )


def _reload(tx: Tx, repo_id: str) -> Repo:
    row = tx.query_one("SELECT * FROM project_repos WHERE id = ?", (repo_id,))
    assert row is not None
    return repo_of(row)


def _bump_project(tx: Tx, project_id: str, now: str) -> None:
    tx.execute(
        "UPDATE projects SET revision = revision + 1, updated_at = ? WHERE id = ?",
        (now, project_id),
    )


def _target_facts(repo: Repo | None) -> dict[str, Any]:
    return {
        "releaseRepo": None if repo is None else repo.full_name,
        "releaseScheme": None if repo is None else repo.release_scheme,
    }


def _emit_target_change(
    tx: Tx, project_id: str, actor_id: str, old: Repo | None, new: Repo | None
) -> None:
    """The project's side of a change of target: what it releases from, before and after."""
    before, after = _target_facts(old), _target_facts(new)
    delegations.emit(
        tx,
        "project.updated",
        actor_id=actor_id,
        project_id=project_id,
        payload={
            "changed": [k for k in before if before[k] != after[k]],
            "old": before,
            "new": after,
            "repoId": None if new is None else new.id,
        },
    )


# -- add and edit --------------------------------------------------------------------------------


@delegated_write("repos.create", "slug")
def create_repo(
    db: Database,
    bus: Bus | None,
    slug: str,
    *,
    actor_id: str,
    owner: str,
    name: str,
    default_branch: str = DEFAULT_BRANCH,
    release_scheme: str | None = None,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> Repo:
    """Add a repo at the end of the project's list; it is not the release target. 400
    `validation_error {field}`, 409 `exists {repoId}` (any case, a retired repo included: unretire
    it), 409 `project_archived`."""
    with write_tx(db, bus) as tx:
        require_human_or_project_admin(
            tx,
            actor_id,
            str(get_project(tx, slug)["id"]),
            owner_user_id=owner_user_id,
            authorization=authorization,
        )
        project = _project_for_write(tx, slug)
        repo_id = insert_repo(
            tx,
            str(project["id"]),
            owner=owner,
            name=name,
            now=now_iso(),
            default_branch=default_branch,
            release_scheme=release_scheme,
        )
        role_asks.ask(tx, actor_id, "project.repos", str(project["id"]))
        _settle(tx, str(project["id"]))  # before the retired ones
        repo = _reload(tx, repo_id)
        delegations.emit(
            tx,
            "repo.created",
            actor_id=actor_id,
            project_id=repo.project_id,
            payload={
                **right_evidence(tx, actor_id, str(project["id"])),
                "repoId": repo.id,
                "changed": ["owner", "name", "defaultBranch", "releaseScheme"],
                "new": {
                    "owner": repo.owner,
                    "name": repo.name,
                    "defaultBranch": repo.default_branch,
                    "releaseScheme": repo.release_scheme,
                },
            },
        )
    return repo


def _place(tx: Tx, repo: Repo, position: int) -> int:
    """Put the live repo at `position` (1 = first, past the end = last) among the live repos of
    its project and number the list again. Returns the repo's new position. Only the moved repo
    counts as changed; the others keep their revision."""
    rows = _in_order(list_repos(tx, repo.project_id, include_retired=True))
    live = [r for r in rows if r.retired_at is None and r.id != repo.id]
    retired = [r for r in rows if r.retired_at is not None]
    place = min(position, len(live) + 1)
    live.insert(place - 1, repo)
    _number(tx, [*live, *retired])
    return place


@delegated_write("repos.patch", "repo_id")
def update_repo(
    db: Database,
    bus: Bus | None,
    slug: str,
    repo_id: str,
    *,
    actor_id: str,
    revision: int,
    default_branch: str | None = None,
    release_scheme: Any = UNSET,
    position: int | None = None,
    seen: tuple[str, str] | None = None,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> Repo:
    """Change the branch, the scheme (`None` = not versioned) and/or the place of a live repo.
    Nothing to change is a no-op (no revision, no event). 409 `version_conflict`,
    `project_archived`, `target_changed` (not what `seen` says), and `conflict` for a retired repo
    (unretire it first). The branch of the release target is a person's to change, or a confirmed
    request's."""
    with write_tx(db, bus) as tx:
        evidence = require_human_or_project_admin(
            tx,
            actor_id,
            str(get_project(tx, slug)["id"]),
            owner_user_id=owner_user_id,
            authorization=authorization,
        )
        _, repo = _repo_for_write(tx, slug, repo_id, revision)
        if repo.retired_at is not None:
            raise ApiError("conflict", "The repo is retired")
        _require_as_shown(repo, seen)
        old: dict[str, Any] = {}
        new: dict[str, Any] = {}
        sets: dict[str, Any] = {}
        if default_branch is not None and default_branch != repo.default_branch:
            # only a person or a confirmed request; every other answer of the check above is a no
            if (
                repo.is_release_target
                and "delegationId" not in evidence
                and not is_human_admin(tx, actor_id)
            ):
                raise ApiError(
                    "forbidden",
                    "The branch that is put live needs the owner's click. Ask the crewhub lead",
                )
            sets["default_branch"] = validate_branch(default_branch)
            old["defaultBranch"], new["defaultBranch"] = repo.default_branch, default_branch
        if release_scheme is not UNSET and release_scheme != repo.release_scheme:
            sets["release_scheme"] = validate_scheme(release_scheme)
            old["releaseScheme"], new["releaseScheme"] = repo.release_scheme, release_scheme
        if position is not None:
            placed = _place(tx, repo, position)
            if placed != repo.position:
                old["position"], new["position"] = repo.position, placed
        if not new:
            return repo
        role_asks.ask(tx, actor_id, "project.repos", repo.project_id, thing=repo_id)
        assignments = "".join(f"{column} = ?, " for column in sets)
        tx.execute(
            f"UPDATE project_repos SET {assignments}revision = revision + 1, updated_at = ?"  # noqa: S608
            " WHERE id = ?",
            (*sets.values(), now_iso(), repo_id),
        )
        delegations.emit(
            tx,
            "repo.updated",
            actor_id=actor_id,
            project_id=repo.project_id,
            payload={
                **right_evidence(tx, actor_id, repo.project_id),
                "repoId": repo_id,
                "changed": list(new),
                "old": old,
                "new": new,
            },
        )
        return _reload(tx, repo_id)


# -- the release target ----------------------------------------------------------------------------


def _mark_target(tx: Tx, repo: Repo, *, target: bool, actor_id: str, now: str) -> None:
    tx.execute(
        "UPDATE project_repos SET is_release_target = ?, revision = revision + 1, updated_at = ?"
        " WHERE id = ?",
        (1 if target else 0, now, repo.id),
    )
    delegations.emit(
        tx,
        "repo.updated",
        actor_id=actor_id,
        project_id=repo.project_id,
        payload={
            "repoId": repo.id,
            "changed": ["isReleaseTarget"],
            "old": {"isReleaseTarget": not target},
            "new": {"isReleaseTarget": target},
        },
    )


@delegated_write("repos.target", "slug")
def set_release_target(
    db: Database,
    bus: Bus | None,
    slug: str,
    *,
    actor_id: str,
    project_revision: int,
    repo_id: str | None,
    include_retired: bool = False,
    seen: tuple[str, str] | None = None,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> tuple[list[Repo], int]:
    """Make `repo_id` the repo the project releases from, or none (`None`). Compare-and-swap on the
    project's revision; it and the revisions of the repos that change are bumped. The target that
    is asked for is the target already: nothing is written. Returns the project's repos and its
    revision.

    409 `version_conflict`, `project_archived`, `release_target_locked {releaseId}`,
    `target_changed` (the repo or its branch is not what `seen` says; the project's revision does
    not move with a branch), and `conflict` for a retired repo; 404 for a repo that is not the
    project's."""
    with write_tx(db, bus) as tx:
        require_human(tx, actor_id, admin=True, authorization=authorization)
        project = _project_for_write(tx, slug)
        project_id = str(project["id"])
        if int(project["revision"]) != project_revision:
            raise revision_conflict("project", int(project["revision"]))
        chosen: Repo | None = None
        if repo_id is not None:
            row = tx.query_one(
                "SELECT * FROM project_repos WHERE id = ? AND project_id = ?",
                (repo_id, project_id),
            )
            if row is None:
                raise ApiError("not_found", "Repo not found")
            chosen = repo_of(row)
            if chosen.retired_at is not None:
                raise ApiError("conflict", "A retired repo cannot be the release target")
            _require_as_shown(chosen, seen)
        current = release_target_of(tx, project_id)
        if (None if current is None else current.id) != (None if chosen is None else chosen.id):
            _require_unlocked(tx, project_id)
            role_asks.ask(tx, actor_id, "project.repo_admin", project_id)
            now = now_iso()
            if current is not None:  # first: one live target per project (the unique index)
                _mark_target(tx, current, target=False, actor_id=actor_id, now=now)
            if chosen is not None:
                _mark_target(tx, chosen, target=True, actor_id=actor_id, now=now)
            _bump_project(tx, project_id, now)
            _emit_target_change(tx, project_id, actor_id, current, chosen)
        return project_repos(tx, slug, include_retired=include_retired)


# -- retire and unretire ---------------------------------------------------------------------------


@delegated_write("repos.retire", "repo_id")
def retire_repo(
    db: Database,
    bus: Bus | None,
    slug: str,
    repo_id: str,
    *,
    actor_id: str,
    revision: int,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> Repo:
    """Take a repo out of use; it is never deleted. Retiring the release target leaves the project
    without one (its revision is bumped). 409 `version_conflict`, `project_archived`, `conflict`
    (retired already) and `release_target_locked {releaseId}` for the target of a frozen draft."""
    with write_tx(db, bus) as tx:
        require_human(tx, actor_id, admin=True, authorization=authorization)
        _, repo = _repo_for_write(tx, slug, repo_id, revision)
        if repo.retired_at is not None:
            raise ApiError("conflict", "The repo is retired already")
        now = now_iso()
        if repo.is_release_target:
            _require_unlocked(tx, repo.project_id)
        role_asks.ask(tx, actor_id, "project.repo_admin", repo.project_id, thing=repo_id)
        if repo.is_release_target:
            _bump_project(tx, repo.project_id, now)
            _emit_target_change(tx, repo.project_id, actor_id, repo, None)
        tx.execute(
            "UPDATE project_repos SET retired_at = ?, is_release_target = 0,"
            " revision = revision + 1, updated_at = ? WHERE id = ?",
            (now, now, repo_id),
        )
        _settle(tx, repo.project_id)  # after the live ones
        request_ends.name_removed(tx, "repository", repo.project_id, repo.full_name)
        changed = ["retiredAt", *(["isReleaseTarget"] if repo.is_release_target else [])]
        delegations.emit(
            tx,
            "repo.retired",
            actor_id=actor_id,
            project_id=repo.project_id,
            payload={
                "repoId": repo_id,
                "changed": changed,
                "old": {"retiredAt": None, "isReleaseTarget": repo.is_release_target},
                "new": {"retiredAt": now, "isReleaseTarget": False},
                "fullName": repo.full_name,
            },
        )
        return _reload(tx, repo_id)


@delegated_write("repos.unretire", "repo_id")
def unretire_repo(
    db: Database,
    bus: Bus | None,
    slug: str,
    repo_id: str,
    *,
    actor_id: str,
    revision: int,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> Repo:
    """Bring a retired repo back, at the end of the live repos. It is not the release target, even
    when it was one: the admin chooses that again. 409 `version_conflict`, `project_archived`,
    `conflict` (not retired)."""
    with write_tx(db, bus) as tx:
        require_human(tx, actor_id, admin=True, authorization=authorization)
        _, repo = _repo_for_write(tx, slug, repo_id, revision)
        if repo.retired_at is None:
            raise ApiError("conflict", "The repo is not retired")
        role_asks.ask(tx, actor_id, "project.repo_admin", repo.project_id, thing=repo_id)
        now = now_iso()
        tx.execute(
            "UPDATE project_repos SET retired_at = NULL, revision = revision + 1, updated_at = ?"
            " WHERE id = ?",
            (now, repo_id),
        )
        _place(tx, _reload(tx, repo_id), len(list_repos(tx, repo.project_id)))  # the last live one
        delegations.emit(
            tx,
            "repo.unretired",
            actor_id=actor_id,
            project_id=repo.project_id,
            payload={
                "repoId": repo_id,
                "changed": ["retiredAt"],
                "old": {"retiredAt": repo.retired_at},
                "new": {"retiredAt": None},
                "fullName": repo.full_name,
            },
        )
        return _reload(tx, repo_id)
