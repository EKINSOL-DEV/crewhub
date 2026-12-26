"""Request-level guards: host/Origin allowlist, `Cache-Control: private, no-store` on `/api`, and
the boot-time audit that every mounted `/api` route is behind `current_principal`.

Pure ASGI middlewares (no `BaseHTTPMiddleware`), so long-lived NDJSON streams pass through
untouched and the same code guards TCP and the Unix socket.

`AuthGuard` denies EVERY `/api/*` request with 401 unless the caller is a valid principal,
whether the path belongs to a finished router, an empty one or nothing at all (`/api/nope` is
401, not 404). Only login, health and the two first-start setup routes are public. The principal it
resolves is handed to `current_principal` through the request state, so a request is resolved
once. `assert_routes_guarded` is the second line: it fails app creation for a route that does
not depend on `current_principal`.
"""

import json
import re
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from functools import cache
from urllib.parse import parse_qsl, urlencode

import anyio
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from starlette.requests import Request
from starlette.routing import BaseRoute
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from crewhub_loops import service_profile
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.origin_watch import (
    observe_absent,
    observe_unknown,
    session_write_without_origin,
)
from crewhub_loops.auth import still
from crewhub_loops.auth.builder import limited_bearer
from crewhub_loops.auth.cli_logins import looks_like_pairing_credential
from crewhub_loops.auth.deps import (
    RESTRICTED_REFUSAL,
    SAFE_METHODS,
    auth_service,
    current_principal,
    pace_reader,
    require_host,
    require_owner_or_login,
    require_owner_session,
    require_owner_terminal_login,
    require_pairing,
    require_reader_or_login,
    resolve_principal,
    restricted_routes,
)
from crewhub_loops.auth.gate_sync import is_gate_sync_bearer
from crewhub_loops.auth.hosts import HOST_KEY_PREFIX
from crewhub_loops.auth.probe import is_probe_bearer
from crewhub_loops.auth.service import SESSION_COOKIE, token_hash
from crewhub_loops.db.connection import still_holds
from crewhub_loops.domain import desktop_sharing, reader_log
from crewhub_loops.ids import CROCKFORD, ID_LEN, PRINCIPAL_ID_RE, PROJECT_SLUG_RE
from crewhub_loops.settings import Settings, normalise_origin
from crewhub_loops.shutdown import WorkersClosedError


# (method, path) of the only routes reachable without credentials, and the public routes whose
# credentials are never resolved (a stale cookie must not matter). CL-592.1: each router file
# declares its own in `ACCESS` ("public", "public_never_resolved"); `api/declare.py` joins them.
# The routers import this module, so the joins are made on first use (the boot, `create_app`).
@cache
def public_routes() -> frozenset[tuple[str, str]]:
    from crewhub_loops.api.declare import access_tables

    tables = access_tables()
    return frozenset(tables["public"] + tables["public_never_resolved"])


@cache
def never_resolved_paths() -> frozenset[str]:
    from crewhub_loops.api.declare import access_tables

    return frozenset(path for _, path in access_tables()["public_never_resolved"])


# The routes a HOST key (`chh_`, CL-43 O3a) opens, by method and path template; `{host_id}` is the
# key's own host. Nothing else is reachable with it: the guard answers 403 before any route runs.
# The report, and (O7) the read of the folders it is asked to check. The boot validator
# (`assert_host_routes`) holds this table and the routes that use `require_host` equal.
@cache
def host_routes() -> tuple[tuple[str, str], ...]:
    """CL-592.1: joined from the router files' `ACCESS["host"]` (the report, the folders, the lead
    starts, the tasks, the pane channel)."""
    from crewhub_loops.api.declare import access_tables

    return access_tables()["host"]


# What each placeholder of a host route template may be: ONE table, read by the allowlist's regexes
# below and by the start's overlap check (`assert_route_patterns_apart`, CL-606).
HOST_ROUTE_PARAMS: dict[str, str] = {
    "host_id": rf"(?P<host_id>hs_[{CROCKFORD}]{{{ID_LEN}}})",
    "request_id": rf"(?P<request_id>ls_[{CROCKFORD}]{{{ID_LEN}}})",
    "task_id": rf"(?P<task_id>ht_[{CROCKFORD}]{{{ID_LEN}}})",
    "work_id": r"(?P<work_id>pw_[0-9a-f]{16})",
    "lease_id": r"(?P<lease_id>pl_[A-Za-z0-9_-]{22})",
}


def _route_re(template: str, params: dict[str, str]) -> str:
    """The template with each `{name}` of `params` replaced by its regex (the same text the
    allowlist always compiled). A placeholder the table does not know is left as it is: the start
    refuses it (`assert_route_patterns_apart`)."""
    for name, regex in params.items():
        template = template.replace("{" + name + "}", regex)
    return template


@cache
def _host_route_res() -> tuple[tuple[str, re.Pattern[str]], ...]:
    return tuple(
        (method, re.compile(_route_re(template, HOST_ROUTE_PARAMS)))
        for method, template in host_routes()
    )


def host_request_allowed(scope: Scope, request: Request, host_id: str) -> bool:
    """Exactly: an allowlisted method, the raw and the decoded path both the template (no escaped
    character, no `..`, no trailing slash, no other case), no query string, and the host id is
    the key's own."""
    path = scope.get("path", "")
    raw = scope.get("raw_path")
    if not isinstance(raw, bytes) or raw != path.encode() or scope.get("query_string"):
        return False
    for method, pattern in _host_route_res():
        found = pattern.fullmatch(path)
        if found is not None and method == request.method:
            return found.group("host_id") == host_id
    return False


# The routes a terminal LOGIN (`chp_`, CL-246) opens, by method and path template: nothing else.
# The login can submit requests and read its own state; it cannot write anything else and it
# never renews itself. `{request_id}` is an owner request (`or_...`, a later slice). The boot
# validator (`assert_pairing_routes`) holds this table and the routes that use `require_pairing`
# equal.
@cache
def pairing_routes() -> tuple[tuple[str, str], ...]:
    """CL-592.1: joined from the router files' `ACCESS["pairing"]`."""
    from crewhub_loops.api.declare import access_tables

    return access_tables()["pairing"]


# What each placeholder of a pairing route template may be (one table, as for the host routes).
PAIRING_ROUTE_PARAMS: dict[str, str] = {
    "request_id": rf"or_[{CROCKFORD}]{{{ID_LEN}}}",
    "slug": PROJECT_SLUG_RE.pattern.strip("^$"),
}


@cache
def _pairing_route_res() -> tuple[tuple[str, re.Pattern[str]], ...]:
    return tuple(
        (method, re.compile(_route_re(template, PAIRING_ROUTE_PARAMS)))
        for method, template in pairing_routes()
    )


def pairing_request_allowed(scope: Scope, request: Request) -> bool:
    """Exactly an allowlisted method and path: the raw and the decoded path equal (no escaped
    character), no trailing slash, no other case. A query string is fine (a read may carry one)."""
    path = scope.get("path", "")
    raw = scope.get("raw_path")
    if not isinstance(raw, bytes) or raw != path.encode():
        return False
    return any(
        method == request.method and pattern.fullmatch(path) is not None
        for method, pattern in _pairing_route_res()
    )


