"""Auth, users, agents, principals, health (PLAN §2, §7)."""

from typing import Annotated, Any, Literal, Self

from pydantic import (
    Field,
    SerializerFunctionWrapHandler,
    StringConstraints,
    field_validator,
    model_serializer,
    model_validator,
)

from crewhub_loops.contracts.common import (
    AgentRole,
    PrincipalId,
    PrincipalKind,
    PrincipalRef,
    PrincipalRole,
    Request,
    Response,
    Theme,
    UserRole,
)
from crewhub_loops.textsafe import BAD_CHARS


class LoginRequest(Request):
    id: Annotated[str, Field(min_length=1, max_length=64)]
    password: Annotated[str, Field(min_length=1, max_length=256)]


class PrincipalOut(Response):
    """`GET /api/auth/me` and login. `role`: admin|member (users), lead|router|probe (agents)."""

    id: str
    kind: PrincipalKind
    display_name: str
    role: PrincipalRole | None = None
    theme: Theme | None = None
    theme_default: Theme
    activity_seen_seq: int | None = None  # users, `GET /api/auth/me` only
    is_owner: bool | None = (
        None  # users: what the owner-only writes (`require_owner`) will say; never for agents
    )
    # CL-853 S3: a restricted person (an Intake requester): every route but the restricted
    # allowlist is refused, and the web shows its restricted page. Users only; never for agents.
    restricted: bool | None = None


class LoginResponse(Response):
    user: PrincipalOut


class MeResponse(Response):
    principal: PrincipalOut
    # CL-297 S8: the desktop app's API only
    desktop: Literal[True] | None = None

    def dump(self) -> dict[str, Any]:
        body = super().dump()
        if body["desktop"] is None:
            del body["desktop"]  # elsewhere the answer has no such key (not `null`)
        return body


class PatchMeRequest(Request):
    theme: Theme | None = None
    display_name: Annotated[str, Field(min_length=1, max_length=80)] | None = None


class PasswordChangeRequest(Request):
    current: Annotated[str, Field(min_length=1, max_length=256)]
    new: Annotated[str, Field(min_length=8, max_length=256)]


class UserOut(Response):
    id: str
    display_name: str
    role: UserRole
    disabled: bool
    has_password: bool
    # CL-853 S3: a restricted person (an Intake requester): refused every route but the restricted
    # allowlist until a conversion
    restricted: bool = False


class UsersResponse(Response):
    users: list[UserOut]


class UserResponse(Response):
    user: UserOut


class CreateUserRequest(Request):
    id: PrincipalId
    display_name: Annotated[str, Field(min_length=1, max_length=80)]
    role: UserRole
    # CL-853 S3: created restricted, in the account's own transaction (a member, by a human admin
    # in a session)
    restricted: bool = False


class PatchUserRequest(Request):
    display_name: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    role: UserRole | None = None
    disabled: bool | None = None
    password: Annotated[str, Field(min_length=8, max_length=256)] | None = None


# -- CL-853 S3: marking a person restricted and converting them back (§2.4) -----------------------
PreviewHash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class RestrictionRequest(Request):
    """The marking's confirmation: the hash of the preview it confirms."""

    hash: PreviewHash


class ConversionRole(Request):
    """A role a conversion gives in a project (none while the installation is unseeded)."""

    project: Annotated[str, Field(min_length=1, max_length=64)]
    role: Annotated[str, Field(min_length=1, max_length=40)]


class ConversionPreviewRequest(Request):
    roles: Annotated[list[ConversionRole], Field(max_length=500)] = []


class ConversionRequest(ConversionPreviewRequest):
    hash: PreviewHash


class AccessRoleRef(Response):
    role: str
    source: str


class OutstandingTicket(Response):
    key: str
    title: str


class OutstandingWork(Response):
    count: int
    tickets: list[OutstandingTicket]  # at most 50; `count` is exact


