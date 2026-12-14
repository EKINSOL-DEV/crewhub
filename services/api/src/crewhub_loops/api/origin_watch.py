"""CL-642: which session writes reach the API without a trusted Origin, per route and method.
This module only counts and logs; it refuses nothing itself.

THE RULE (step 2, in force; `session_write_without_origin` below is its one predicate): a WRITE
(POST, PUT, PATCH, DELETE) authenticated by a SESSION cookie must carry a trusted Origin, or
`AuthGuard` answers 403 `origin_required`; keys (agent, admin-scope, host, probe) and terminal
logins stay as they are. An absent Origin still passes the global guard (`HostOriginGuard`:
"curl, agents, same-origin GETs"); a PRESENT one that is not trusted is refused there. Step 1
(#1329) counted for 24 hours on prod: zero. The count keeps running for a week after step 2
(the coordinator, 12/11), and a refused request is counted BEFORE it is refused, so the line is
written.

TWO KINDS, counted per (kind, method, route template, client kind, fetch words, origin host),
at most `MAX_KEYS` of them (more fold into one `overflow` key per kind, logged with
`origin_host=overflow`), and at most `LOG_BUDGET` lines a minute in total (then one `origin-watch
suppressed N lines` line per minute):
- `absent`: a session write with NO Origin header. Seen by `AuthGuard` right after the principal
  is resolved (`principal.via == "session"`), so a key or a terminal login is never counted;
  since step 2 the same request is then refused (403 `origin_required`).
- `unknown`: a write that carries the session cookie (and no Authorization header) with an Origin
  that is NOT a trusted one. `HostOriginGuard` refuses it (403 `origin_forbidden`) before any
  principal is resolved, as it always did; it is counted there, by the cookie, because no
  principal exists yet. The trusted Origins are `HostOriginGuard`'s own list: no new list.

THE LOG LINE (logger `crewhub_loops.origin_watch`, level INFO; grep for `origin-watch`):
    origin-watch kind=absent method=PATCH route=/api/users/{user_id} client=browser
        fetch_site=same-origin fetch_dest=empty count=3
    origin-watch kind=unknown method=POST route=/api/tickets client=browser
        fetch_site=cross-site fetch_dest=empty origin_host=evil.example count=1
(each is ONE line, shown wrapped here). It is written the first time a combination is seen and
then at most once a minute for it, with the running count. WHAT IT HOLDS: the kind, the method,
the route TEMPLATE (never the path with its ids), a coarse client kind (`browser`, `script`,
`none`, `other`: from the shape of the headers, never the User-Agent text), the browser's
`Sec-Fetch-Site` and `Sec-Fetch-Dest` words when they are one of the fixed values (they tell a
fetch from a form post or a beacon), and for `unknown` the Origin's HOST only. NEVER the body, a
cookie, the Origin's scheme or port, a query, a header's text or a user's name. The counts live
in memory, per app (`state.services["origin_watch"]`): a restart forgets them, the logs keep
them.

A failure of this module never touches a request (every entry point catches and drops it)."""

import logging
import re
import time
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

from starlette.routing import Match

log = logging.getLogger("crewhub_loops.origin_watch")

WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
LOG_EVERY_SECONDS = 60.0  # one combination is logged at most once in this time
# THE BOUNDS (what an unauthenticated caller can drive: an `unknown` needs only a cookie NAME and an
# untrusted Origin, so every number below is capped; nothing here grows with what a caller sends):
# distinct combinations kept; past it every new one folds into ONE overflow key per kind
MAX_KEYS = 2048
# log lines in a minute, in total; past it they are counted and ONE line says how many
LOG_BUDGET = 60
# route scans (`route_template`) in a minute, in total; past it the route is "unscanned"
SCAN_BUDGET = 120
TEMPLATE_CACHE = 1024  # (method, path) -> template: paths carry ids, so the cache is bounded too
WINDOW_SECONDS = 60.0
_FETCH_SITE = frozenset({"same-origin", "same-site", "cross-site", "none"})  # the four values
# the destinations a write can carry; any other word is logged as "other"
_FETCH_DEST = frozenset(
    {
        "empty",
        "document",
        "iframe",
        "frame",
        "object",
        "embed",
        "image",
        "script",
        "style",
        "worker",
        "report",
    }
)
_HOST = re.compile(r"^[a-z0-9.-]{1,63}$")
_SCRIPTS = ("curl/", "python", "go-http", "node", "wget", "httpx", "okhttp", "libwww")
SEEN = "chl.origin_watch"  # the scope key that says this request was counted already
# (kind, method, route, client, fetch_site, fetch_dest, origin_host)
Key = tuple[str, str, str, str, str, str, str]


