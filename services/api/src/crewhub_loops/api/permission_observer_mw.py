"""CL-865: the ONE call site of the roles shadow (`auth/permission_observer.py`).

A pure ASGI middleware. It forwards every message unchanged (a streaming body, a client that
disconnects), remembers only the status of `http.response.start`, and after the app has finished
builds a small event and hands it to the observer (`Observer.submit`: no lock, no wait). It adds no
`await` but the wrapped app's, reads attributes only (the route template, the status, a few facts of
the principal and the path's slug and ticket reference, each capped in length, kept in memory only
and validated by the worker before any lookup; no lookup, no regex, no database here) and cannot
raise from its `finally`: the observer never changes a result, a status or the time a request
takes.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from crewhub_loops.api.refusals import WRITES
from crewhub_loops.auth.permission_observer import MAX_SEGMENT, Event, Observer, who_of


class PermissionObserver:
    def __init__(self, app: ASGIApp, sink: Callable[[Event], None] | None = None) -> None:
        self.app = app
        self.sink = sink  # a test passes one; the app finds the observer its lifespan started

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in WRITES:
            await self.app(scope, receive, send)
            return
        status = 0

        async def watch(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start" and isinstance(message.get("status"), int):
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, watch)
        finally:
            self._observe(scope, status)

    def _observe(self, scope: Scope, status: int) -> None:
        try:
            if status == 0:
                return  # no response was sent (a disconnect, a crash): nothing to judge
            sink = self.sink or _sink_of(scope)
            if sink is None:
                return
            route = getattr(scope.get("route"), "path", None)
            principal = (scope.get("state") or {}).get("principal")
            if not isinstance(route, str) or not route.startswith("/api/") or principal is None:
                return
            params = scope.get("path_params") or {}
            slug, ref = params.get("slug"), params.get("ref")
            sink(
                Event(
                    day=time.strftime("%Y-%m-%d", time.gmtime()),
                    method=str(scope["method"]),
                    template=route,
                    status=status,
                    who=who_of(principal),
                    slug=slug if isinstance(slug, str) and len(slug) <= MAX_SEGMENT else None,
                    ref=ref if isinstance(ref, str) and len(ref) <= MAX_SEGMENT else None,
                )
            )
        except Exception:  # noqa: BLE001 - the observer never touches a request
            return


def _sink_of(scope: Scope) -> Callable[[Event], None] | None:
    state: Any = getattr(scope["app"].state, "chl", None)
    found = None if state is None else state.services.get("permission_observer")
    return found.submit if isinstance(found, Observer) else None