class Outstanding(Response):
    """The work that stays on the tickets after a marking (§2.5): the person can no longer act."""

    assigned: OutstandingWork
    waiting_on: OutstandingWork


class RestrictionPreviewProject(Response):
    project_id: str
    slug: str
    name: str
    revision: int  # the project's newest access revision (0 while unseeded)
    ending: list[AccessRoleRef]
    granting: list[str] = []  # a conversion only
    visible: bool | None = None  # a conversion only: an ordinary person reads every project
    # a conversion only, null while unseeded. false: nobody has a role here yet, so with the roles
    # in force the person can do nothing in it
    first_version: bool | None = None


class RestrictionPreviewResponse(Response):
    kind: Literal["marking", "conversion"]
    principal_id: str
    display_name: str
    disabled: bool
    state: Literal["unseeded", "seeded", "active"]
    projects: list[RestrictionPreviewProject]
    outstanding: Outstanding | None = None  # a marking only
    hash: str


class RestrictionResultResponse(Response):
    principal_id: str
    seq: int
    operation_id: str
    revisions: dict[str, int]  # project slug -> the revision written there


class RoleChangePreviewRequest(Request):
    """Give an account a project role by hand, or take one away."""

    change: Literal["give", "take"]
    role: Annotated[str, Field(min_length=1, max_length=40)]


class RoleChangeRequest(RoleChangePreviewRequest):
    hash: PreviewHash


class HeldRole(Response):
    role: str
    source: str
    by_hand: bool  # a person decided it; otherwise it follows from what the account is
    counts: bool  # false: stored, but it gives nothing now
    can_be_taken: bool
    why_not: str | None


class RoleKind(Response):
    id: str
    summary: str
    may_hold: list[Literal["person", "admin", "requester", "agent"]]  # empty: never by hand


class RoleNotGiven(Response):
    role: str
    reason: Literal["never_by_hand", "wrong_kind", "account_off", "not_a_member", "has_it"]
    text: str


class RoleAccount(Response):
    id: str
    display_name: str
    kind: Literal["person", "admin", "requester", "agent"] | None  # null: it can hold no role now
    restricted: bool
    disabled: bool
    yourself: bool
    owner: bool
    roles: list[HeldRole]
    kept_away: list[str]  # of a person: ordinary roles that somebody took away here
    may_be_given: list[str]
    not_given: list[RoleNotGiven]


class RoleHistoryChange(Response):
    principal_id: str
    display_name: str
    role: str
    source: str
    change: Literal["began", "ended"]


class RoleContentsHistory(Response):
    what: Literal["role", "change"]
    name: str
    before: list[str] | None  # null: the standard
    after: list[str] | None


class RoleHistoryEntry(Response):
    revision: int
    kind: str
    saved_by: str
    saved_by_name: str
    saved_at: str
    note: str
    changes: list[RoleHistoryChange]
    contents: list[RoleContentsHistory]  # what a role contains, or a status rule


class FirstVersionAccount(Response):
    id: str
    display_name: str
    disabled: bool


class FirstVersionGetting(FirstVersionAccount):
    kinds: list[str]  # what the account is in this project: the roles follow from it
    roles: list[str]


class FirstVersionCannot(Response):
    id: str
    name: str
    summary: str
    more: bool  # the summary says more than the name
    after: Literal["conditional", "deny"]  # conditional: it depends on the situation


class FirstVersionLeftOut(FirstVersionAccount):
    """An account that does not get all that it would get by what it is."""

    reason: Literal["was_restricted", "role_taken"]
    roles: list[str]  # what it does not get
    cannot: list[FirstVersionCannot]  # what it therefore cannot do in this project
    give_back: str


class FirstVersionPreviewResponse(Response):
    """What giving the project the first version of its roles would do. Nothing is written."""

    project_id: str
    slug: str
    name: str
    archived: bool
    created_at: str
    older_version: str  # why the project has no roles: a step back that whoever deploys must know
    state: Literal["seeded", "active"]
    in_force: bool | None
    accounts: list[FirstVersionGetting]
    left_out: list[FirstVersionLeftOut]
    restricted: list[FirstVersionAccount]  # restricted now: they get nothing here
    hash: str


