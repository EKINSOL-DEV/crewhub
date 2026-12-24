"""Auth dependencies: signatures are the frozen contract (T0b), bodies by T1.

`current_principal` resolves session cookie (S) or agent Bearer key (K) to a `Principal`
(PLAN §7, §7a); every other guard is built on it, so tests override `current_principal` only.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import cache
from typing import Annotated, Any, Literal

from fastapi import Depends, Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.cli_logins import LOGIN_PREFIX, looks_like_pairing_credential
from crewhub_loops.auth.gate_sync import GATE_SYNC_AGENT, check_gate_sync_read
from crewhub_loops.auth.hosts import HOST_KEY_PREFIX, NOT_LOCAL
from crewhub_loops.auth.probe import check_probe_read
from crewhub_loops.auth.service import SESSION_COOKIE, AuthService
from crewhub_loops.contracts.common import AgentRole, PrincipalKind, Theme, UserRole

log = logging.getLogger(__name__)

HostKind = Literal["host"]  # a machine's report key (CL-43 O3a): never part of a response contract
PairingKind = Literal["pairing"]  # a terminal's login (CL-246): submits requests, nothing else


@dataclass(frozen=True)
class Principal:
    id: str
    kind: PrincipalKind | HostKind | PairingKind
    display_name: str
    via: Literal["session", "key"]
    role: UserRole | None = None  # users only
    agent_role: AgentRole | None = None  # agents only
    theme: Theme | None = None  # users only
    key_scope: Literal["agent", "admin"] = "agent"
    request_message: str | None = None
    owner_ticket: str | None = None
    key_fingerprint: str | None = None
    # CL-768: a host key's host is this install's computer (read with the key; False fails closed)
    host_local: bool = False
    # an agent's operator flag, read from its row where the request is resolved (never cached
    # across requests); a principal built by hand (a test) is no operator unless it says so
    operator: bool = False
    # the launcher flag (CL-109), read from the row on every request like `operator`
    launcher: bool = False
    # the shared read-only builder key (CL-120), read from the row on every request: an exact
    # table of reads (`auth/builder.py`)
    builder_reader: bool = False
    # an enabled EXTERNAL agent that only reads (CL-313): an exact table of routes, paced and
    # logged per key
    reader: bool = False
    # an enabled EXTERNAL agent that only LOOKS (L1, CrewHub World): the whole installation's
    # reads (projects, board, team, agents, tickets, events and their stream), never a write;
    # paced and logged like the reader
    viewer: bool = False
    # the human admin who made a viewer's key: the only person whose chat it reads (F1)
    viewer_maker: str | None = None
    # a login (kind `pairing`): the owner it speaks for and the web session that issued it. The
    # login's own `id` is NOT the owner's: no domain guard that resolves an actor id can mistake it.
    bound_user: str | None = None
    session_id: str | None = None
    login_expires_at: str | None = None
    # CL-853 S3: a RESTRICTED person (an Intake requester, §2.4), read with the user row on every
    # resolve (never cached across requests). The boundary in `api/security.py` refuses every
    # route but `RESTRICTED_ROUTES`; `current_principal` is the second lock. A principal built by
    # hand (a test) is not restricted unless it says so.
    restricted: bool = False

    @property
    def is_human(self) -> bool:
        return self.kind == "user"

    @property
    def is_admin(self) -> bool:
        return self.kind == "user" and self.role == "admin"

    @property
    def is_operator(self) -> bool:
        """`O` in PLAN §2: a human admin, or an enabled agent with the operator flag
        (`agents.is_operator`). Never by name."""
        return self.is_admin or (self.kind == "agent" and self.operator)


def auth_service(request: Request) -> AuthService | None:
    """The auth service, or `None` before the lifespan ran or when nothing registered it."""
    state = getattr(request.app.state, "chl", None)
    service = None if state is None else state.services.get("auth")
    return service


def _parse_bearer(header: str) -> str | None:
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token or " " in token:
        return None
    return token


def _host_principal(service: AuthService, token: str) -> Principal:
    """A `chh_` bearer: the host key. Invalid is 401 through the global limiter of agent keys."""
    identity = service.hosts.lookup(token)
    if identity is None:
        limiter = service.bearer_limiter
        if limiter.blocked():
            raise ApiError(
                "too_many_attempts",
                "Too many invalid API keys, try again later",
                headers={"Retry-After": str(limiter.retry_after())},
            )
        limiter.record_failure()
        raise ApiError("invalid_api_key", "Invalid API key")
    if identity.disabled:
        raise ApiError("host_disabled", "This host is disabled")
    return Principal(
        id=identity.id,
        kind="host",
        display_name=identity.label,
        via="key",
        key_fingerprint=identity.fingerprint,
        host_local=identity.is_local,
    )


def _pairing_principal(request: Request, service: AuthService, token: str) -> Principal:
    """A `chp_` bearer: a terminal's login. Invalid, expired or ended is 401 through the global
    limiter of keys. The principal's id is the LOGIN's id, never the owner's."""
    state = getattr(request.app.state, "chl", None)
    owner = "" if state is None else state.settings.owner_user_id
    identity = service.cli_logins.lookup(token, owner)
    if identity is None:
        limiter = service.bearer_limiter
        if limiter.blocked():
            raise ApiError(
                "too_many_attempts",
                "Too many invalid API keys, try again later",
                headers={"Retry-After": str(limiter.retry_after())},
            )
        limiter.record_failure()
        raise ApiError("login_ended", "This terminal login has ended: run crewhub login")
    service.cli_logins.touch(identity)
    return Principal(
        id=identity.id,
        kind="pairing",
        display_name=identity.label,
        via="key",
        key_fingerprint=identity.fingerprint,
        bound_user=identity.user_id,
        session_id=identity.session_id,
        login_expires_at=identity.expires_at,
    )