def client_kind(headers: Mapping[str, str]) -> str:
    """A coarse word from the SHAPE of the headers: a browser sends `Sec-Fetch-*` (and a
    `Mozilla/` agent), a script has its own agent word. Never the text."""
    if "sec-fetch-site" in headers or headers.get("user-agent", "").startswith("Mozilla/"):
        return "browser"
    agent = headers.get("user-agent", "").lower()
    if not agent:
        return "none"
    return "script" if agent.startswith(_SCRIPTS) else "other"


def _word(value: str | None, allowed: frozenset[str]) -> str:
    if value is None:
        return "-"
    value = value.strip().lower()
    return value if value in allowed else "other"


def origin_host(origin: str) -> str:
    """The host of an Origin and nothing else (no scheme, port, path); `invalid` when it is not
    one a host name can be."""
    try:
        host = (urlsplit(origin.strip()).hostname or "").lower()
    except ValueError:
        return "invalid"
    return host if _HOST.match(host) else "invalid"


def route_template(scope: Mapping[str, Any]) -> str:
    """The route's template (`/api/users/{user_id}`), found by matching the scope against the
    app's routes (routing has not happened yet where this is called)."""
    from crewhub_loops.api.security import iter_api_routes

    app = scope.get("app")
    if app is None:
        return "unmatched"
    partial = None
    for route in iter_api_routes(app):
        match, _ = route.matches(dict(scope))
        if match == Match.FULL:
            return str(route.path)
        if match == Match.PARTIAL and partial is None:
            partial = str(route.path)
    return partial or "unmatched"


class OriginWatch:
    """The counts of one app, and the rate of its log lines. Everything in it is bounded."""

    def __init__(self) -> None:
        self.counts: dict[Key, int] = {}
        self._logged: dict[Key, float] = {}
        self.templates: dict[tuple[str, str], str] = {}  # (method, path) -> template, bounded
        now = time.monotonic()
        self._log_window, self._log_lines, self._suppressed = now, 0, 0
        self._scan_window, self._scans = now, 0

    def full(self) -> bool:
        return len(self.counts) >= MAX_KEYS

    def may_scan(self) -> bool:
        """A route scan is allowed `SCAN_BUDGET` times a minute (never when the counts are full)."""
        now = time.monotonic()
        if now - self._scan_window >= WINDOW_SECONDS:
            self._scan_window, self._scans = now, 0
        if self.full() or self._scans >= SCAN_BUDGET:
            return False
        self._scans += 1
        return True

    def _may_log(self, now: float) -> bool:
        if now - self._log_window >= WINDOW_SECONDS:
            if self._suppressed:
                log.info("origin-watch suppressed %d lines", self._suppressed)
            self._log_window, self._log_lines, self._suppressed = now, 0, 0
        if self._log_lines >= LOG_BUDGET:
            self._suppressed += 1
            return False
        self._log_lines += 1
        return True

    def record(self, key: Key) -> None:
        if key not in self.counts and self.full():
            key = (key[0], "-", "overflow", "-", "-", "-", "overflow")  # ONE per kind
        count = self.counts[key] = self.counts.get(key, 0) + 1
        now = time.monotonic()
        last = self._logged.get(key)
        if last is not None and now - last < LOG_EVERY_SECONDS:
            return
        if not self._may_log(now):
            return  # over the budget: counted, and said in the one "suppressed" line
        self._logged[key] = now
        kind, method, route, client, site, dest, host = key
        extra = f" origin_host={host}" if kind == "unknown" or host == "overflow" else ""
        log.info(
            "origin-watch kind=%s method=%s route=%s client=%s fetch_site=%s fetch_dest=%s%s"
            " count=%d",
            kind,
            method,
            route,
            client,
            site,
            dest,
            extra,
            count,
        )