class FirstVersionRequest(Request):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    hash: PreviewHash


class FirstFillingRequest(Request):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    version: PreviewHash  # of the comparison that the owner read


class FirstFillingResponse(Response):
    operation_id: str
    copy_name: str  # of the database from just before, in the folder `backup`


class RolesSwitchRequest(Request):
    """`without_whole_day`: the owner turns the roles on without a whole day on Log, and says why.
    An older page sends neither, and then the day is asked as always."""

    to: Literal["log", "on"]
    revision: Annotated[int, Field(ge=0, strict=True)]
    without_whole_day: Annotated[bool, Field(strict=True)] = False
    reason: Annotated[str, Field(max_length=200)] | None = None

    @field_validator("reason")
    @classmethod
    def _one_line(cls, reason: str | None) -> str | None:
        said = None if reason is None else " ".join(reason.split())
        if said is not None and (BAD_CHARS.search(said) or not any(c.isalnum() for c in said)):
            raise ValueError("a reason in words")
        return said

    @model_validator(mode="after")
    def _together(self) -> Self:
        if self.without_whole_day != (self.reason is not None):
            raise ValueError("a reason goes with withoutWholeDay, and only with it")
        if self.without_whole_day and self.to != "on":
            raise ValueError("withoutWholeDay goes with on")
        return self


class FirstVersionResponse(Response):
    project_id: str
    slug: str
    operation_id: str
    revision: int
    granted: int
    left_out: list[str]
    in_force: bool | None


class ProjectRolesResponse(Response):
    """Every account with its roles in one project, and the newest changes (at most 50)."""

    project_id: str
    slug: str
    state: Literal["unseeded", "seeded", "active"]
    in_force: bool | None  # false: the roles allow and refuse nothing yet; null: it cannot be read
    first_version: bool  # false: no role can be given in this project yet
    closed: str | None  # why nobody can be given a role here now
    lead_triage_missing: str | None  # Intake is on and the lead lacks its role: what to do
    roles: list[RoleKind]
    accounts: list[RoleAccount]
    history: list[RoleHistoryEntry]


class RoleActionChange(Response):
    id: str
    name: str
    summary: str
    more: bool  # the summary says more than the name
    now: Literal["deny", "conditional", "allow"]
    after: Literal["deny", "conditional", "allow"]


class RoleContentsChange(Response):
    id: str
    now: Literal["deny", "conditional", "allow"]
    after: Literal["deny", "conditional", "allow"]


class RoleChangePreviewResponse(Response):
    change: Literal["give", "take"]
    role: str
    project_id: str
    slug: str
    principal_id: str
    display_name: str
    yourself: bool
    disabled: bool
    state: Literal["unseeded", "seeded", "active"]
    in_force: bool | None  # false: the roles allow and refuse nothing yet; null: it cannot be read
    roles: list[HeldRole]
    stays: bool  # taken away here, the account still has it: it also follows from what it is
    # what this person asked agents from outside the project no longer counts, or counts again: at
    # once while the write boundary for agents is on, wherever the roles stand. null: no change
    agents_asked: Literal["shut_out", "let_in"] | None
    actions: list[RoleActionChange] | None  # null: unavailable, only when taking away
    transitions: list[RoleContentsChange]  # status changes with a rule of their own here
    loses: list[str]
    gains: list[str]
    hash: str


class RoleChangeResponse(Response):
    principal_id: str
    role: str
    change: Literal["give", "take"]
    operation_id: str
    revision: int
    in_force: bool | None


_ActionId = Annotated[str, Field(min_length=1, max_length=64)]