def pace_reader(request: Request, service: AuthService, identity: Any) -> None:
    """CL-313: a VALID reader key (or a viewer key, L1, with its own per-minute setting) is
    paced per key and every request of it is logged
    (written after the response, `api/security.py`): remember whose request this
    is, then take one place in the key's window. Past the pace: 429 with Retry-
    After, NO log row (the refusals are counted in memory and one line a minute
    says so), so a flood cannot grow the table. Also asked of a public route the
    key was sent to."""
    viewer = bool(getattr(identity, "viewer", False))
    request.state.reader_log = (identity.id, identity.fingerprint, viewer)
    settings = request.app.state.chl.settings
    limit = (
        settings.viewer_requests_per_min
        if getattr(identity, "viewer", False)
        else settings.reader_requests_per_min
    )
    wait = service.keys.reader_pacer.take(identity.fingerprint, limit)
    if wait is None:
        return
    request.state.reader_paced = True
    previous = service.keys.reader_pacer.refused(identity.fingerprint)
    if previous is not None:
        log.warning(
            "reader pace: key %s is over %d requests a minute (%d refused in the minute before)",
            identity.fingerprint,
            limit,
            previous,
        )
    raise ApiError(
        "too_many_attempts",
        f"This key is limited to {limit} requests a minute",
        headers={"Retry-After": str(wait)},
    )


def _principal_from_key(request: Request, service: AuthService, header: str) -> Principal:
    token = _parse_bearer(header)
    if token is not None and token.startswith(HOST_KEY_PREFIX):
        return _host_principal(service, token)
    identity = None if token is None else service.keys.lookup(token)
    if identity is None:
        # Failures are paced globally; a valid key is never refused by other callers' failures.
        limiter = service.bearer_limiter
        if limiter.blocked():
            raise ApiError(
                "too_many_attempts",
                "Too many invalid API keys, try again later",
                headers={"Retry-After": str(limiter.retry_after())},
            )
        limiter.record_failure()
        raise ApiError("invalid_api_key", "Invalid API key")
    if identity.disabled:
        raise ApiError("agent_disabled", "This agent is switched off")
    if identity.reader or identity.viewer:
        pace_reader(request, service, identity)
    service.keys.touch(identity)
    return Principal(
        id=identity.id,
        kind="agent",
        display_name=identity.display_name,
        via="key",
        agent_role=identity.role,  # type: ignore[arg-type]
        key_scope=identity.scope,  # type: ignore[arg-type]
        key_fingerprint=identity.fingerprint,
        operator=identity.operator,
        launcher=identity.launcher,
        builder_reader=identity.builder_reader,
        reader=identity.reader,
        viewer=identity.viewer,
        viewer_maker=identity.maker if identity.viewer else None,
    )