def watch_of(scope: Mapping[str, Any]) -> OriginWatch | None:
    state = getattr(getattr(scope.get("app"), "state", None), "chl", None)
    if state is None:
        return None
    watch: OriginWatch = state.services.setdefault("origin_watch", OriginWatch())
    return watch


def has_cookie(headers: Iterable[str], name: str) -> bool:
    """Any of the Cookie headers holds a cookie of EXACTLY this name: each header is split on `;`
    and each piece on its first `=`, the name stripped (`chl_session =x` is the cookie, as a server
    reads it); `xchl_session=` or `chl_session_2=` are not it, nor is the name inside another
    cookie's value, nor a name without a value."""
    for header in headers:
        for part in header.split(";"):
            key, separator, _ = part.partition("=")
            if separator and key.strip() == name:
                return True
    return False


def _record(scope: Any, kind: str, host: str, headers: Mapping[str, str]) -> None:
    if scope.get(SEEN):
        return  # one request is counted once, whichever guard sees it first
    scope[SEEN] = True
    watch = watch_of(scope)
    if watch is None:
        return
    method, path = str(scope.get("method", "")), str(scope.get("path", ""))
    template = watch.templates.get((method, path))
    if template is None:
        if watch.may_scan():
            if len(watch.templates) >= TEMPLATE_CACHE:
                watch.templates.clear()
            template = watch.templates[(method, path)] = route_template(scope)
        else:
            template = (
                "overflow" if watch.full() else "unscanned"
            )  # no scan: the path is not looked up
    key = (
        kind,
        method,
        template,
        client_kind(headers),
        _word(headers.get("sec-fetch-site"), _FETCH_SITE),
        _word(headers.get("sec-fetch-dest"), _FETCH_DEST),
        host,
    )
    watch.record(key)


def session_write_without_origin(scope: Any, via: str) -> bool:
    """CL-642 step 2: THE rule, one predicate for the count and the refusal (`AuthGuard`): a write
    (POST, PUT, PATCH, DELETE) of a principal whose `via` is the session cookie, with no Origin
    header at all (ASGI header names are lower case). A key, a host key and a terminal login have
    `via == "key"`; a read is not a write."""
    return (
        via == "session"
        and scope.get("method") in WRITES
        and not any(name == b"origin" for name, _ in scope.get("headers", ()))
    )


def observe_absent(scope: Any, via: str) -> None:
    """`AuthGuard`, after the principal is resolved: a SESSION write without an Origin header."""
    try:
        if not session_write_without_origin(scope, via):
            return  # the usual case (a browser's write, a key, a read): nothing is built for it
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", ())
        }
        _record(scope, "absent", "-", headers)
    except Exception:  # noqa: BLE001  (log-only: it never touches a request)
        return


def observe_unknown(scope: Any, headers: Mapping[str, str], session_cookie: str) -> None:
    """The global guard, as it refuses an Origin that is not trusted (the default road, the world
    origin's and the sharing port's): a write that carries the session cookie by its EXACT name
    and no Authorization header."""
    try:
        if scope.get("method") not in WRITES or "origin" not in headers:
            return
        if "authorization" in headers or not str(scope.get("path", "")).startswith("/api"):
            return
        # EVERY Cookie header of the request, not the one `headers` kept (it keeps the last)
        cookies = [v.decode("latin-1") for k, v in scope.get("headers", ()) if k == b"cookie"]
        if not has_cookie(cookies, session_cookie):
            return
        _record(scope, "unknown", origin_host(headers["origin"]), headers)
    except Exception:  # noqa: BLE001
        return
