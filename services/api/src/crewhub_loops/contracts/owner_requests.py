"""Owner requests (CL-246 + CL-269): what a login asks, the card the owner sees, the reads."""

from typing import Annotated, Any, Literal, get_args

from pydantic import Field, JsonValue

from crewhub_loops.contracts.common import PrincipalId, Request, Response
from crewhub_loops.contracts.projects import ProjectSlug

Operation = Literal[
    "project.lead",
    "lead.new",
    "lead.key",
    "lane.set",
    "agent.remove",
    "project.checkout",
]
# CL-737: operations the product no longer offers (remote work sessions, CL-459, were removed on
# 15 November 2026). Their two rows stay in the table `owner_request_operations` (migration 098), so
# no migration is needed and a rollback to an older image still starts. A request for one is
# refused as an unknown operation; a stored request of one is never listed, read, approved or
# carried out. A later clean-up removes the rows and this list together.
RetiredOperation = Literal["remote.add", "remote.remove"]
RETIRED_OPERATIONS: tuple[str, ...] = get_args(RetiredOperation)
RequestState = Literal["pending", "approved", "declined", "expired", "consumed"]


class SubmitRequest(Request):
    operation: Operation
    payload: dict[str, JsonValue]


class ProjectLeadPayload(Request):
    """`project.lead`: the lead of ONE project, nothing else of it."""

    slug: ProjectSlug
    revision: Annotated[int, Field(ge=1)]
    lead_id: PrincipalId


class ProjectCheckoutPayload(Request):
    """`project.checkout` (CL-516): the owner's confirmation that this terminal may clone the repo
    ONE project started from into its root folder. Nothing but the project: the repo, the branch
    and the folder are what the server holds, frozen into the request when the owner approves."""

    slug: ProjectSlug


_Name = PrincipalId
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Effort = Annotated[str, Field(pattern=r"^[a-z]{1,16}$")]
_Kind = Literal["claude", "codex", "opencode"]
_Account = Annotated[str, Field(pattern=r"^/?[A-Za-z0-9._@+/-]{1,254}$")]  # no control characters
_Place = Literal["split", "tab", "space"]


class LeadNewPayload(Request):
    """`lead.new`: a new lead agent, its first key (THIS digest) and its lane (pane recorded once,
    later). Defaults are resolved by the terminal before the owner sees them."""

    name: _Name
    session: Annotated[str, Field(min_length=1, max_length=64)]
    kind: _Kind
    model: Annotated[str, Field(min_length=1, max_length=80)]
    effort: _Effort | None = None
    cwd: Annotated[str, Field(min_length=1, max_length=255)]
    where: _Place = "split"
    account_dir: _Account | None = None  # the claude account the CLI will start it with
    # CL-308: the claude account by NUMBER (1 = the standard account, which has no folder);
    # not together with accountDir
    account_id: Annotated[int, Field(ge=1)] | None = None
    # CL-744: a NEW codex lane's own home (its pane is told CODEX_HOME), CL-770: an opencode lane's
    # settings folder (OPENCODE_CONFIG_DIR), written with the audit line of the narrow road
    # (`lanes.program_dir`); none = as before
    program_dir: Annotated[str, Field(min_length=2, max_length=255)] | None = None
    key_digest: _Digest


class LeadKeyPayload(Request):
    """`lead.key`: the FIRST key of an existing plain lead."""

    name: _Name
    key_digest: _Digest


class LaneSetPayload(Request):
    """`lane.set`: the lane of a plain lead (or a fresh install's first lanes), pane included."""

    name: _Name
    session: Annotated[str, Field(min_length=1, max_length=64)]
    pane: Annotated[str, Field(min_length=1, max_length=64)]
    kind: _Kind
    model: Annotated[str, Field(min_length=1, max_length=80)]
    effort: _Effort | None = None
    cwd: Annotated[str, Field(min_length=1, max_length=255)]
    where: _Place = "split"
    account_dir: _Account | None = None
    account_id: Annotated[int, Field(ge=1)] | None = None  # CL-308, as in lead.new
    # CL-744: REFUSED in lane.set (only the narrow road and a new lead's lead.new set it); kept so
    # that a caller who sends it is told, never ignored
    program_dir: Annotated[str, Field(min_length=2, max_length=255)] | None = None
    # CL-408: the lane revision the writer read BEFORE it restarted the agent: a lane that changed
    # since (closed, edited) refuses the request (409 `request_stale`)
    expected_revision: Annotated[int, Field(ge=1)] | None = None


class AgentRemovePayload(Request):
    name: _Name


class PaneRequest(Request):
    pane: Annotated[str, Field(min_length=1, max_length=64)]


class AgentContextLane(Response):
    id: str
    session: str
    kind: str
    pane: str | None = None
    revision: int


class AgentContext(Response):
    name: str
    exists: bool
    role: str | None = None
    plain: bool = False  # a plain, unprotected lead: the only kind a login may touch
    ever_keyed: bool | None = (
        None  # null = unknown (a login is not told of a protected agent's keys)
    )
    lane_exists: bool = False  # whether the agent has a lane row at all (no more than that)
    agent_stamp: str | None = None  # the identity stamp the request binds
    lane: AgentContextLane | None = None


class KeyUseContext(Response):
    name: str
    last_used_at: str | None = None
    live_keys: int


class OwnerRequestOut(Response):
    id: str
    operation: Operation
    target: str
    state: RequestState
    card: dict[str, Any]  # built by the server at submit, frozen: every field the owner approves
    created_at: str
    expires_at: str
    approved_at: str | None = None
    consumed_at: str | None = None
    result: dict[str, Any] | None = None


class OwnerRequestResponse(Response):
    request: OwnerRequestOut


class PendingOwnerRequestsResponse(Response):
    requests: list[OwnerRequestOut]


class ExecuteResponse(Response):
    request_id: str
    result: dict[str, Any]


class ProjectContext(Response):
    slug: str
    revision: int
    lead_id: str
    archived: bool


class CrewhubLeadContext(Response):
    name: str | None = None