def resolve_principal(request: Request) -> Principal:
    """Resolve the caller from the request headers, uncached (`current_principal` caches).

    The event stream calls this again every 60 s to notice a revoked key, an expired session
    or a disabled account.

    - `Authorization: Bearer chl_…` (agent key): an invalid key is 401 and NEVER falls back to a
      cookie; a valid key together with a session cookie is 400 `ambiguous_auth`.
    - otherwise the `chl_session` cookie.
    """
    service = auth_service(request)
    if service is None:
        raise ApiError("unauthenticated", "Authentication required")
    header = request.headers.get("authorization")
    cookie = request.cookies.get(SESSION_COOKIE)
    if header is not None:
        token = _parse_bearer(header)
        if token is not None and token.startswith(LOGIN_PREFIX):
            principal = _pairing_principal(request, service, token)
        elif looks_like_pairing_credential(header):
            # `Bearer  chp_...` and the like: held to the pairing allowlist by the guard, and not
            # a valid login here (the same classifier, the one way to read the header)
            raise ApiError("login_ended", "This terminal login has ended: run crewhub login")
        else:
            principal = _principal_from_key(request, service, header)
        if cookie is not None:
            raise ApiError("ambiguous_auth", "Send either a session cookie or an API key")
        return principal
    if not cookie:
        raise ApiError("unauthenticated", "Authentication required")
    resolved = service.resolve_session(cookie)
    if resolved is None:
        raise ApiError("unauthenticated", "Authentication required")
    user = resolved.row
    if user.disabled:
        raise ApiError("user_disabled", "This account is disabled")
    from crewhub_loops.domain.project_access import is_restricted  # the domain imports this module

    return Principal(
        id=user.id,
        kind="user",
        display_name=user.display_name,
        via="session",
        role=user.role,  # type: ignore[arg-type]
        theme=user.theme,  # type: ignore[arg-type]
        restricted=is_restricted(service.store.db, user.id),  # CL-853 S3: read on every request
    )


# CL-500: the ONE route where `current_principal` hands a terminal login on to the route's own
# dependency (`require_reader_or_login`): exact method and route template, a read.
# CL-592.1: declared in `ACCESS["login_read"]` of the router that owns each route.
@cache
def login_read_routes() -> frozenset[tuple[str, str]]:
    from crewhub_loops.api.declare import access_tables

    return frozenset((method, path) for method, path in access_tables()["login_read"])


# CL-853 S3 (§2.5): the ONLY routes a restricted person reaches, by exact method and route template,
# declared in `ACCESS["restricted"]` of the router that owns each route. `api/security.py` refuses
# every other route before it runs; `current_principal` below is the second lock.
@cache
def restricted_routes() -> frozenset[tuple[str, str]]:
    from crewhub_loops.api.declare import access_tables

    return frozenset((method, path) for method, path in access_tables()["restricted"])


RESTRICTED_REFUSAL = "This account has limited access"


def _login_reads_here(request: Request) -> bool:
    route = request.scope.get("route")
    return (request.method, getattr(route, "path", None)) in login_read_routes()


