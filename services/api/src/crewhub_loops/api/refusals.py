"""One log line per refused API write (CL-192): a refused step of an executor shows in the journal.

The api container logs no access lines, so a request that was refused (an executor's step, a
lane's report, anybody's write) left nothing to find. This middleware, outermost so that it also
sees the refusals of the guards before routing, writes ONE warning per response with status >= 400
to a POST, PUT, PATCH or DELETE:

    refused write POST /api/agent-actions/{ident}/step 403 forbidden

The fields are the method, the route TEMPLATE (never the raw path with its ids), the status and
the error code of the answer. Never a body, a query string, a header, a cookie or a key: the
request is not read at all, and the code is taken from the first bytes of the answer and kept only
when it is a plain word.

A refusal before any route matched (the auth and host guards, an unknown path, a wrong method) has
no template, and its path is the CALLER's text, so none of it is ever logged: the line says
`unrouted`, or `/api/<family>/…` only when the second segment is exactly one of the app's own
route families (a fixed set read from its router at start). Any other segment, a key-shaped one
included, is never echoed.

A flood is capped (LINES_PER_SECOND lines a second, then one summary line), so refusing a million
requests is not a million lines.
"""

import json
import logging
import re
import time
from collections.abc import Callable

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("crewhub_loops.api.refused")

WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
LINES_PER_SECOND = 20
_SNIFF_BYTES = 8192  # the error body is small; only its `error.code` is read
_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")


def _family(path: str, families: frozenset[str]) -> str:
    """`/api/<family>/…` for a path no route matched, when `<family>` is one of the app's own route
    families; else the fixed word `unrouted`. Never a segment the caller chose."""
    segments = [s for s in path.split("/") if s]
    if len(segments) >= 2 and segments[0] == "api" and segments[1] in families:
        return f"/api/{segments[1]}/…"
    return "unrouted"


def _code(body: bytes) -> str:
    try:
        error = json.loads(body).get("error")
    except (ValueError, AttributeError):
        return "-"
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and _CODE.fullmatch(code) else "-"


class RefusedWriteLog:
    def __init__(
        self,
        app: ASGIApp,
        clock: Callable[[], float] = time.monotonic,
        families: frozenset[str] = frozenset(),
    ) -> None:
        self.app = app
        self.clock = clock
        self.families = families
        self._window = clock()
        self._lines = 0
        self._dropped = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in WRITES:
            await self.app(scope, receive, send)
            return
        status = 0
        sniffed: list[bytes] = []
        size = 0

        async def watch(message: Message) -> None:
            nonlocal status, size
            if message["type"] == "http.response.start":
                status = int(message["status"])
            elif message["type"] == "http.response.body" and status >= 400 and size < _SNIFF_BYTES:
                part = bytes(message.get("body", b""))[: _SNIFF_BYTES - size]
                sniffed.append(part)
                size += len(part)
            await send(message)

        try:
            await self.app(scope, receive, watch)
        finally:
            if status >= 400:
                route = getattr(scope.get("route"), "path", None)
                where = (
                    route
                    if isinstance(route, str)
                    else _family(str(scope.get("path", "")), self.families)
                )
                self._log(str(scope["method"]), where, status, _code(b"".join(sniffed)))

    def _log(self, method: str, where: str, status: int, code: str) -> None:
        now = self.clock()
        if now - self._window >= 1.0:
            if self._dropped:
                logger.warning(
                    "refused writes: %d more in the last second, not logged", self._dropped
                )
            self._window, self._lines, self._dropped = now, 0, 0
        if self._lines >= LINES_PER_SECOND:
            self._dropped += 1
            return
        self._lines += 1
        logger.warning("refused write %s %s %d %s", method, where, status, code)