class RoleContentsPreviewRequest(Request):
    """New contents for one or more roles, and for the status rules. Null is the standard for a
    role. The rules are left alone when null, and `{}` puts all of them back to the standard."""

    roles: Annotated[
        dict[Annotated[str, Field(min_length=1, max_length=40)],
             Annotated[list[_ActionId], Field(max_length=200)] | None],
        Field(max_length=20),
    ] = {}  # fmt: skip
    rules: Annotated[dict[_ActionId, _ActionId], Field(max_length=40)] | None = None
    contents_revision: Annotated[int, Field(ge=0, strict=True)]  # of the page it was made on


class RoleContentsRequest(RoleContentsPreviewRequest):
    hash: PreviewHash
    reason: Annotated[str, Field(min_length=1, max_length=280, pattern=r"\S")]
    accept_nobody: bool = False


class PermissionAction(Response):
    id: str
    name: str
    summary: str
    more: bool  # the summary says more than the name


class RoleContents(Response):
    id: str
    summary: str
    can_change: bool
    own: bool
    actions: list[str]
    locked: list[str]  # always in the role, never changed
    standard: list[str]
    may_contain: list[str]


class StatusRule(Response):
    id: str
    from_: str = Field(alias="from")
    to: str
    effect: str
    standard: str
    needs: str  # an action, or `none`: nobody
    own: bool
    can_change: bool


class UnknownContents(Response):
    what: Literal["change", "change_action", "role", "role_action"]
    name: str
    within: str | None


class RoleContentsResponse(Response):
    """What every role contains in one project, and what every status change needs there."""

    project_id: str
    slug: str
    state: Literal["unseeded", "seeded", "active"]
    in_force: bool | None  # false: the roles allow and refuse nothing yet; null: it cannot be read
    closed: str | None  # why nothing can be changed here now, except back to the standard
    contents_revision: int  # goes along with a change that is made on this answer
    actions: list[PermissionAction]
    roles: list[RoleContents]
    transitions: list[StatusRule]
    rule_actions: list[str]
    unknown: list[UnknownContents]  # stored, but this version does not count it


class RoleContentsAccount(Response):
    id: str
    display_name: str
    kind: Literal["person", "admin", "requester", "agent"] | None
    disabled: bool
    yourself: bool
    actions: list[RoleContentsChange]
    transitions: list[RoleContentsChange]
    gains: list[str]
    loses: list[str]


class NobodyAnyMore(Response):
    actions: list[str]
    transitions: list[str]


class StillHappens(Response):
    change: str
    what: str


class RoleContentsPreviewResponse(Response):
    project_id: str
    slug: str
    state: Literal["unseeded", "seeded", "active"]
    in_force: bool | None  # false: the roles allow and refuse nothing yet; null: it cannot be read
    roles: dict[str, list[str] | None]
    rules: dict[str, str] | None
    # only who gains or loses; null: unavailable, only when all goes back to the standard
    accounts: list[RoleContentsAccount] | None
    warning: str | None  # what to say when `accounts` is null
    unchanged: int | None  # how many other accounts there are
    nobody: NobodyAnyMore
    still_happens: list[StillHappens]  # what crewhub itself still does under a new rule
    hash: str


class RoleContentsSaved(Response):
    operation_id: str
    revision: int
    in_force: bool | None


class AgentKeyOut(Response):
    scope: Literal["agent", "admin"] | None = None
    fingerprint: str
    created_at: str
    revoked_at: str | None = None
    last_used_at: str | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        result: dict[str, Any] = handler(self)
        if self.scope is None:
            result.pop("scope", None)
        return result


class AgentOut(Response):
    revision: int | None = None
    id: str
    display_name: str
    role: AgentRole
    herdr_session: str
    disabled: bool
    last_seen_at: str | None = None
    keys: list[AgentKeyOut] | None = None  # admins only
    terminal: bool = False  # CL-532 F: its lane names an enabled, keyed computer (a boolean only)

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        result: dict[str, Any] = handler(self)
        if self.revision is None:
            result.pop("revision", None)
        return result