def current_principal(request: Request) -> Principal:
    """Session (S) or agent key (K); 401 `unauthenticated` when there is neither."""
    principal = _resolved(request)
    if principal.restricted:
        # CL-853 S3: the boundary (`api/security.py`) refused every route but the restricted ones
        # before any route ran; this is the second lock, by the route's own template
        route = request.scope.get("route")
        if (request.method, getattr(route, "path", None)) not in restricted_routes():
            raise ApiError("forbidden", RESTRICTED_REFUSAL, status=403)
    if principal.kind == "pairing" and _login_reads_here(request):
        return principal  # `require_reader_or_login` decides what the owner's login is there
    if principal.kind == "pairing":
        # A terminal's login opens the pairing routes (`require_pairing`) and NOTHING else: not a
        # person, not an agent, no route that asks who is calling. `api/security.py` refuses it
        # before any route; this is the second lock, for a route that slipped through.
        raise ApiError(
            "pairing_not_allowed", "A terminal login opens its own routes only", status=403
        )
    if principal.kind == "host":
        # THE choke point: every route reads the caller through here, so a host key opens none of
        # them. The one dependency that accepts a host is `require_host` (the report route).
        raise ApiError("host_not_allowed", "A host key opens its own report route only", status=403)
    if principal.reader and not getattr(request.state, "builder_checked", False):
        # CL-313: a READER key (an external agent the owner made read-only) reads the reader table,
        # member projects only; every other route and method is 403, before the route
        from crewhub_loops.auth.builder import check_builder_read

        check_builder_read(request, principal.id, reader=True)
        request.state.builder_checked = True
    if principal.viewer and not getattr(request.state, "builder_checked", False):
        # L1: a VIEWER key (an external agent the owner made look-only, for CrewHub World) reads
        # the viewer table, whole installation; every other route and method is 403, before the
        # route (so no write of any kind ever reaches `scoped_principal`)
        from crewhub_loops.auth.builder import check_viewer_read

        check_viewer_read(request)
        request.state.builder_checked = True
    if principal.builder_reader and not getattr(request.state, "builder_checked", False):
        # The same choke point: the builder key reads an exact table of routes, of its member
        # projects only (CL-120)
        from crewhub_loops.auth.builder import check_builder_read

        check_builder_read(request, principal.id)
        request.state.builder_checked = True
    if principal.kind == "agent" and principal.id == GATE_SYNC_AGENT:
        # And the gate-sync key (CL-156), pinned by name: the two gate-slot numbers,
        # an exact table, deny by default
        check_gate_sync_read(request)
    elif (
        principal.kind == "agent"
        and principal.agent_role == "probe"
        and not principal.builder_reader
        and request.method in SAFE_METHODS
    ):
        # And every other probe key (CL-295): the team probe and the lane watch read their own
        # few routes (`auth/probe.py`); what they WRITE is `probe_writes()` below, checked in
        # `scoped_principal`
        check_probe_read(request, principal.id)
    return principal


def _resolved(request: Request) -> Principal:
    cached: Principal | None = getattr(request.state, "principal", None)
    if cached is not None:
        return cached
    principal = resolve_principal(request)
    request.state.principal = principal
    return principal


def require_host(request: Request) -> Principal:
    """The host whose key signed the request, and only for its own id in the path (CL-43 O3a).

    The middleware (`api/security.py`) already refused everything but the allowlisted routes with
    the key's own host id; this is the route's own check (and the marker the boot validator reads).
    An agent or a person is 403 here."""
    principal = _resolved(request)
    if principal.kind != "host" or request.path_params.get("host_id") != principal.id:
        raise ApiError("host_not_allowed", "A host key opens its own report route only", status=403)
    if not principal.host_local and not _folders_report_road(request, principal):
        raise ApiError("host_not_local", NOT_LOCAL, status=403)  # CL-768: the choke point
    return principal


# CL-768, UNTIL SLICE 6: the container road's folder reporter (the `--deploy` timer) reads the
# folder list and puts its checks, and nothing else. It rests on the LABEL, never on `is_local`.
FOLDERS_REPORT_ROUTES = frozenset(
    {("GET", "/api/hosts/{host_id}/folders"), ("PUT", "/api/hosts/{host_id}/report")}
)


def _folders_report_road(request: Request, principal: Principal) -> bool:
    from crewhub_loops.domain.hosts import FOLDERS_ONLY_LABEL  # no import cycle at load

    route = getattr(request.scope.get("route"), "path", None)
    return (
        principal.display_name == FOLDERS_ONLY_LABEL
        and (request.method, route) in FOLDERS_REPORT_ROUTES
    )


