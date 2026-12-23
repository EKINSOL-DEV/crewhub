"""The repos of a project (CL-26 T44b; PLAN projects §2.2).

Everybody who is signed in (a person or an agent) reads them; only a human admin writes. crewhub
never calls GitHub: the URL of a repo is derived from its owner and name, and a branch is never
probed."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.authorize import require_admin_or_lead
from crewhub_loops.auth.deps import Principal, require_user
from crewhub_loops.contracts.repos import (
    CreateRepoRequest,
    PatchRepoRequest,
    ReleaseTargetRequest,
    RepoOut,
    RepoResponse,
    RepoRevisionRequest,
    ReposResponse,
    SeenRepo,
)
from crewhub_loops.domain import repo_admin as service
from crewhub_loops.domain.projects import UNSET
from crewhub_loops.domain.repos import Repo

MOUNT_ORDER = 280  # CL-592.1: where create_app mounts this router (today's order)
AUDIT_DELEGATED = (  # CL-592.1: audit actions with the shared delegated-write evidence
    "repos.create",
    "repos.patch",
    "repos.retire",
    "repos.target",
    "repos.unretire",
)
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "agent_administration": [
        ("PUT", "/api/projects/{slug}/release-target"),
        ("POST", "/api/projects/{slug}/repos/{repo_id}/retire"),
        ("POST", "/api/projects/{slug}/repos/{repo_id}/unretire"),
    ],
    "project_admin_right": [
        ("POST", "/api/projects/{slug}/repos"),
        ("PATCH", "/api/projects/{slug}/repos/{repo_id}"),
    ],
}
router = APIRouter(prefix="/api")

Admin = Annotated[Principal, Depends(require_admin_or_lead)]
IncludeRetired = Annotated[bool, Query(alias="includeRetired")]


def repo_out(repo: Repo) -> RepoOut:
    return RepoOut(
        id=repo.id,
        owner=repo.owner,
        name=repo.name,
        full_name=repo.full_name,
        url=repo.url,
        default_branch=repo.default_branch,
        release_scheme=repo.release_scheme,  # type: ignore[arg-type]
        versioned=repo.versioned,
        is_release_target=repo.is_release_target,
        position=repo.position,
        retired_at=repo.retired_at,
        revision=repo.revision,
    )


def _seen(principal: Principal, seen: SeenRepo | None) -> tuple[str, str] | None:
    """What the person's page showed. An agent has no page: the card of its request says it."""
    if not principal.is_human:
        return None
    if seen is None:
        raise ApiError(
            "page_outdated",
            "crewhub was updated while this page was open. Reload the page, then try again",
            status=409,
        )
    return seen.repo, seen.branch


def _repos(found: tuple[list[Repo], int]) -> ReposResponse:
    repos, revision = found
    return ReposResponse(repos=[repo_out(r) for r in repos], project_revision=revision)


@router.get("/projects/{slug}/repos", dependencies=[Depends(require_user)])
def list_repos(
    slug: str, state: StateDep, include_retired: IncludeRetired = False
) -> ReposResponse:
    """The live repos in their order; `includeRetired=1` adds the retired ones after them."""
    return _repos(service.project_repos(state.db, slug, include_retired=include_retired))


@router.post("/projects/{slug}/repos", status_code=201)
def create_repo(
    slug: str,
    body: CreateRepoRequest,
    principal: Annotated[Principal, Depends(require_user)],
    state: StateDep,
) -> RepoResponse:
    """400 `validation_error {field}`; 409 `exists {repoId}` (any case, a retired repo too: it is
    unretired instead), `project_archived`."""
    repo = service.create_repo(
        state.db,
        state.bus,
        slug,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        owner=body.owner,
        name=body.name,
        default_branch=body.default_branch,
        release_scheme=body.release_scheme,
    )
    return RepoResponse(repo=repo_out(repo))


@router.patch("/projects/{slug}/repos/{repo_id}")
def patch_repo(
    slug: str,
    repo_id: str,
    body: PatchRepoRequest,
    principal: Annotated[Principal, Depends(require_user)],
    state: StateDep,
) -> RepoResponse:
    """Compare-and-swap on the repo's `revision`. Absent = unchanged; `releaseScheme: null` makes
    the repo unversioned. Owner and name never change. A person who changes the branch sends what
    the page showed: 409 `target_changed` when that is different now, `page_outdated` without it."""
    repo = service.update_repo(
        state.db,
        state.bus,
        slug,
        repo_id,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        revision=body.revision,
        default_branch=body.default_branch,
        release_scheme=(
            body.release_scheme if "release_scheme" in body.model_fields_set else UNSET
        ),
        position=body.position,
        seen=None if body.default_branch is None else _seen(principal, body.seen),
    )
    return RepoResponse(repo=repo_out(repo))


@router.put("/projects/{slug}/release-target")
def put_release_target(
    slug: str,
    body: ReleaseTargetRequest,
    principal: Admin,
    state: StateDep,
    include_retired: IncludeRetired = False,
) -> ReposResponse:
    """The repo the project releases from, or none. Compare-and-swap on the project's revision;
    409 `release_target_locked` while a draft release of the project is tagged. A person who
    chooses a repo sends what the page showed of it: 409 `target_changed`, `page_outdated`."""
    return _repos(
        service.set_release_target(
            state.db,
            state.bus,
            slug,
            actor_id=principal.id,
            project_revision=body.project_revision,
            authorization=principal,
            owner_user_id=state.settings.owner_user_id,
            repo_id=body.repo_id,
            include_retired=include_retired,
            seen=None if body.repo_id is None else _seen(principal, body.seen),
        )
    )


@router.post("/projects/{slug}/repos/{repo_id}/retire")
def retire_repo(
    slug: str, repo_id: str, body: RepoRevisionRequest, principal: Admin, state: StateDep
) -> RepoResponse:
    repo = service.retire_repo(
        state.db,
        state.bus,
        slug,
        repo_id,
        actor_id=principal.id,
        revision=body.revision,
        authorization=principal,
        owner_user_id=state.settings.owner_user_id,
    )
    return RepoResponse(repo=repo_out(repo))


@router.post("/projects/{slug}/repos/{repo_id}/unretire")
def unretire_repo(
    slug: str, repo_id: str, body: RepoRevisionRequest, principal: Admin, state: StateDep
) -> RepoResponse:
    repo = service.unretire_repo(
        state.db,
        state.bus,
        slug,
        repo_id,
        actor_id=principal.id,
        revision=body.revision,
        authorization=principal,
        owner_user_id=state.settings.owner_user_id,
    )
    return RepoResponse(repo=repo_out(repo))