def _authorization_values(scope: Scope) -> list[str]:
    return [v.decode("latin-1") for k, v in scope["headers"] if k.lower() == b"authorization"]


def _json_error(status: int, code: str, message: str) -> tuple[list[tuple[bytes, bytes]], bytes]:
    body = json.dumps({"error": {"code": code, "message": message, "detail": None}}).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        (b"cache-control", b"private, no-store"),
    ]
    return headers, body


def host_of(header: str | None) -> str | None:
    """The host part of a `Host` header: port stripped, lower-cased, `[::1]:8000` handled."""
    if not header:
        return None
    value = header.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[: end + 1] if end != -1 else None
    return value.rsplit(":", 1)[0] if ":" in value else value


class HostOriginGuard:
    """Host must be allowlisted; an Origin, if present, must be too (also with Bearer, also on
    the socket). Absent Origin is fine HERE (curl, agents, same-origin GETs); a person's SESSION
    write without one is refused later, by `AuthGuard`, once the principal is known (CL-642).

    CL-347 (desktop app only): a request that came in on the SHARING PORT (`scope["server"]` is the
    local address of the listening socket: the server sets it, the client cannot) is judged by other
    rules and only by those. The Host must be the one Tailscale name the owner allowed (`shared`:
    None while nothing is shared or setup is open), an Origin only `https://<that name>`, and the
    proof and setup routes do not exist there (404). The static lists never apply on that port and
    the shared name is never accepted on any other: Serve passes the client's Host through,
    so a Host
    can say anything, but not which socket it arrived on."""

    def __init__(
        self,
        app: ASGIApp,
        hosts: Iterable[str],
        origins: Iterable[str],
        sharing_port: Callable[[Scope], int | None] | None = None,
        shared: Callable[[Scope], str | None] | None = None,
        world_origin: str = "",
        closed_on_sharing: Callable[[str], bool] | None = None,
    ) -> None:
        self.app = app
        # CL-536 slice 6 (service profile): the table of `service_profile.py` says which paths
        # the sharing listener closes (404); None = the desktop app's list below
        self.closed_on_sharing = closed_on_sharing
        self.hosts = frozenset(h.strip().lower() for h in hosts)
        self.origins = frozenset(normalise_origin(o) for o in origins)  # CL-677: the settings' own
        self.world_origin = world_origin.strip().rstrip("/")
        self.sharing_port = sharing_port
        self.shared = shared

    async def _refuse(self, scope: Scope, send: Send, status: int, code: str, message: str) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        out_headers, body = _json_error(status, code, message)
        await send({"type": "http.response.start", "status": status, "headers": out_headers})
        await send({"type": "http.response.body", "body": body})

    async def _world(
        self, scope: Scope, receive: Receive, send: Send, headers: dict[str, str], origin: str
    ) -> None:
        """CL-494 step 4: a request from CrewHub World's own origin. Only `GET` on `WORLD_ROUTES`,
        never with an `Authorization` header (a key never travels from a page), and on the events
        route only the chat events. Anything else is today's 403 with NO `Access-Control-*`
        header. What passes carries the three headers of a credentialed read on its answer (a 401
        included, so the page can say "sign in"), and the routes read it as "the person's own
        conversation" (`request.state.world_origin`)."""
        # the RAW path (as sent, query cut off): any percent-encoding is refused, so `%2F`, `%2e`
        # and the like can never read as a route that the decoded path would match
        raw = scope.get("raw_path")
        path = raw.split(b"?", 1)[0].decode("latin-1") if raw is not None else "\0"
        refused = (
            scope["type"] != "http"
            or scope["method"] != "GET"
            or "authorization" in headers
            or "%" in path
            or path != scope.get("path")
            or not any(route.fullmatch(path) for route in WORLD_ROUTES)
        )
        if not refused and path == "/api/events":
            query = world_events_query(scope.get("query_string", b""))
            if query is None:
                refused = True
            else:
                scope["query_string"] = query
        if refused:
            # CL-642 step 1: a session write from the world's origin is refused here: counted here
            observe_unknown(scope, headers, SESSION_COOKIE)
            await self._refuse(scope, send, 403, "origin_forbidden", "Origin not allowed")
            return
        scope.setdefault("state", {})["world_origin"] = True

        async def send_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = {
                    **message,
                    "headers": [
                        *message["headers"],
                        (b"access-control-allow-origin", origin.encode("latin-1")),
                        (b"access-control-allow-credentials", b"true"),
                    ],
                }
            await send(message)

        await self.app(scope, receive, send_cors)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        host = host_of(headers.get("host"))
        origin = headers["origin"].rstrip("/") if "origin" in headers else None
        server = scope.get("server")
        shared_port = self.sharing_port(scope) if self.sharing_port else None
        if shared_port is not None and server and server[1] == shared_port:
            name = await anyio.to_thread.run_sync(self.shared, scope) if self.shared else None
            if name is None or host != name:
                await self._refuse(scope, send, 403, "origin_forbidden", "Host not allowed")
                return
            if origin is not None and origin != f"https://{name}":
                observe_unknown(scope, headers, SESSION_COOKIE)  # CL-642 step 1
                await self._refuse(scope, send, 403, "origin_forbidden", "Origin not allowed")
                return
            normal = "/" + scope.get("path", "").lstrip("/").lower()
            if self.closed_on_sharing is not None:
                if self.closed_on_sharing(normal):
                    await self._refuse(scope, send, 404, *service_profile.NOT_FOUND)
                    return
                await self.app(scope, receive, send)
                return
            if (
                normal == "/api/desktop/assistant"
                or normal.startswith("/api/desktop/assistant/")
                or normal == "/api/desktop/trust-terminal"
                or normal == "/api/desktop/claude-install"
                or normal.startswith("/api/desktop/claude-install/")
                or normal == "/api/desktop/lead"
                or normal == "/api/desktop/lead/plan"
            ):
                # CL-350: the app's own start and its trust step are loopback only: on the sharing
                # port they are not there
                await self._refuse(scope, send, 404, "not_desktop", "This is not the desktop app")
                return
            if (
                normal == "/api/desktop/proof"
                or normal == "/api/setup"
                or normal.startswith("/api/setup/")
            ):
                await self._refuse(scope, send, 404, "not_found", "No such route")
                return
            await self.app(scope, receive, send)
            return
        raw_origin = headers.get("origin")  # byte for byte: no trimming, no normalising
        if self.world_origin and raw_origin == self.world_origin and host in self.hosts:
            await self._world(scope, receive, send, headers, raw_origin)
            return
        message = None
        if host not in self.hosts:
            message = "Host not allowed"
        elif origin is not None and origin not in self.origins:
            message = "Origin not allowed"
            # CL-642 step 1: counted and logged; refused as before
            observe_unknown(scope, headers, SESSION_COOKIE)
        if message is None:
            await self.app(scope, receive, send)
            return
        await self._refuse(scope, send, 403, "origin_forbidden", message)


