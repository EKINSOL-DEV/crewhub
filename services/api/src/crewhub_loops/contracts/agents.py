"""Agents Management (CL-41, PLAN-crewhub-loops-agents §5.2): what `GET /api/agents` adds, the
inventory, membership and the flags of the installation.

`AgentOut` (contracts/auth) stays as it is: the detail form extends it.
"""

from typing import Annotated, Literal

from pydantic import (
    Field,
    JsonValue,
    StrictBool,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
)

from crewhub_loops.contracts.auth import AgentOut
from crewhub_loops.contracts.common import PrincipalId, ProjectRef, Request, Response
from crewhub_loops.contracts.projects import FeatureOut

LaneKind = Literal["claude", "codex", "opencode"]
LaneLifecycle = Literal["fixed", "closed"]
ObservedSource = Literal["probe", "started"]
OverrideScope = Literal["role", "lane", "account"]
AgentRightName = Literal["project_admin"]
ExecutorAvailable = Literal["yes", "no", "unknown"]
ExecutorReason = Literal[
    "unit_missing", "no_report", "stale_report", "not_reported", "no_user_manager"
]


class ExecutorFact(Response):
    """CL-131: can the machine that runs an agent action execute it? On the action read, for the
    callers who may see machine facts. Advisory: never a refusal. `unknown` (no report, a stale one,
    an older doctor, no user manager) is never `no`; `reason` says why when it is not `yes`;
    `automatic` is whether something starts a confirmed action by itself (a create with the launch
    timer), null when unknown."""

    available: ExecutorAvailable
    reason: ExecutorReason | None
    automatic: StrictBool | None  # a real boolean: "yes" is not true


class LaneDesired(Response):
    model: str | None = None
    effort: str | None = None
    account: int | None = None
    permission_mode: str


class LaneObserved(Response):
    """What was seen at `observedAt`; every value may be unknown (null)."""

    kind: LaneKind | None = None
    model: str | None = None
    effort: str | None = None
    account: int | None = None
    permission_mode: str | None = None
    source: ObservedSource


class AgentLane(Response):
    """`observed` null = never seen. `drift` names the observed values that differ from the
    desired ones (`kind`, `model`, `effort`, `account`, `permissionMode`); null = never seen."""

    id: str
    kind: LaneKind
    session: str
    name: str
    pane: str | None = None
    desired: LaneDesired
    observed: LaneObserved | None = None
    observed_at: str | None = None
    drift: list[str] | None = None
    lifecycle: LaneLifecycle
    restarting: bool


class AgentProjects(Response):
    """`memberArchived`: the archived projects where it is still a member; null for who is no
    admin."""

    lead: list[ProjectRef]
    member: list[ProjectRef]
    member_archived: list[ProjectRef] | None = None


class AgentRightOut(Response):
    id: str
    right: AgentRightName
    project: ProjectRef | None = None  # null = every project
    granted_by: str
    granted_at: str


class ExternalLimitsOut(Response):
    """What an external bot that writes may do (CL-314): the agents it may wake, and how many
    comments and new tickets it may write in an hour."""

    per_hour: int
    wakes: list[str]


class ExternalLimitsRequest(Request):
    """The whole list and the number, as the page showed them at `revision`."""

    per_hour: int
    wakes: list[str]
    revision: int


class AgentDetailOut(AgentOut):
    is_crewhub_lead: bool
    is_coordinator: bool = False  # the alert recipient and the Inbox of the quick-ask (CL-43 O6a)
    is_operator: bool = False  # sees and acts as an operator (replaces the fixed names)
    is_launcher: bool = False  # starts a confirmed create on the machine (CL-109); set by the owner
    is_builder_reader: bool = (
        False  # the builders' shared read-only key (CL-120); seed only; shown "builder (read-only)"
    )
    # protected by the owner's flag (CL-491.2 PR-2c): its delegated writes need the owner's ticket
    # and click; the crewhub lead and the coordinator are protected by their role besides
    protected: bool = False
    successor_id: str | None = None
    external: bool = False  # CL-314: an agent for a bot on another machine: no lane, no pane
    reader: bool = (
        False  # CL-313: an external bot that only reads (an exact table of routes, paced, logged)
    )
    # L1: an external bot that only looks (the installation's reads and the stream, never a write)
    viewer: bool = False
    external_limits: ExternalLimitsOut | None = None  # an external bot that writes; admins only
    not_picked_up: int = 0  # CL-314: deliveries it has not acked for more than a day
    needs_login_since: str | None = None  # CL-329: its tool says the login expired; since when
    # CL-584: the uploaded picture of the agent, `/api/agents/<name>/image?v=<id>`, or null: the
    # web then shows the letter
    image_url: str | None = None
    projects: AgentProjects
    lane: AgentLane | None = None
    rights: list[AgentRightOut] | None = None  # admins only