class AgentResponse(Response):
    agent: AgentOut


class PatchAgentRequest(Request):
    revision: Annotated[int, Field(ge=1)] | None = None
    display_name: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    disabled: bool | None = None
    herdr_session: Annotated[str, Field(min_length=1, max_length=64)] | None = None


class PrincipalsResponse(Response):
    principals: list[PrincipalRef]


class LaneWatchHealth(Response):
    """The lane-watch probe's state (informational: a silent watcher never fails the container
    healthcheck, it is told to the coordinator instead). `ageS` is the age of the newest accepted
    batch by the server's clock; `stale` is more than 60 s."""

    state: Literal["ok", "stale", "overflow", "off"]
    age_s: int | None = None
    sweep_ms: int | None = None
    sessions_covered: int = 0
    sessions_failed: int = 0
    skipped_reads: int = 0
    spool_rows: int = 0
    gate: Literal["ok", "missing", "unknown"] = (
        "unknown"  # can the watcher ask the gate queue? `missing`: quiet lanes stay `jobs unknown`
    )
    compacted_rows: int = 0  # a LOWER BOUND (a crash or out-of-order delivery may undercount); the
    # watcher's journal line per compaction has the exact count


class HealthChecks(Response):
    db: bool
    uploads: bool
    socket: bool
    tcp: bool
    lane_watch: LaneWatchHealth | None = None  # an object, not a probe: see `healthcheck.py`


class WatchdogTransport(Response):
    """How far the stall watchdog's own messages have got (informational)."""

    oldest_pending_delivery_s: int | None = None
    unsent_notifications: int = 0
    input_obstructed: int = 0


class WatchdogHealth(Response):
    """Informational, outside `checks`: a silent watchdog must never fail the container
    healthcheck and restart the API. `monitoring` is `ok` or `unavailable:<reason>`."""

    mode: Literal["off", "observe", "nudge"]
    last_tick_at: str | None = None
    stopped: bool = False  # no tick for 3 x the interval
    last_error: str | None = None  # an exception class name
    monitoring: str = "ok"
    transport: WatchdogTransport = WatchdogTransport()
    open_stalled: int = 0
    open_attention: int = 0
    parked: int = 0  # CL-159: tickets parked on purpose right now (silent, but counted)


class LaneWakesHealth(Response):
    """The EFFECTIVE lane-wake allowlist, read from the server's own environment now (CL-98a):
    the lanes whose wakes may go out as a nudge and the leads that may get one. An empty list is no
    limit (CL-467): every lane, every lead of the installation. For an operator only (Settings →
    Features shows it before the owner turns nudge on)."""

    lanes: list[str] = []
    leads: list[str] = []
    # CL-467: is there any lead agent in this installation at all (an empty list means every
    # lead, so an empty `leads` no longer says "nobody": this does). No names.
    has_leads: bool = False


class WriteJournalDays(Response):
    """For the switch of the roles: `good` measured days in a row, of the `needed` ones; what was
    not covered on them, and what was set up without a person. `stopped` and `why`: the day before
    them that does not count. `differs`: on that day something outside crewhub wrote. Days are
    UTC."""

    good: int
    needed: int = 1  # `journal_days.NEEDED`
    uncovered: int
    setup: int
    last: str | None
    stopped: str | None
    why: str | None
    differs: str | None
    too_slow: bool
    enough: bool  # also: nobody names an action that crewhub does not know


class RoleCountDay(Response):
    """One day (UTC). `counts`; `quiet`: whole, with too few questions; `broken`: not whole, `why`
    says it; `before`: the roles were not on Log all day; `running`: today."""

    day: str
    state: Literal["counts", "quiet", "broken", "before", "running"]
    why: str | None
    questions: int
    refused: int
    tied: int
    faults: int


class RoleCountRow(Response):
    """Somebody the roles would refuse, somebody with a tie only, or a case that is counted apart
    (`apart`: then `allowed` says whether the roles would let them)."""

    project: str
    action: str
    account: str
    roles: list[str]
    allowed: bool
    fault: bool
    apart: str | None
    tie: str | None
    almost: str | None
    times: int