# CL-494 step 4: what CrewHub World's page may call through its own origin (`CHL_WORLD_ORIGIN`):
# four GET routes, exact paths, nothing else.
_AGENT_NAME = PRINCIPAL_ID_RE.pattern.removeprefix("^").removesuffix("$")
WORLD_ROUTES = (
    re.compile(r"/api/dm/threads"),
    # {agent}: an agent's name, the server's one rule (CL-646), not a copy of it
    re.compile(rf"/api/dm/threads/{_AGENT_NAME}/messages"),
    re.compile(r"/api/dm/messages/[A-Za-z0-9_-]{1,64}"),
    re.compile(r"/api/events"),
)
WORLD_EVENT_TYPES = ("dm.created", "dm.answered")
WORLD_EVENTS_LIMIT = 50


def world_events_query(query: bytes) -> bytes | None:
    """The query of `/api/events` through the world origin: the types FORCED to the two chat
    events (none given = both; a subset is fine; any other type = None, refused) and the page
    size at most 50. The rest only narrows (`after`, `cursor`, `for`, `project`, `ticket`)."""
    pairs = parse_qsl(query.decode("latin-1"), keep_blank_values=True)
    wanted = [
        name.strip()
        for key, value in pairs
        if key == "types"
        for name in value.split(",")
        if name.strip()
    ]
    if any(name not in WORLD_EVENT_TYPES for name in wanted):
        return None
    limit = WORLD_EVENTS_LIMIT
    for key, value in pairs:
        if key == "limit" and value.isascii() and value.isdigit() and len(value) <= 4:
            limit = min(int(value), WORLD_EVENTS_LIMIT) or WORLD_EVENTS_LIMIT
    kept = [(k, v) for k, v in pairs if k not in ("types", "limit")]
    kept += [("types", ",".join(wanted or WORLD_EVENT_TYPES)), ("limit", str(limit))]
    return urlencode(kept).encode("latin-1")