def require_pairing(request: Request) -> Principal:
    """The terminal login that signed the request, on the routes of `PAIRING_ROUTES` only (the
    middleware already refused every other route). Reads `_resolved`, never the `PrincipalDep`
    chain, which refuses a login. A person or an agent is 403 here."""
    principal = _resolved(request)
    if principal.kind != "pairing":
        raise ApiError("forbidden", "Only a terminal login opens this route", status=403)
    return principal


def _owner_in_force(state: object, owner: str) -> bool:
    """CL-752: the one owner check (`owner_problem`) on the app's database, and ONLY its new reason
    acts here: an id that can never be an owner (`reserved`). Every other state (a demoted owner)
    keeps the base's answers, which come from deeper in the route. Without an app state (no
    database to ask) the comparison alone decides, as before."""
    if state is None:
        return True
    from crewhub_loops.domain.agent_validation import owner_problem

    return owner_problem(state.db, owner) != "reserved"  # type: ignore[attr-defined]


def _owner_login(request: Request, principal: Principal) -> Principal | None:
    """The owner's terminal login, as a principal whose `id` is the OWNER's user id; None when this
    login belongs to nobody (not the owner)."""
    from crewhub_loops.settings import Settings

    state = getattr(request.app.state, "chl", None)
    owner = Settings().owner_user_id if state is None else state.settings.owner_user_id
    if (
        principal.kind == "pairing"
        and principal.bound_user == owner
        and _owner_in_force(state, owner)
    ):
        return replace(principal, id=owner)
    return None


def require_owner_or_login(request: Request) -> Principal:
    """CL-500: the OWNER, as the owner's own web session (an Origin must be present, like every
    write that stands for a click) or as the owner's terminal login (`crewhub lead new` reports
    with it). Returns a principal whose `id` is the OWNER's user id in both cases; the domain still
    asks `require_owner`. An agent, a host or any other person is 403 `owner_only`. A route that
    uses this is also in `PAIRING_ROUTES` (the boot validator holds the two equal)."""
    from crewhub_loops.settings import Settings

    principal = _resolved(request)
    login = _owner_login(request, principal)
    if login is not None:
        return login
    state = getattr(request.app.state, "chl", None)
    owner = Settings().owner_user_id if state is None else state.settings.owner_user_id
    if principal.kind == "user" and principal.via == "session" and principal.id == owner:
        if "origin" not in request.headers:
            raise ApiError("origin_required", "This must come from the web app", status=403)
        if not _owner_in_force(state, owner):  # CL-752: LAST in this check, behind the Origin
            raise ApiError("owner_only", "Only the owner may do this", status=403)
        return principal
    raise ApiError("owner_only", "Only the owner may do this", status=403)


def require_owner_session(
    request: Request, principal: Annotated[Principal, Depends(current_principal)]
) -> Principal:
    """CL-529: the OWNER's own signed-in web session, and nothing else: the click is the
    confirmation. An Origin must be present (a click from the web app). A terminal login is
    refused by the middleware before it gets here (the route is not in `PAIRING_ROUTES`); an agent
    key, a reader, a viewer or another person is 403 `owner_only`."""
    from crewhub_loops.settings import Settings

    state = getattr(request.app.state, "chl", None)
    owner = Settings().owner_user_id if state is None else state.settings.owner_user_id
    if principal.kind == "user" and principal.via == "session" and principal.id == owner:
        if "origin" not in request.headers:
            raise ApiError("origin_required", "This must come from the web app", status=403)
        if not _owner_in_force(state, owner):  # CL-752: LAST in this check, behind the Origin
            raise ApiError("owner_only", "Only the owner may do this", status=403)
        return principal
    raise ApiError("owner_only", "Only the owner may do this", status=403)