class AgentsDetailResponse(Response):
    agents: list[AgentDetailOut]
    # who decides the agents: `files` until the cutover, then `db` (a new agent needs `db`)
    lanes_authority: Literal["files", "db"]
    # CL-283: the home the agents' folders must lie in (the value the server validates with), for
    # a human admin only: the web's folder fields show a real path of this machine. Null for
    # anyone else.
    agent_home: str | None = None


class AgentDetailResponse(Response):
    agent: AgentDetailOut


class StillThereOut(Response):
    """A right or a membership that a request would have taken away; the request has ended."""

    kind: Literal["right", "membership"]
    agent: str
    project: str | None = None  # null = every project
    archived: bool = False  # the project has to be opened again before it can be taken away


class AgentPatchedResponse(AgentDetailResponse):
    still_there: list[StillThereOut]


class LaneOut(AgentLane):
    """A lane of the inventory. `cwd`, `resumeIds` and `env` are for admins (null otherwise)."""

    agent_id: str | None = None
    workspace: str | None = None
    anchor_pane: str | None = None
    split_direction: str | None = None
    where: str = "split"
    profile_id: str | None = None
    cwd: str | None = None
    resume_ids: dict[str, str] | None = None
    env: dict[str, str] | None = None
    # CL-744/CL-770: a codex lane's home, an opencode lane's settings folder; for admins, as `cwd`
    program_dir: str | None = None
    closed_at: str | None = None
    closed_note: str | None = None
    sort: int
    revision: int


class LanesResponse(Response):
    lanes: list[LaneOut]


class AgentProfileOut(Response):
    id: str
    key: str
    variant: str
    label: str
    kind: LaneKind | None = None
    model: str
    effort: str | None = None
    members_text: str
    sort: int
    revision: int
    lanes: int = 0  # how many lanes use it: a profile in use is not deleted (CL-182)


class AgentProfilesResponse(Response):
    profiles: list[AgentProfileOut]


class PolicyOverrideOut(Response):
    id: str
    scope: OverrideScope
    scope_ref: str
    model: str | None = None
    effort: str | None = None
    account_id: int | None = None
    reason: str
    until: str | None = None
    ends_on_quota: bool
    ticket_id: str | None = None
    set_by: str
    created_at: str
    ended_at: str | None = None
    live: bool


class PolicyOverridesResponse(Response):
    overrides: list[PolicyOverrideOut]


class ClaudeAccountCheckOut(Response):
    """CL-330: the latest check of the account's folder (fixed, non-secret fields)."""

    state: Literal["signed_in", "signed_out", "folder_missing", "unknown"]
    checked_at: str
    same_as: list[int] = []  # the other accounts signed in to the same organisation


class ClaudeAccountOut(Response):
    id: int
    label: str
    config_dir: str | None = None  # null = the default account
    resets: str | None = None
    check: ClaudeAccountCheckOut | None = (
        None  # CL-330: an admin or the crewhub lead reads it; null: never checked
    )


class ClaudeAccountsResponse(Response):
    accounts: list[ClaudeAccountOut]


class ClaudeAccountResponse(Response):
    account: ClaudeAccountOut


class PutClaudeAccountRequest(Request):
    """Both fields, as they must be afterwards. `configDir` null = the default account."""

    label: Annotated[str, Field(min_length=1, max_length=80)]
    config_dir: Annotated[str, Field(min_length=2, max_length=255)] | None


class GlobalFeatureResponse(Response):
    feature: FeatureOut
    # What is stored does not decide now: the project roles are on and do, or nobody can read
    # whether they are. Of the agent write boundary, for an admin; else null
    held: Literal["roles", "unreadable"] | None = None