class ReaderReadLog:
    """CL-313: one log row per request of a READER key (`domain/reader_log.py`), whatever the answer
    (the 403s, the 404s and the 429 of its limit too). It wraps `AuthGuard`, so it also sees the
    refusals that guard sends; `deps` leaves `request.state.reader_log` (who) and
    `reader_project` (the member project's slug) in the scope's state. Nothing else of the
    request is read: no query, no ref, no body."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not is_api_path(scope["path"]):
            await self.app(scope, receive, send)
            return
        status = {"code": 500}

        async def send_seen(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_seen)
        finally:
            state = scope.get("state") or {}
            who = state.get("reader_log")
            if who is not None and not state.get("reader_paced"):  # past the pace: no row
                route = getattr(scope.get("route"), "path", None) or "-"
                db = scope["app"].state.chl.db
                reader_log.record(  # in memory, here: no thread, so the stop cannot miss it
                    db,
                    agent_id=who[0],
                    fingerprint=who[1],
                    method=scope["method"],
                    route=route,
                    project=state.get("reader_project"),
                    status=status["code"],
                    aggregate=who[2],
                )
                if not who[2]:  # a viewer's counts are written once a minute
                    try:
                        await db.workers.run_sync(reader_log.flush, db)
                    except WorkersClosedError:
                        reader_log.warn_unflushed()


class NoStore:
    """No-store on every `/api` response, errors included; with CHL_WORLD_ORIGIN set also
    `Vary: Origin` on every one (off: no header is added, the answers are as they were)."""

    def __init__(self, app: ASGIApp, vary_origin: bool = False) -> None:
        self.app = app
        self.vary_origin = vary_origin

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not is_api_path(scope["path"]):
            await self.app(scope, receive, send)
            return

        async def send_no_store(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message["headers"] if k.lower() != b"cache-control"]
                headers.append((b"cache-control", b"private, no-store"))
                if self.vary_origin:
                    # `Vary: Origin` on EVERY /api answer, also without an Origin, so no cache
                    # serves one origin's CORS headers to another (the route's own Vary is kept)
                    kept = [v for k, v in headers if k.lower() == b"vary"]
                    values = [t.strip() for v in kept for t in v.decode("latin-1").split(",")]
                    values = [t for t in values if t]
                    headers = [(k, v) for k, v in headers if k.lower() != b"vary"]
                    if "origin" not in (t.lower() for t in values):
                        values.append("Origin")
                    headers.append((b"vary", ", ".join(values).encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_no_store)


def is_api_path(path: str) -> bool:
    """Whether `path` is (or could be read as) an `/api` path: case and leading slashes do not
    matter, so `/API/events` and `//api/events` are guarded like `/api/events`."""
    normal = "/" + path.lstrip("/").lower()
    return normal == "/api" or normal.startswith("/api/")


class AuthGuard:
    """Default-deny for `/api` (see the module docstring).

    Test seam: when `app.dependency_overrides` replaces `current_principal` (the tests' `act_as`),
    the guard steps aside and the overridden dependency decides; nothing in production sets it.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        # A terminal LOGIN (`chp_`) opens `pairing_routes()` and nothing else, on EVERY path, method
        # and kind of request: public routes, host routes, the event stream, a websocket, a path
        # that is no API at all. Checked FIRST, before any shortcut below, whether the token is
        # valid, expired or garbage (CL-246, the outside review round 2, Q2).
        authorizations = _authorization_values(scope)
        if len(authorizations) > 1 and (
            is_api_path(path) or any(looks_like_pairing_credential(a) for a in authorizations)
        ):
            # two Authorization headers would be read one way by this guard and another by the
            # resolver: refused, whatever they say (the one shared parser is
            # `looks_like_pairing_credential`, used here and in the resolver)
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            await _send_error(
                send, ApiError("ambiguous_auth", "Send one Authorization header", status=400)
            )
            return
        if any(looks_like_pairing_credential(a) for a in authorizations):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            if not pairing_request_allowed(scope, Request(scope)):
                await _send_error(
                    send,
                    ApiError(
                        "pairing_not_allowed",
                        "A terminal login opens its own routes only",
                        status=403,
                    ),
                )
                return
        # A host key is the report route or nothing, on EVERY path (a non-API one and a 404 too)
        if not is_api_path(path) and not (
            scope["type"] == "http" and _is_host_bearer(Request(scope))
        ):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":  # the API has none
            await send({"type": "websocket.close", "code": 1008})
            return
        if current_principal in scope["app"].dependency_overrides:
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        public = (request.method, path) in public_routes()
        limited = (
            await anyio.to_thread.run_sync(limited_bearer, request)
            if public and "authorization" in request.headers
            else None
        )
        if limited is not None:
            # The builder key and a reader key read an exact table of routes (`auth/builder.py`) and
            # write nothing: a public handler never asks who is calling (`/api/health` runs a
            # notifier that can write), so it is refused here, before any handler (CL-120, the
            # outside review, round 2). A READER key is paced and logged on these too (CL-313, the
            # outside review r1): the 403 is a request of the key like any other, and past the pace
            # it is the 429.
            try:
                if limited.reader or limited.viewer:
                    service = auth_service(request)
                    if service is not None:
                        pace_reader(request, service, limited)
            except ApiError as paced:
                await _send_error(send, paced)
                return
            await _send_error(
                send,
                ApiError(
                    "forbidden",
                    "This key looks and never writes"
                    if limited.viewer
                    else "This key reads tickets, comments and attachments only",
                ),
            )
            return
        if (
            public
            and "authorization" in request.headers
            and await anyio.to_thread.run_sync(is_gate_sync_bearer, request)
        ):
            # The gate-sync key (CL-156) reads two numbers and nothing else: no public handler
            # takes it either.
            await _send_error(
                send,
                ApiError("forbidden", "The gate-sync key reads the two gate-slot numbers only"),
            )
            return
        if (
            public
            and "authorization" in request.headers
            and await anyio.to_thread.run_sync(is_probe_bearer, request)
        ):
            # Every other probe key (the team probe, the lane watch, an unlisted probe agent,
            # CL-295): a public route answers it as an ANONYMOUS caller, never as the principal
            # it would resolve to. Of the four public routes only `GET /api/health` ever looks
            # at who is calling (the watchdog details, the principal); login and the two setup
            # routes never resolve credentials (`never_resolved_paths()`; `/api/setup/status` is
            # `{needsSetup}`, anonymous information). No probe script reads the signed-in
            # health: `team-probe.sh/.py` and `lane-watch` never call it, the doctor and
            # `healthcheck.py` send no key, the smoke reads it with the lead's key.
            await self.app(scope, receive, send)
            return
        # A `chh_` bearer is a host key: the allowlisted route or nothing (403; invalid: 401),
        # whatever route it is sent to. The only public route that answers it is health, as an
        # anonymous caller. So it never takes the public shortcut below.
        host_bearer = _is_host_bearer(request) and path != "/api/health"
        if (
            public
            and not host_bearer
            and (path in never_resolved_paths() or not _has_credentials(request))
        ):
            await self.app(scope, receive, send)
            return
        try:
            # Resolving an existing session or key can refresh its last-use timestamp.
            # Before lifespan startup there is no database and the resolver denies access.
            state = getattr(request.app.state, "chl", None)
            db = state.db if state is not None else None
            run = anyio.to_thread.run_sync if db is None else db.workers.run_sync
            principal = await run(resolve_principal, request)
            if principal.kind == "host":
                if "cookie" in request.headers:  # a host key never comes with a cookie, of any name
                    await _send_error(
                        send,
                        ApiError("ambiguous_auth", "Send either a session cookie or an API key"),
                    )
                    return  # health included: not the anonymous answer
                if public and path == "/api/health":  # answered as an anonymous caller
                    await self.app(scope, receive, send)
                    return
                if not host_request_allowed(scope, request, principal.id):
                    raise ApiError(
                        "host_not_allowed", "A host key opens its own report route only", status=403
                    )
            request.state.principal = principal
        except WorkersClosedError:
            await _send_error(send, ApiError("internal_error", "Server is stopping", status=503))
            return
        except ApiError as exc:
            # public routes with bad credentials: an anonymous caller, except a host key that came
            # with a cookie (health too): that is 400
            host_with_cookie = exc.code == "ambiguous_auth" and _is_host_bearer(request)
            if public and not host_bearer and not host_with_cookie:
                await self.app(scope, receive, send)
                return
            await _send_error(send, exc)
            return
        # CL-642 step 1: a session write without an Origin is counted and logged (kept for a week
        # after step 2, so the line is written for the refusal below too: counted FIRST)
        observe_absent(scope, principal.via)
        # CL-642 step 2: and refused. A write (POST, PUT, PATCH, DELETE) of a person's SESSION
        # cookie must carry an Origin; a PRESENT one reached this guard only because
        # `HostOriginGuard` found it trusted. Every key, a host key and a terminal login have
        # `via == "key"` and are never touched; a read is never touched.
        if session_write_without_origin(scope, principal.via):
            # the same answer as `session_needs_origin` (auth/deps.py) and the web's own refusal
            await _send_error(
                send, ApiError("origin_required", "This must come from the web app", status=403)
            )
            return
        # CL-853 S3 (§2.5): a RESTRICTED person (read with the user row on THIS request, uncached)
        # reaches `restricted_routes()` and nothing else, by exact method and route template:
        # an authenticated route and an optional-caller public route alike. Refused here, before
        # any route runs; `current_principal` is the second lock.
        if principal.restricted:
            refusal = restricted_refusal(scope)
            if refusal is not None:
                await _send_error(send, refusal)
                return
        if request.method in SAFE_METHODS or db is None:
            await self.app(scope, receive, send)
            return
        cookie = request.cookies.get(SESSION_COOKIE)

        def route() -> tuple[str, str] | None:
            found = matched_route(scope)
            return None if found is None else (request.method, found[0])

        asker = still.Still(principal, token_hash(cookie) if cookie else None, db, route)

        async def answered(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                asker.goes_on = True  # what follows the answer is the server's own work

        token = still_holds.set(asker)
        try:
            await self.app(scope, receive, answered)
        finally:
            still_holds.reset(token)


def matched_route(scope: Scope) -> tuple[str, bool, bool] | None:
    """The route this request reaches, as FastAPI would match it (the first in mount order):
    `(template, the method matches, the template has a path parameter)`; a path that only another
    method matches gives its first route with `False`; no route at all is `None`."""
    from starlette.routing import Match

    partial: tuple[str, bool, bool] | None = None
    for route in iter_api_routes(scope["app"]):
        match, child = route.matches(scope)
        if match is Match.FULL:
            return route.path, True, bool(child.get("path_params"))
        if match is Match.PARTIAL and partial is None:
            partial = (route.path, False, bool(child.get("path_params")))
    return partial


def restricted_refusal(scope: Scope) -> ApiError | None:
    """CL-853 S3 (§2.5): None when a restricted person may make this request (its exact method and
    template are in `restricted_routes()`); else the refusal. A route that names an object (a
    path parameter) and a path that is no route answer 404, as if the object did not exist;
    every other route 403."""
    found = matched_route(scope)
    if found is not None:
        template, method_matches, names_object = found
        if method_matches and (scope.get("method"), template) in restricted_routes():
            return None
        if not names_object:
            return ApiError("forbidden", RESTRICTED_REFUSAL, status=403)
    return ApiError("not_found", "Not found", status=404)


async def _send_error(send: Send, exc: ApiError) -> None:
    headers = [(k.lower().encode(), v.encode()) for k, v in (exc.headers or {}).items()]
    body = json.dumps(
        {"error": {"code": exc.code, "message": exc.message, "detail": exc.detail}}
    ).encode()
    headers += [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
    ]
    await send({"type": "http.response.start", "status": exc.status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def _is_host_bearer(request: Request) -> bool:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return scheme.lower() == "bearer" and token.startswith(HOST_KEY_PREFIX)


def _has_credentials(request: Request) -> bool:
    return "authorization" in request.headers or bool(request.cookies)


def sharing_port_of_scope(scope: Scope) -> int | None:
    """CL-347: the sharing port of the desktop app (None on a server, or before the lifespan
    started)."""
    state = getattr(scope["app"].state, "chl", None)
    if state is None or not desktop_sharing.available(state.settings):
        return None
    return desktop_sharing.port_for(state.settings.port)


def shared_host_of_scope(scope: Scope) -> str | None:
    """CL-347: the Tailscale name in force right now (None: none, or setup is open)."""
    state = getattr(scope["app"].state, "chl", None)
    if state is None:
        return None
    return desktop_sharing.effective(state.db)


class ServiceRouteGate:
    """CL-536 slice 6 (service profile only): the `/api/desktop/*` routes are exactly the table of
    `service_profile.py`. A row that is absent, or that exists on macOS only, or a path that is in
    no row, answers its fixed 404 BEFORE any sign-in is asked (so a caller learns nothing from the
    order of refusals); a kept row goes on to the guard and the handler."""

    def __init__(self, app: ASGIApp, platform: str) -> None:
        self.app = app
        self.platform = platform

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        refusal = service_profile.decide(
            scope.get("path", ""), scope.get("method", "GET"), self.platform
        )
        if refusal is None:
            await self.app(scope, receive, send)
            return
        status, code, message = refusal
        out_headers, body = _json_error(status, code, message)
        await send({"type": "http.response.start", "status": status, "headers": out_headers})
        await send({"type": "http.response.body", "body": body})


def install_security(app: FastAPI, settings: Settings) -> None:
    """Add the middlewares (outermost first: no-store, host/Origin, auth). Call once, in
    `create_app`, before the app starts."""
    app.add_middleware(AuthGuard)
    if settings.service_profile:
        app.add_middleware(ServiceRouteGate, platform=sys.platform)
    app.add_middleware(ReaderReadLog)  # wraps the auth guard: its 403 and 429 are logged too
    app.add_middleware(
        HostOriginGuard,
        hosts=settings.allowed_hosts,
        origins=settings.allowed_origins,
        # CL-347: the desktop app only (a server has no sharing port)
        sharing_port=sharing_port_of_scope if desktop_sharing.available(settings) else None,
        shared=shared_host_of_scope if desktop_sharing.available(settings) else None,
        world_origin=settings.world_origin,
        closed_on_sharing=service_profile.closed_on_sharing if settings.service_profile else None,
    )
    app.add_middleware(NoStore, vary_origin=bool(settings.world_origin))


def _depends_on(dependant: Dependant, target: object) -> bool:
    return dependant.call is target or any(
        _depends_on(sub, target) for sub in dependant.dependencies
    )


def _walk(routes: Iterable[BaseRoute]) -> Iterator[APIRoute]:
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        else:
            # `include_router` mounts a router as one entry (newer FastAPI): look inside it.
            # Routers declare their full `/api/...` paths (convention of `api/routers/*`).
            inner = getattr(getattr(route, "original_router", None), "routes", None)
            if inner is not None:
                yield from _walk(inner)


def under_api(path: str) -> bool:
    """The ONE predicate for "a route the boot checks read" (`iter_api_routes`, and CL-615's
    refusal of a route outside it)."""
    return path.startswith("/api")


def iter_api_routes(app: FastAPI) -> Iterator[APIRoute]:
    """Every mounted `/api` route, however it was included."""
    return (r for r in _walk(app.routes) if under_api(r.path))


def unguarded_routes(app: FastAPI) -> list[tuple[str, str]]:
    """`/api` routes that neither are public nor depend on `current_principal`."""
    missing: list[tuple[str, str]] = []
    for route in iter_api_routes(app):
        for method in sorted(route.methods or ()):
            if (method, route.path) in public_routes():
                continue
            if (
                not _depends_on(route.dependant, current_principal)
                and not _depends_on(route.dependant, require_host)
                and not _depends_on(route.dependant, require_pairing)
                and not _depends_on(route.dependant, require_owner_or_login)
                and not _depends_on(route.dependant, require_owner_session)
                and not _depends_on(route.dependant, require_reader_or_login)
            ):
                missing.append((method, route.path))
    return missing


def assert_plain_inclusions(app: FastAPI) -> None:
    """CL-610.19: every boot check below reads the routes through `_walk`, which looks INSIDE an
    included router at its original routes. What an inclusion ADDS is not on those objects: a
    `prefix=` moves the routes to a path the checks never see, and `dependencies=` (of the
    `include_router(...)` call, or of the app or a parent router) adds a guard they never see. So
    the checks would judge routes that are not the ones a request meets. Nothing uses either
    today; until `_walk` reads the effective routes, an inclusion that is not plain stops the
    START. A router's OWN prefix and dependencies (`APIRouter(prefix=..., dependencies=...)`) are
    on its routes and are fine. An inclusion in a shape this code does not know stops it too, and
    so does EVERY mount and host route (`app.mount(...)`, `Host(...)`), with NO exception: `_walk`
    does not look inside a mount, so routes behind it (also behind a middleware that wraps the
    mounted app, also in something that only claims to be static files) would be judged by no
    check at all. Today's app mounts nothing. A real need for a mount (static files, say) is a
    DELIBERATE change of this check, reviewed as one, not a case it lets through.
    The limit, said plainly: this runs ONCE at the start (in `create_app`, and again after the
    plugins are set up). It does not see a route that is added or changed afterwards (a router's
    own lifespan appending a mount, for example)."""
    from starlette.routing import Host, Mount

    problems: list[str] = []

    def walk(routes: Iterable[BaseRoute]) -> None:
        for route in routes:
            # a MOUNT or a HOST: whatever is behind it (an application, a router, static
            # files, any of them wrapped in a middleware, any ASGI callable) is a plain
            # Starlette entry that `_walk` does not open, so no boot check sees its routes.
            # EVERY one is refused, with no exception, and the TYPE is looked at FIRST: nothing
            # the route carries (an `original_router` of its own, say) is read before that.
            if isinstance(route, (Mount, Host)):
                where = getattr(route, "path", "") or getattr(route, "host", "?")
                problems.append(f"{type(route).__name__} at {where!r} (nothing may be mounted)")
                continue
            router = getattr(route, "original_router", None)
            if router is None:
                continue
            first = next((r.path for r in router.routes if isinstance(r, APIRoute)), "(no route)")
            context = getattr(route, "include_context", None)
            if context is None or not hasattr(context, "prefix"):
                problems.append(f"the router of {first} is included in a way that is not known")
            else:
                if context.prefix:
                    problems.append(
                        f"the router of {first} is included with prefix {context.prefix!r}"
                    )
                if context.dependencies:
                    problems.append(
                        f"the router of {first} is included with {len(context.dependencies)}"
                        " added dependencies"
                    )
            walk(router.routes)  # a router included inside a router

    walk(app.routes)
    if problems:
        raise RuntimeError(
            "include_router with prefix= or dependencies=, or a mount (the boot checks do not"
            " see those): " + "; ".join(problems)
        )


def assert_routes_guarded(app: FastAPI) -> None:
    """Default-deny at boot: raise when an `/api` route forgot its auth dependency."""
    missing = unguarded_routes(app)
    if missing:
        raise RuntimeError(f"routes without an auth dependency: {missing}")


# The routes only the OPERATOR AGENT may call (CL-128: the machine's side of a Deploy request:
# claim, report). A person, even an
# admin, is refused on these; the owner's press and read routes are not here. Same boot check as
# the others'.
@cache
def deploy_operator_routes() -> frozenset[tuple[str, str]]:
    """CL-592.1: joined from the router files' `ACCESS["deploy_operator"]`."""
    from crewhub_loops.api.declare import access_tables

    return frozenset(access_tables()["deploy_operator"])


def assert_deploy_operator_routes(app: FastAPI) -> None:
    """The deploy-operator table and the routes that depend on `require_deploy_operator` are the
    same set."""
    from crewhub_loops.auth.deps import require_deploy_operator

    marked = {
        (method, route.path)
        for route in iter_api_routes(app)
        if _depends_on(route.dependant, require_deploy_operator)
        for method in route.methods or ()
    }
    allowed = deploy_operator_routes()
    if marked != set(allowed):
        raise RuntimeError(
            "deploy operator routes differ from the allowlist: only in routes"
            f" {sorted(marked - allowed)}, only in the allowlist"
            f" {sorted(allowed - marked)}"
        )


# The builder key's only writes (S5c, the coordinator's edge 1): a new one is a decision, not an
# accident.
_BUILDER_RUN_WRITES = frozenset(
    {
        ("POST", "/api/scheduled-runs/{run_id}/start"),
        ("POST", "/api/scheduled-runs/{run_id}/finish"),
    }
)


def assert_builder_routes(app: FastAPI) -> None:
    """The builder key's table (CL-120) is a set of mounted GET routes, and only reads: a listed
    route that is gone or turned into a write is a boot failure. (What the key may NOT reach needs
    no list: `current_principal` refuses everything outside the table.)"""
    from crewhub_loops.auth.builder import builder_read_routes, builder_run_routes

    mounted = {
        (method, route.path) for route in iter_api_routes(app) for method in route.methods or ()
    }
    reads, runs = builder_read_routes(), builder_run_routes()
    missing = sorted(set(reads) - mounted)
    writes = sorted(key for key in reads if key[0] != "GET")
    # CL-497 S5c: exactly the two run routes are the key's only writes, and they must be mounted
    run_missing = sorted(set(runs) - mounted)
    run_extra = sorted(set(runs) - _BUILDER_RUN_WRITES)
    if missing or writes or run_missing or run_extra:
        raise RuntimeError(
            f"builder routes: not mounted {missing + run_missing}, not reads {writes},"
            f" unexpected writes {run_extra}"
        )


def assert_reader_routes(app: FastAPI) -> None:
    """The reader key's table (CL-313) is a set of mounted GET routes, only reads, and never one of
    the things a bot must not reach (the attachment bytes, direct messages, people, agents and their
    keys, events, owner requests, ...). A listed route that is gone, turned into a write, or a
    never-route is a boot failure."""
    from crewhub_loops.auth.builder import (
        ATTACHMENT_ROUTE,
        READER_NEVER_PREFIXES,
        reader_read_routes,
    )

    mounted = {
        (method, route.path) for route in iter_api_routes(app) for method in route.methods or ()
    }
    table = reader_read_routes()
    missing = sorted(set(table) - mounted)
    writes = sorted(key for key in table if key[0] != "GET")
    never = sorted(
        key for key in table if key == ATTACHMENT_ROUTE or key[1].startswith(READER_NEVER_PREFIXES)
    )
    if missing or writes or never:
        raise RuntimeError(
            f"reader routes: not mounted {missing}, not reads {writes}, never {never}"
        )


def assert_viewer_routes(app: FastAPI) -> None:
    """The viewer key's table (L1) is a set of mounted GET routes, only reads, and never one of the
    things a page must not reach (the attachment bytes, direct messages, people, an agent's keys
    and reads, deliveries, lanes, hosts, ...). A listed route that is gone, turned into a write, or
    a never-route is a boot failure."""
    from crewhub_loops.auth.builder import (
        ATTACHMENT_ROUTE,
        VIEWER_NEVER_PREFIXES,
        viewer_read_routes,
    )

    mounted = {
        (method, route.path) for route in iter_api_routes(app) for method in route.methods or ()
    }
    table = viewer_read_routes()
    missing = sorted(set(table) - mounted)
    writes = sorted(key for key in table if key[0] != "GET")
    never = sorted(
        key for key in table if key == ATTACHMENT_ROUTE or key[1].startswith(VIEWER_NEVER_PREFIXES)
    )
    if missing or writes or never:
        raise RuntimeError(
            f"viewer routes: not mounted {missing}, not reads {writes}, never {never}"
        )


def assert_gate_sync_routes(app: FastAPI) -> None:
    """The gate-sync key's table (CL-156) is a set of mounted GET routes, and only reads: a
    listed route that is gone or turned into a write is a boot failure. (What the key may NOT
    reach needs no list: `current_principal` refuses everything outside the table.)"""
    from crewhub_loops.auth.gate_sync import gate_sync_read_routes

    mounted = {
        (method, route.path) for route in iter_api_routes(app) for method in route.methods or ()
    }
    table = gate_sync_read_routes()
    missing = sorted(set(table) - mounted)
    writes = sorted(key for key in table if key[0] != "GET")
    if missing or writes:
        raise RuntimeError(f"gate-sync routes: not mounted {missing}, not reads {writes}")


def assert_probe_routes(app: FastAPI) -> None:
    """The probe keys' read table (CL-295) is a set of mounted GET routes, and only reads: a listed
    route that is gone or turned into a write is a boot failure, so a renamed route cannot leave
    the table without anyone noticing."""
    from crewhub_loops.auth.probe import all_probe_reads

    mounted = {
        (method, route.path) for route in iter_api_routes(app) for method in route.methods or ()
    }
    listed = all_probe_reads()
    missing = sorted(listed - mounted)
    writes = sorted(key for key in listed if key[0] != "GET")
    if missing or writes:
        raise RuntimeError(f"probe routes: not mounted {missing}, not reads {writes}")


def assert_lane_watch_write() -> None:
    """CL-610.6: the one declaration whose VALUE fails open. `scoped_principal` holds the lane-watch
    key (role `probe`) to its own write only `if principal.id == lane_watch_write()[0]`: a mistyped
    identity in `ACCESS["lane_watch_write"]` makes that test never true, and the key may then write
    the team-snapshot routes of `probe_writes()` too. And `lane_watch_write()` unpacks exactly one
    entry: none or two would be a `ValueError` on the first request of ANY agent key, not at the
    start. Both are a boot failure here: exactly one entry, and its identity is the lane watch's
    (the two constants that name it, which must agree)."""
    from crewhub_loops.api.declare import access_tables
    from crewhub_loops.auth.probe import LANE_WATCH_AGENT
    from crewhub_loops.domain import lanes

    entries = access_tables()["lane_watch_write"]
    if len(entries) != 1:
        raise RuntimeError(
            f"lane-watch write: exactly one route must be declared, found {sorted(entries)}"
        )
    identity = entries[0][2]
    if identity != LANE_WATCH_AGENT or identity != lanes.LANE_WATCH_AGENT:
        raise RuntimeError(
            f"lane-watch write: the declared identity {identity!r} is not the lane watch's"
            f" ({LANE_WATCH_AGENT!r} in auth/probe.py, {lanes.LANE_WATCH_AGENT!r} in"
            " domain/lanes.py)"
        )


def assert_host_routes(app: FastAPI) -> None:
    """The host allowlist and the routes that accept a host are the same set (CL-43 O3a): every
    `host_routes()` entry is a mounted route that depends on `require_host`, and no other route
    does.
    A route outside the table that accepted a host would be reachable by nothing (the guard refuses
    it first); this makes the mistake a boot failure instead of a latent hole."""
    marked = {
        (method, route.path)
        for route in iter_api_routes(app)
        if _depends_on(route.dependant, require_host)
        for method in route.methods or ()
    }
    wanted = set(host_routes())
    if marked != wanted:
        raise RuntimeError(
            f"host routes differ from the allowlist: only in routes {sorted(marked - wanted)},"
            f" only in the allowlist {sorted(wanted - marked)}"
        )


def special_guard_problems(app: FastAPI) -> list[str]:
    """Routes of THIS app that depend on a guard only the core's allowlisted routes may use (a
    host key, the deploy operator, a pairing or login). The allowlist checks above compare whole
    sets and so run at the end of the start; a plugin's own router is judged with this, before
    anything of it is migrated or mounted: no plugin route is on those lists, so any such
    dependency on it is a refusal."""
    from crewhub_loops.auth.deps import require_deploy_operator

    special = (
        require_host,
        require_deploy_operator,
        require_pairing,
        require_owner_or_login,
        require_reader_or_login,
        require_owner_terminal_login,
    )
    return [
        f"{method} {route.path}"
        for route in iter_api_routes(app)
        if any(_depends_on(route.dependant, guard) for guard in special)
        for method in sorted(route.methods or ())
    ]


def assert_pairing_routes(app: FastAPI) -> None:
    """The login allowlist and the routes that accept a login are the same set (CL-246): every
    `pairing_routes()` entry is a mounted route that depends on `require_pairing`, and no other
    route does. A route outside the table would be reachable by nothing (the guard refuses it
    first); this makes the mistake a boot failure instead of a latent hole."""
    marked = {
        (method, route.path)
        for route in iter_api_routes(app)
        if _depends_on(route.dependant, require_pairing)
        or _depends_on(route.dependant, require_owner_or_login)
        or _depends_on(route.dependant, require_reader_or_login)
        or _depends_on(route.dependant, require_owner_terminal_login)
        for method in route.methods or ()
    }
    wanted = set(pairing_routes())
    if marked != wanted:
        raise RuntimeError(
            f"pairing routes differ from the allowlist: only in routes {sorted(marked - wanted)},"
            f" only in the allowlist {sorted(wanted - marked)}"
        )


# CL-606: two patterns of ONE allowlist that can match the same method and path. The joined lists
# are in router-file order, and `host_request_allowed` / `pairing_request_allowed` admit on the
# FIRST match, so such a pair would let the order decide, silently. THREAT MODEL: an honest builder
# who adds a host or pairing route that overlaps another; not code written to get around this.
# THE INVARIANT: the server does not start when two patterns of the same list can match one method
# and path, and it says both in one sentence.
#
# HOW: the check REFUSES what it cannot reason about, and reasons only inside two plain shapes
# (today's 25 templates and 7 table regexes are all of them; round 1 of the review: reasoning about
# arbitrary regex text missed overlaps).
# 1. A template is '/' and segments, each either plain text of [A-Za-z0-9_-] or ONE whole
#    `{name}`: a literal is then a literal (two meet only when EQUAL) and cannot cross a '/'.
# 2. A table regex is, inside an optional `(?P<name>` ... `)` around the whole: a run of plain
#    text (its FIXED PREFIX, may be empty) and one or more classes of plain characters and ranges,
#    each with an optional {n}, {n,m}, * or +; no class may match '/' (asked of `re` itself).
# Inside those shapes: two entries meet when the method and the number of segments are the same and
# every pair of segments meets: two literals when equal; a literal and a placeholder when the
# placeholder's regex fullmatches it; two placeholders when they have the same name or neither
# fixed prefix rules the other out (a placeholder with no prefix, `{slug}`, meets every other
# placeholder: the check can refuse a pair that cannot really match, never miss one).
_SEGMENT = re.compile(r"[A-Za-z0-9_-]+|\{(?P<name>[A-Za-z0-9_]+)\}")
_CLASS = r"\[[A-Za-z0-9_-]+\]"
_TABLE_REGEX = re.compile(
    r"(?:\(\?P<(?P<group>\w+)>)?(?P<prefix>[A-Za-z0-9_-]*)"
    rf"(?P<classes>(?:{_CLASS}(?:\{{\d+(?:,\d+)?\}}|[*+])?)+)(?(group)\))"
)
_SHAPE_WORDS = (
    "an optional (?P<name>...) around plain text of [A-Za-z0-9_-] and one or more classes of"
    " plain characters and ranges, each with an optional {n}, {n,m}, * or +"
)


def _table_problem(params: dict[str, str], table: str) -> str | None:
    for name, regex in params.items():
        shape = _TABLE_REGEX.fullmatch(regex)
        if shape is None:
            return (
                f"{table}[{name!r}] is {regex!r}, not a shape the start can judge: a route"
                f" placeholder's regex is {_SHAPE_WORDS} (CL-606)"
            )
        for cls in re.findall(_CLASS, shape["classes"]):
            if re.fullmatch(cls, "/") is not None:
                return (
                    f"{table}[{name!r}] is {regex!r}: its class {cls} matches '/', and a"
                    " placeholder is one path segment (CL-606)"
                )
    return None


def _prefix(regex: str) -> str:
    """The fixed prefix of a table regex already held to the shape above."""
    return _TABLE_REGEX.fullmatch(regex)["prefix"]  # type: ignore[index]


def _segments_meet(a: str, b: str, params: dict[str, str]) -> bool:
    """Two segments already held to the shape above."""
    name_a, name_b = _SEGMENT.fullmatch(a)["name"], _SEGMENT.fullmatch(b)["name"]  # type: ignore[index]
    if name_a and name_b:
        x, y = _prefix(params[name_a]), _prefix(params[name_b])
        return name_a == name_b or x.startswith(y) or y.startswith(x)
    if name_a or name_b:
        name, literal = (name_a, b) if name_a else (name_b, a)
        return re.fullmatch(params[name], literal) is not None
    return a == b


def route_pattern_problem(
    kind: str, routes: Iterable[tuple[str, str]], params: dict[str, str], table: str
) -> str | None:
    """The one sentence that refuses the start, or None. In this order: a table regex outside its
    shape (or with a class that matches '/'); a template outside its shape, or a placeholder the
    table does not know; the first two entries that can match one request."""
    table_problem = _table_problem(params, table)
    if table_problem is not None:
        return table_problem
    entries = list(routes)
    for method, template in entries:
        first, *segments = template.split("/")
        bad = (
            [template]
            if first or not segments
            else [x for x in segments if _SEGMENT.fullmatch(x) is None]
        )
        if bad:
            return (
                f"{kind} route {method} {template}: the segment {bad[0]!r} is neither plain text"
                " of [A-Za-z0-9_-] nor one whole {placeholder} (a path starts with '/' and has no"
                " empty segment) (CL-606)"
            )
        for x in segments:
            name = _SEGMENT.fullmatch(x)["name"]  # type: ignore[index]
            if name and name not in params:
                return (
                    f"{kind} route {method} {template}: the placeholder {{{name}}} is not in"
                    f" {table}: add its regex there (CL-606)"
                )
    for i, (method_a, template_a) in enumerate(entries):
        for method_b, template_b in entries[i + 1 :]:
            a, b = template_a.split("/")[1:], template_b.split("/")[1:]
            if method_a == method_b and len(a) == len(b):
                if all(_segments_meet(x, y, params) for x, y in zip(a, b, strict=True)):
                    return (
                        f"{kind} routes {method_a} {template_a} and {method_b} {template_b} can"
                        " match the same request, so the list's order would decide who is"
                        " admitted: make the paths differ, or give a placeholder a fixed prefix"
                        f" or a narrower regex in {table} (CL-606)"
                    )
    return None


def assert_route_patterns_apart() -> None:
    """CL-606, at the start: no two patterns of the host list, and no two of the pairing list, can
    match the same method and path (the comment above says how, and why it fails closed)."""
    for kind, routes, params, table in (
        ("host", host_routes(), HOST_ROUTE_PARAMS, "HOST_ROUTE_PARAMS"),
        ("pairing", pairing_routes(), PAIRING_ROUTE_PARAMS, "PAIRING_ROUTE_PARAMS"),
    ):
        problem = route_pattern_problem(kind, routes, params, table)
        if problem is not None:
            raise RuntimeError(problem)


# CL-615: the boot checks read the routes through `_walk` (an `APIRoute`, or the routes of an
# included router); anything else in a route list, and the framework's second routing collection
# (`frontend()`'s low-priority routes), is judged by no check. THREAT MODEL (agreed with the outside
# review): IN: honest route registration through the framework's APIs or a direct insertion into a
# route list, nested routers and plugins included; registration AFTER the checks (an included
# router's lifespan, a startup handler, a later `include_router`); the framework's routing
# collections outside `routes`, namely `frontend()` and `_low_priority_routes`. OUT: replacing a
# route-list object, monkeypatching the framework, editing this checker, disguising a route object;
# mutating compiled route or security state after validation (paths, methods, dependency trees,
# run-time dependency overrides); and the correctness of middleware, exception handlers and other
# code that answers a request itself (the web-file middleware answers without any route entry). This
# is a route-registration check, not a proof that every response passes through FastAPI
# dependencies. THE INVARIANT: every registered inbound route reachable through the application's
# routing collections is covered by the existing boot checks, or the start refuses it; after
# validation, those collections cannot acquire additional entries through the normal registration
# APIs or list mutation. "Covered" means the route reaches the existing checks: the EXACT `APIRoute`
# class (a subclass can answer early in its own `get_route_handler`), on a path `iter_api_routes`
# keeps, or the framework's own included-router entry. Anything else is refused, never reasoned
# about. The prefixed or guarded inclusion stays refused (`assert_plain_inclusions`, #1210): support
# for it remains deferred.
FRAMEWORK_CHANGED = (
    "CL-615: FastAPI routing internals changed; re-read the route check before starting"
)


def _included_router_kind() -> type:
    """FastAPI's own entry for an included router (this FastAPI keeps an inclusion as ONE entry). A
    private name: when it is gone or not a class, the start stops (fail closed)."""
    import fastapi.routing

    kind = getattr(fastapi.routing, "_IncludedRouter", None)
    if not isinstance(kind, type):
        raise RuntimeError(FRAMEWORK_CHANGED)
    return kind


def _routing_collections(router: object) -> tuple[Sequence[BaseRoute], Sequence[BaseRoute]]:
    """A router's two routing collections: `routes`, and the PRIVATE `_low_priority_routes`
    (`frontend()`). Each must be a list, or the tuple this module froze it to; anything else, a
    missing name above all, stops the start: missing is never read as empty."""
    routes = getattr(router, "routes", None)
    low = getattr(router, "_low_priority_routes", None)
    if not isinstance(routes, list | tuple) or not isinstance(low, list | tuple):
        raise RuntimeError(FRAMEWORK_CHANGED)
    return routes, low


def _routers(app: FastAPI) -> list[object]:
    """The application's router and every router included in it, recursively, each once."""
    included = _included_router_kind()
    found: list[object] = []
    seen: set[int] = set()

    def walk(router: object) -> None:
        if id(router) in seen:
            return
        seen.add(id(router))
        found.append(router)
        routes, _low = _routing_collections(router)
        for route in routes:
            if type(route) is included:
                inner = getattr(route, "original_router", None)
                if inner is None:
                    raise RuntimeError(FRAMEWORK_CHANGED)
                walk(inner)

    walk(app.router)
    return found


def route_kind_problems(app: FastAPI) -> list[str]:
    """What the start refuses (CL-615), in route-list order: a route that is not the exact
    `APIRoute` or the framework's included-router entry; an `APIRoute` whose path `iter_api_routes`
    leaves out; a non-empty `frontend()` collection."""
    included = _included_router_kind()
    problems: list[str] = []
    for router in _routers(app):
        routes, low = _routing_collections(router)
        here = "the application" if router is app.router else f"the router of {_first_path(router)}"
        if low:
            problems.append(
                f"{here} serves {len(low)} route group(s) through frontend() (its low-priority"
                " routes), which the boot checks do not see"
            )
        for route in routes:
            if type(route) is included:
                continue
            path = getattr(route, "path", None) or getattr(route, "host", "?")
            if type(route) is APIRoute:
                if not under_api(route.path):  # the predicate `iter_api_routes` uses
                    methods = ",".join(sorted(route.methods or ()))
                    problems.append(
                        f"the route {methods} {route.path} is outside /api: the boot checks omit"
                        " that path"
                    )
                continue
            problems.append(
                f"a route of a kind the boot checks do not judge: {type(route).__name__} at"
                f" {path!r} (only FastAPI's own APIRoute, through the route decorators,"
                " add_api_route or a plain include_router, is served)"
            )
    return problems


def _first_path(router: object) -> str:
    routes, _low = _routing_collections(router)
    return next((r.path for r in routes if isinstance(r, APIRoute)), "(no route)")


def assert_route_kinds_known(app: FastAPI) -> None:
    """CL-615, at the start: every route the application serves is one the boot checks judge (see
    the comment above)."""
    problems = route_kind_problems(app)
    if problems:
        raise RuntimeError(
            "CL-615: the start serves only routes its checks judge: " + "; ".join(problems)
        )


def freeze_routes(app: FastAPI, validate: Callable[[FastAPI], None]) -> None:
    """CL-615: the last act of the APPLICATION lifespan's startup, right before it yields.
    `validate` (the start's whole sequence of route checks, `api.main.assert_route_checks`) runs on
    the final contents, then BOTH routing collections of the application's router and of every
    included router (the empty ones too) become tuples, in this one call, so no `await` can come in
    between: from here on a route added by the registration APIs or by a list mutation fails at its
    adding call. FastAPI runs the application's lifespan BEFORE the included routers' lifespans, so
    an included router's lifespan that adds a route fails the start. One startup per application: a
    second lifespan of the same application would register the plugins again against frozen lists;
    another lifecycle needs a fresh application."""
    validate(app)
    for router in _routers(app):
        routes, low = _routing_collections(router)
        router.routes = tuple(routes)  # type: ignore[attr-defined]
        router._low_priority_routes = tuple(low)  # type: ignore[attr-defined]  # noqa: SLF001