def session_needs_origin(
    request: Request, principal: Annotated[Principal, Depends(current_principal)]
) -> Principal:
    """CL-575: the same Origin rule as `require_owner_session`, for a route that an agent key or an
    operator may also call: a signed-in SESSION (a person's browser click) must send an Origin
    (403 `origin_required`, the same refusal); a key is judged by the route's domain as before. An
    Origin that is sent must be a trusted one: the global guard (`api/security.py`) refuses it."""
    if principal.via == "session" and "origin" not in request.headers:
        raise ApiError("origin_required", "This must come from the web app", status=403)
    return principal


def require_reader_or_login(
    request: Request, principal: Annotated[Principal, Depends(current_principal)]
) -> Principal:
    """CL-500: a READ that the owner's terminal login may also make (`crewhub lead new` reads the
    start of a project with it; `current_principal` lets a login through on that one route only).
    The owner's login is returned as in `require_owner_or_login`, any other login is 403; anyone
    else is exactly what `current_principal` made of them (a session, an agent key). The route is
    in `PAIRING_ROUTES`, GET only."""
    if principal.kind == "pairing":
        login = _owner_login(request, principal)
        if login is None:
            raise ApiError("owner_only", "Only the owner may do this", status=403)
        return login
    return principal


def require_owner_terminal_login(
    request: Request, principal: Annotated[Principal, Depends(current_principal)]
) -> Principal:
    """CL-528: a READ for the OWNER's terminal login ONLY (`crewhub lead start` asks which
    project has the lead's folder as its root). The owner's login is returned (its `id` is the
    owner); any other login, an agent key (admin; a reader, viewer or builder key is refused by
    its own table before this), a host and a web session are all 403 `owner_only`. The route
    is in `PAIRING_ROUTES`, GET only."""
    login = _owner_login(request, principal) if principal.kind == "pairing" else None
    if login is None:
        raise ApiError("owner_only", "Only the owner's terminal login may read this", status=403)
    return login


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@cache
def probe_writes() -> frozenset[tuple[str, str]]:
    """CL-592.1: the routes a probe key may WRITE, from `ACCESS["probe_write"]` of the routers."""
    from crewhub_loops.api.declare import access_tables

    return frozenset((method, path) for method, path in access_tables()["probe_write"])


@cache
def lane_watch_write() -> tuple[str, tuple[str, str]]:
    """The identity that may write the lane-watch observations, and that route
    (`ACCESS["lane_watch_write"]`)."""
    from crewhub_loops.api.declare import access_tables

    ((method, path, identity),) = access_tables()["lane_watch_write"]
    return identity, (method, path)


def _is_builder_run_route(request: Request) -> bool:
    """CL-497 S5c: the builder key's two run routes (`auth/builder.builder_run_routes()`), by the
    route template; `check_builder_read` already refused every other route for that key."""
    from crewhub_loops.auth.builder import builder_run_routes

    route = request.scope.get("route")
    return (request.method, getattr(route, "path", "") or "") in builder_run_routes()


def key_scope_refusal(
    principal: Principal, method: str, path: str, *, builder_run: bool = False
) -> None:
    """The scope of a KEY, once: an admin-scoped key reaches only the admin routes, the probe key
    writes only the team snapshot (and the builder run routes it also holds), the lane-watch key
    only its own route. `scoped_principal` applies it to a request; a feature's `comment.create`
    command applies it to the path of the comment route. Raises the same 403s."""
    if principal.kind == "agent" and principal.key_scope == "admin":
        from crewhub_loops.auth.authorize import admin_route_allowed

        if not admin_route_allowed(method, path):
            raise ApiError("forbidden", "This route is outside the admin key scope")
    if (
        principal.kind == "agent"
        and principal.agent_role == "probe"
        and method not in SAFE_METHODS
        and (method, path) not in probe_writes()
        and not (principal.builder_reader and builder_run)
    ):
        raise ApiError("forbidden", "The probe key may only write the team snapshot")
    if (
        principal.kind == "agent"
        and principal.id == lane_watch_write()[0]
        and method not in SAFE_METHODS
        and (method, path) != lane_watch_write()[1]
    ):
        # the lane-watch key shares the role `probe`: it writes its own route only
        raise ApiError("forbidden", "The lane-watch key may only post lane observations")