class BoundaryListShown(Request):
    """Of the list of agents that the owner saw before turning the write boundary on."""

    since: Annotated[str, Field(max_length=40)]
    mark: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class PutGlobalFeatureRequest(Request):
    """`revision` is the one the caller saw."""

    value: JsonValue
    revision: Annotated[int, Field(ge=0)]
    # only looked at when the write boundary goes to `on`
    list: BoundaryListShown | None = None

    @field_validator("list", mode="wrap")
    @classmethod
    def _a_bad_list_is_no_list(
        cls, value: object, handler: ValidatorFunctionWrapHandler
    ) -> BoundaryListShown | None:
        """It may never stop turning off: `on` then says that it wants the list."""
        try:
            shown: BoundaryListShown | None = handler(value)
        except ValidationError:
            return None
        return shown


class BoundaryListRow(Response):
    agent_id: str
    agent_name: str
    project_slug: str
    project_name: str
    comments: int
    tickets: int  # new ones
    other_changes: int
    as_lead: int  # of these writes, how many while the agent was the lead there
    last: str


class BoundaryListApart(BoundaryListRow):
    """Nobody writes there now; the boundary counts for them too when they come back."""

    why: Literal["agent_off", "agent_removed", "project_archived"]


class BoundaryRefusedRow(Response):
    agent_id: str
    agent_name: str
    project_slug: str
    project_name: str
    refusals: int
    last: str
    can_join: bool  # it would still be refused there: making it a member helps


class BoundaryRefused(Response):
    """What the write boundary refused since it went on, from its own record."""

    since: str
    rows: list[BoundaryRefusedRow]
    more: int  # refusals over the cap of the record: counted, without an agent or a project
    complete: bool  # False: the record could not be read, or is not written now


class BoundaryListResponse(Response):
    """The agents that wrote in a project they are not a member of (CL-315)."""

    since: str
    until: str
    days: int
    mark: str
    rows: list[BoundaryListRow]
    apart: list[BoundaryListApart]
    refused: BoundaryRefused | None = None  # only while the boundary is on


class RoleFlagRequest(Request):
    value: bool
    revision: int


class LaneAccountRequest(Request):
    account_id: Annotated[int, Field(ge=1)]
    revision: Annotated[int, Field(ge=0)] | None = (
        None  # CL-954: the lane's as the caller read it; a browser must send it
    )


class LaneModelRequest(Request):
    model: Annotated[str, Field(min_length=1, max_length=80)]
    effort: Annotated[str, Field(min_length=1, max_length=16)]
    revision: Annotated[int, Field(ge=0)] | None = (
        None  # CL-954: the lane's as the caller read it; a browser must send it
    )


class LaneProgramDirRequest(Request):
    """CL-744: a codex lane's own home, CL-770: an opencode lane's settings folder
    (`PUT /api/agents/{name}/lane/program-dir`); null takes it away (the lane then starts as
    before)."""

    program_dir: Annotated[str, Field(min_length=2, max_length=255)] | None
    revision: Annotated[int, Field(ge=0)] | None = (
        None  # CL-954: the lane's as the caller read it; a browser must send it
    )


class LaneProgramDirOut(Response):
    """CL-744: ONE lane's program folder for whoever may start it
    (`GET /api/agents/{name}/lane/program-dir`): whether the lane exists, its kind, its folder,
    and its revision, which a change of the lane names (CL-954)."""

    name: str
    lane: bool
    kind: LaneKind | None = None
    program_dir: str | None = None
    revision: int | None = None


class ProfileModelRequest(Request):
    """CL-605: a role profile's model and effort (`PUT /api/agent-profiles/{id}/model`); `effort` is
    null for an opencode role (it takes none). `revision` is the profile's as the page read it."""

    model: Annotated[str, Field(min_length=1, max_length=80)]
    effort: Annotated[str, Field(min_length=1, max_length=16)] | None = None
    revision: Annotated[int, Field(ge=1)]


class LanePermissionModeRequest(Request):
    permission_mode: Annotated[str, Field(min_length=1, max_length=32)]
    revision: Annotated[int, Field(ge=0)] | None = (
        None  # the lane's revision as the page read it (`request_stale` when it moved)
    )


class GrantRightRequest(Request):
    agent_id: PrincipalId
    project_id: str | None = None
    right: Literal["project_admin"] = "project_admin"
