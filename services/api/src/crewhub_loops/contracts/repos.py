"""The repos of a project (CL-26 T44b; PLAN projects §2.2).

The bounds only: the rules of an owner, a name and a branch are the domain's (`domain/repos.py`),
so a bad value answers 400 `validation_error {field}` whatever it is. The URL of a repo is derived
from its owner and name, never accepted."""

from typing import Annotated

from pydantic import Field, model_validator

from crewhub_loops.contracts.common import Request, Response
from crewhub_loops.contracts.releases import ReleaseScheme

# Wider than the rules allow (owner 39, name 100, branch 100): the domain says which field is wrong.
RepoText = Annotated[str, Field(max_length=200)]
Revision = Annotated[int, Field(ge=1)]


class RepoOut(Response):
    id: str
    owner: str
    name: str
    full_name: str  # `owner/name`
    url: str  # https://github.com/{owner}/{name}
    default_branch: str
    release_scheme: ReleaseScheme | None = None  # None = not versioned
    versioned: bool
    is_release_target: bool
    position: int
    retired_at: str | None = None
    revision: int


class RepoResponse(Response):
    repo: RepoOut


class ReposResponse(Response):
    repos: list[RepoOut]
    project_revision: int  # compare-and-swap of PUT /api/projects/{slug}/release-target


class CreateRepoRequest(Request):
    owner: RepoText
    name: RepoText
    default_branch: RepoText = "main"
    release_scheme: ReleaseScheme | None = None


class SeenRepo(Request):
    """The repository and its branch as the page showed them when a person pressed (CL-947). It is
    only compared with what is there now. A page from before this sends nothing: it must reload."""

    repo: RepoText  # `owner/name`
    branch: RepoText


class PatchRepoRequest(Request):
    """Absent = unchanged. `releaseScheme: null` makes the repo unversioned; the other fields
    always have a value. Owner and name never change: another repo is another row."""

    revision: Revision
    default_branch: RepoText | None = None
    release_scheme: ReleaseScheme | None = None
    position: Annotated[int, Field(ge=1, le=10_000)] | None = None  # the place among the live repos
    seen: SeenRepo | None = None  # a person sends it with `defaultBranch`

    @model_validator(mode="after")
    def _null_only_where_it_means_something(self) -> "PatchRepoRequest":
        for field in ("default_branch", "position"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class RepoRevisionRequest(Request):
    """`POST …/repos/{id}/retire` and `/unretire`: the revision of the repo the admin saw."""

    revision: Revision


class ReleaseTargetRequest(Request):
    """`PUT /api/projects/{slug}/release-target`: the repo the project releases from, or `null`
    for none. `repoId` is always sent."""

    project_revision: Revision
    repo_id: Annotated[str, Field(min_length=1, max_length=64)] | None
    seen: SeenRepo | None = None  # a person sends it with a repo: that repo, as the page showed it