def scoped_principal(
    request: Request, principal: Annotated[Principal, Depends(current_principal)]
) -> Principal:
    """`current_principal` plus the probe's scope (PLAN §7a): role `probe` may read and PUT the team
    snapshot, nothing else. Built on `current_principal`, so a test override of it is scoped too."""
    service = auth_service(request)
    if (
        request.method not in SAFE_METHODS
        and service is not None
        and service.keys.identity_frozen(
            principal.id, request.headers.get("crewhub-request-message")
        )
    ):
        raise ApiError("identity_frozen", "This identity is being migrated", status=409)
    key_scope_refusal(
        principal, request.method, request.url.path, builder_run=_is_builder_run_route(request)
    )
    ticket = None
    if principal.kind == "agent" and principal.key_scope == "admin":
        ticket = request.headers.get("crewhub-owner-ticket")
        if ticket is not None:
            from crewhub_loops.ids import parse_ticket_ref

            if len(ticket) > 32 or parse_ticket_ref(ticket) is None:
                raise ApiError("validation_error", "Invalid owner ticket reference")
    return replace(
        principal,
        request_message=request.headers.get("crewhub-request-message"),
        owner_ticket=ticket,
    )


async def bound_principal(
    request: Request, principal: Annotated[Principal, Depends(scoped_principal)]
) -> Principal:
    """`scoped_principal` plus the commit guard of an identity migration's write freeze.

    It is async on purpose: a context variable set here reaches the endpoint (a sync endpoint runs
    in a copy of this context) and the background tasks it starts, so every write transaction of
    the request is checked right before COMMIT. A refused write of a GET is dropped silently."""
    from crewhub_loops.auth import caller
    from crewhub_loops.auth.agents import frozen_guard
    from crewhub_loops.db.connection import commit_guard

    caller.current.set(principal)  # CL-853: for who has only the id, not the key
    request.state.seen = caller.Seen()
    caller.seen.set(request.state.seen)
    commit_guard.set(
        frozen_guard(
            principal.id,
            request.headers.get("crewhub-request-message"),
            read=request.method in SAFE_METHODS,
        )
    )
    return principal


PrincipalDep = Annotated[Principal, Depends(bound_principal)]


def require_user(principal: PrincipalDep) -> Principal:
    """Any authenticated principal (S or K)."""
    return principal


def require_human(principal: PrincipalDep) -> Principal:
    """A signed-in person (S): quick-ask, `/api/me/waiting`, password change."""
    if not principal.is_human:
        raise ApiError("forbidden", "Humans only")
    return principal


def require_admin(principal: PrincipalDep) -> Principal:
    """A human admin (A)."""
    if not principal.is_admin:
        raise ApiError("forbidden", "Admin only")
    return principal


def require_agent(principal: PrincipalDep) -> Principal:
    """Any agent (K): `/api/agents/me/queue`, `deliveries/{id}/seen`."""
    if principal.kind != "agent":
        raise ApiError("forbidden", "Agents only")
    return principal


def require_operator(principal: PrincipalDep) -> Principal:
    """Operators (O): admins and the agents with the operator flag."""
    if not principal.is_operator:
        raise ApiError("forbidden", "Operators only")
    return principal


def require_deploy_operator(principal: PrincipalDep) -> Principal:
    """The agent with the operator flag (CL-128): the only caller of the deploy executor routes.

    Never a person, even an admin: the report of a deploy is the machine's own word."""
    if principal.kind != "agent" or not principal.operator:
        raise ApiError("forbidden", "The operator agent only")
    return principal


def require_agent_role(*roles: AgentRole) -> Callable[[Principal], Principal]:
    """Agent with one of `roles`: R = `router`, B = `probe`."""

    def dependency(principal: PrincipalDep) -> Principal:
        if principal.kind != "agent" or principal.agent_role not in roles:
            raise ApiError("forbidden", "Agent role required")
        return principal

    return dependency
