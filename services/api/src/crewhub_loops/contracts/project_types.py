"""`GET /api/project-types` (CL-294): the closed list of project types."""

from typing import Annotated, Literal

from pydantic import Field

from crewhub_loops.contracts.common import Request, Response


class ProjectTypeOut(Response):
    id: str
    label: str
    explainer: str
    skills: list[str]  # folders of skills/; installing them is a later step
    # the type's DEFAULT template name ('*' of `templates`; '' = none)
    ticket_template: str
    # CL-369 part 2: the assignments, `"*"` the default and a ticket kind for that kind only
    templates: dict[str, str] = {}
    # CL-377: where the type comes from: `builtin` (config/project-types.json) or `made`
    source: Literal["builtin", "made"] = "builtin"
    archived: bool = (
        False  # made types only: hidden for NEW projects, the projects that have it keep working
    )
    version: int | None = None  # made types only: the version an edit must carry
    used_by: int = 0  # how many projects have this type
    missing_skills: list[
        str
    ] = []  # skills this type names that no longer exist: dropped from use, shown as a warning


class SkillOut(Response):
    name: str
    summary: str  # one line on what the skill does


class SkillsResponse(Response):
    skills: list[SkillOut]


class ProjectTypesResponse(Response):
    types: list[ProjectTypeOut]


class ProjectTypeResponse(Response):
    type: ProjectTypeOut


class PutTypeTemplatesRequest(Request):
    """Replaces ALL of one type's assignments at once. `"*"` is the default; a key that is a
    ticket kind
    is for that kind only. Every name must be a live (not archived) template."""

    templates: dict[str, str]


TypeId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")]
TypeLabel = Annotated[str, Field(min_length=1, max_length=40)]
TypeExplainer = Annotated[str, Field(min_length=1, max_length=400)]


class CreateProjectTypeRequest(Request):
    """A person makes a type: a name, an explainer, skills chosen from the reviewed ones and,
    optionally, its template assignments in the same step (a duplicate of a built-in type
    carries its own).
    """

    id: TypeId
    label: TypeLabel
    explainer: TypeExplainer
    skills: list[str] = []
    templates: dict[str, str] = {}


class UpdateProjectTypeRequest(Request):
    version: int  # the version the editor loaded: a stale one is 409 `version_conflict`
    label: TypeLabel
    explainer: TypeExplainer
    skills: list[str] = []
