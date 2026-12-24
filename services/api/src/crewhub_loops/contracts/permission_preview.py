"""Owner-only, read-only project permission comparisons."""

from typing import Annotated, Literal, Self

from pydantic import Field, StrictBool, model_validator

from crewhub_loops.contracts.auth import PermissionAction
from crewhub_loops.contracts.common import Request, Response

Outcome = Literal["allow", "conditional", "deny"]
Delta = Literal["gain", "loss", "same"]
BoundaryMode = Literal["off", "log", "on"]
ObstacleKind = Literal[
    "frozen", "filled", "not_ready", "switch", "intake", "record", "mapping", "rights"
]


class PermissionPreviewRequest(Request):
    offset: int = Field(default=0, strict=True, ge=0, le=2_147_483_647)
    limit: int = Field(default=5, strict=True, ge=1, le=5)
    version: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$", max_length=64)] | None = None
    retain_agent_work: StrictBool = False

    @model_validator(mode="after")
    def require_version(self) -> Self:
        if self.offset and self.version is None:
            raise ValueError("Continuing the preview requires its version")
        return self


class PermissionChange(Response):
    kind: Literal["action", "transition"]
    id: str
    name: str  # of the right; of a move: the right that it needs
    summary: str
    more: bool  # the summary says more than the name
    rule: str | None  # a move: what it does, whatever the exact request was
    current: Outcome
    proposed: Outcome
    delta: Delta
    conditional: bool
    retained: Outcome | None
    remaining_delta: Delta | None


class PermissionPreviewItem(Response):
    project: str
    archived: bool
    principal_id: str | None
    enabled: bool | None
    # The roles that this account gets by the first filling, or has now when that was done
    roles: list[str]
    changes: list[PermissionChange]
    planned_changes: list[PermissionChange]
    # Of the actions in `newActions` only, never counted among `changes`
    new_changes: list[PermissionChange]


class FillingObstacle(Response):
    """One thing that stands in the way of the first filling of the roles. `unreadable`: whether it
    does cannot be read, and that stops the filling too."""

    kind: ObstacleKind
    unreadable: bool
    projects: list[str]  # the slugs, for `intake`, `mapping` and `rights`
    # For `rights`: accounts per project; of those, the ones whose account is off or whose project
    # is archived
    changed: int = Field(ge=0)
    disabled: int = Field(ge=0)
    archived: int = Field(ge=0)
    # For `not_ready`: what people still have to do first
    sentences: list[str]


class PermissionPreviewResponse(Response):
    state: Literal["unseeded", "seeded", "active"]
    basis: Literal["mapping", "stored"]
    retain_agent_work: bool
    agent_write_boundary: BoundaryMode
    agent_write_boundary_revision: int = Field(ge=0)
    catalogue_ceilings_only: Literal[True] = True
    verified: Literal[False] = False
    version: str
    total: int
    next_offset: int | None
    items: list[PermissionPreviewItem]
    # The project roles decide these from their first day. There is no old rule to compare
    # with, so "nothing changes" says nothing about them
    new_actions: list[PermissionAction]
    # The slugs of the projects that have no roles at all: an older version made them. They are not
    # in `items`, and the roles cannot be turned on while there is one.
    without_first_version: list[str]
    # Everything that stands in the way of the first filling. Empty: nothing does.
    filling_obstacles: list[FillingObstacle]