class RoleCountsResponse(Response):
    """CL-853: the days on Log. `good` of the `needed` days count, each with `enough` questions."""

    since: str | None
    counting: bool
    unreadable: bool
    good: int
    needed: int
    enough: int
    days: list[RoleCountDay]
    refused: list[RoleCountRow]
    tied: list[RoleCountRow]
    apart: list[RoleCountRow]
    roles_not_seen: list[str]
    actions_not_seen: list[str]


class WriteJournalHealth(Response):
    """The write journal (CL-853), which records what a change touched and never refuses one.
    `off`: by the setting. `failed`: a fault switched it off until the next start, `since` then,
    at a change of `table` when that is known. Never a reason for `ok` to be false."""

    state: Literal["on", "off", "failed"]
    since: str | None = None
    table: str | None = None
    shape: bool = False  # `table` does not have the shape it expects: a restart does not help
    unwatched: int = 0  # tables of plugins that do not have the shape it expects
    # actions somebody named that crewhub does not know, a plugin mostly
    unknown: list[str] = []
    days: WriteJournalDays | None = None  # until the roles are switched on


class RolesUnreadable(Response):
    """The project roles cannot be read (CL-853): `on` refuses everybody but an admin meanwhile,
    `log` nobody. `unreadable`: it cannot even be read whether they are on, and that refuses as `on`
    does. Never a reason for `ok` to be false; no path, table or error text."""

    since: str
    position: Literal["log", "on", "unreadable"]


class NamedProject(Response):
    slug: str
    name: str


class NoFirstVersion(Response):
    """The roles are on and these projects have no first version of their roles (CL-853): nobody but
    an admin can work in them. A program of before the project roles makes such a project. The
    first ones by name, and how many more there are."""

    projects: list[NamedProject]
    more: int


class DatabaseFileLost(Response):
    """The file of the database is gone, or another one stands there, while crewhub still has the
    real one open (CL-964). `folder`: where the newest copy is. Never a reason for `ok` to be
    false: that could restart the server, and then what is not in the copy is lost."""

    kind: Literal["gone", "replaced"]
    since: str
    folder: str | None = None
    copied_at: str | None = None
    damaged: bool = False
    failed: Literal["full", "failed"] | None = None


class DiskLow(Response):
    """A disk with crewhub's data is almost full (CL-963). Never a reason for `ok` to be false: a
    restart is just what can fail then."""

    free: int  # bytes
    database: bool
    uploads_refused: bool
    no_room_for_copy: bool


class HealthResponse(Response):
    ok: bool
    version: str
    # CL-467: the operator's emergency brake for lane wakes is on (`CHL_LANE_WAKES_FORCE_OFF=1`):
    # no wake goes out, whatever the owner's switch says. One boolean, no secret: for everybody.
    lane_wakes_forced_off: bool = False
    # CL-497: the operator's emergency brake for scheduled tasks is on
    # (`CHL_SCHEDULED_TASKS_FORCE_OFF=1`): no scheduled run starts. One boolean, no secret.
    scheduled_tasks_forced_off: bool = False
    checks: HealthChecks
    principal: PrincipalRef | None = None
    watchdog: WatchdogHealth | None = None  # only for a signed-in caller
    lane_wakes: LaneWakesHealth | None = (
        None  # only for an operator (an admin, or an agent with the operator flag)
    )
    write_journal: WriteJournalHealth | None = None  # only for a human admin
    database_file: DatabaseFileLost | None = None  # only for a human admin, while it is so
    disk_low: DiskLow | None = None  # only for a human admin, while it is so
    roles_unreadable: RolesUnreadable | None = None  # only for a human admin, while it is so
    # only for a human admin in their own browser, while it is so: it names projects
    no_first_version: NoFirstVersion | None = None
