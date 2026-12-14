"""Auth, users, agents, principals, health (PLAN §2, §7)."""

from typing import Annotated, Any, Literal

from pydantic import Field, SerializerFunctionWrapHandler, model_serializer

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


class UsersResponse(Response):
    users: list[UserOut]


class UserResponse(Response):
    user: UserOut


class CreateUserRequest(Request):
    id: PrincipalId
    display_name: Annotated[str, Field(min_length=1, max_length=80)]
    role: UserRole


class PatchUserRequest(Request):
    display_name: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    role: UserRole | None = None
    disabled: bool | None = None
    password: Annotated[str, Field(min_length=8, max_length=256)] | None = None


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
