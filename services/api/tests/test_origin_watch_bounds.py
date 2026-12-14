"""CL-642 step 1 (outside review r1 on #1329): what an UNAUTHENTICATED caller can drive is bounded (an `unknown` needs only a cookie name and an untrusted Origin), and every refusal road of the
global guard counts a session write once. In memory: fake scopes, no app."""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api import origin_watch
from crewhub_loops.api.security import HostOriginGuard
from crewhub_loops.auth.service import SESSION_COOKIE

LOGGER = "crewhub_loops.origin_watch"


def scope_of(
    path: str = "/api/tickets",
    origin: str | None = "https://evil.example",
    host: str = "api.example",
    method: str = "POST",
    server: tuple[str, int] = ("127.0.0.1", 8091),
) -> dict[str, Any]:
    headers = [
        (b"host", host.encode()),
        (b"cookie", f"{SESSION_COOKIE}=abc".encode()),
        (b"user-agent", b"Mozilla/5.0"),
    ]
    if origin is not None:
        headers.append((b"origin", origin.encode()))
    app = SimpleNamespace(state=SimpleNamespace(chl=SimpleNamespace(services={})))
    return {
        "type": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "headers": headers,
        "server": server,
        "app": app,
    }


def headers_of(scope: dict[str, Any]) -> dict[str, str]:
    return {k.decode(): v.decode() for k, v in scope["headers"]}


def test_what_a_caller_can_drive_is_bounded_and_the_overflow_is_counted_and_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    monkeypatch.setattr(origin_watch, "MAX_KEYS", 3)
    scans: list[str] = []
    monkeypatch.setattr(
        origin_watch, "route_template", lambda scope: scans.append(scope["path"]) or "/api/x"
    )
    scope = scope_of()
    app = scope["app"]
    for i in range(8):  # eight different Origin hosts: eight distinct combinations
        one = scope_of(path=f"/api/t/{i}", origin=f"https://h{i}.example")
        one["app"] = app
        origin_watch.observe_unknown(one, headers_of(one), SESSION_COOKIE)
    watch = app.state.chl.services["origin_watch"]
    overflow = ("unknown", "-", "overflow", "-", "-", "-", "overflow")
    assert len(watch.counts) == 4 and watch.counts[overflow] == 5  # 3 kept, 5 folded into ONE key
    assert len(scans) == 3  # no route scan once the key cannot be stored
    lines = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert (
        len(lines) == 4 and sum("origin_host=overflow" in line for line in lines) == 1
    )  # the overflow is logged once


def test_the_log_has_a_budget_in_total_and_one_line_says_what_it_held_back(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    monkeypatch.setattr(origin_watch, "LOG_BUDGET", 2)
    monkeypatch.setattr(origin_watch, "route_template", lambda scope: "/api/x")
    clock = [1000.0]
    monkeypatch.setattr(origin_watch.time, "monotonic", lambda: clock[0])
    app = scope_of()["app"]
    for i in range(5):
        one = scope_of(origin=f"https://h{i}.example")
        one["app"] = app
        origin_watch.observe_unknown(one, headers_of(one), SESSION_COOKIE)
    assert (
        len([r for r in caplog.records if r.name == LOGGER]) == 2
    )  # the budget; the other three are counted
    assert sum(app.state.chl.services["origin_watch"].counts.values()) == 5
    clock[0] += 61
    one = scope_of(origin="https://h9.example")
    one["app"] = app
    origin_watch.observe_unknown(one, headers_of(one), SESSION_COOKIE)
    lines = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert (
        "origin-watch suppressed 3 lines" in lines and len(lines) == 4
    )  # ONE line for the held-back ones, then the new minute's first line


def refuse_through_the_guard(scope: dict[str, Any]) -> int:
    """The scope through a `HostOriginGuard` with a world origin and a sharing port; the status of what it answers (0: it let the request through)."""
    sent: list[dict[str, Any]] = []

    async def inner(scope, receive, send):  # type: ignore[no-untyped-def]
        sent.append({"type": "http.response.start", "status": 0})

    async def send(message):  # type: ignore[no-untyped-def]
        sent.append(message)

    async def receive():  # type: ignore[no-untyped-def]
        return {"type": "http.request"}

    guard = HostOriginGuard(
        inner,
        hosts=["api.example", "pc.tail.example"],
        origins=["https://api.example"],
        sharing_port=lambda s: 9999,
        shared=lambda s: "pc.tail.example",
        world_origin="https://world.example",
    )
    asyncio.run(guard(scope, receive, send))
    return int(sent[0]["status"])


@pytest.mark.parametrize(
    ("road", "scope", "host"),
    [
        ("the default road", scope_of(origin="https://evil.example"), "evil.example"),
        ("the world origin's write", scope_of(origin="https://world.example"), "world.example"),
        (
            "the sharing port's Origin",
            scope_of(
                origin="https://evil.example", host="pc.tail.example", server=("127.0.0.1", 9999)
            ),
            "evil.example",
        ),
    ],
)
def test_every_refusal_road_counts_a_session_write_once(
    monkeypatch: pytest.MonkeyPatch, road: str, scope: dict[str, Any], host: str
) -> None:
    monkeypatch.setattr(origin_watch, "route_template", lambda s: "/api/tickets")
    assert refuse_through_the_guard(scope) == 403, road
    counts = scope["app"].state.chl.services["origin_watch"].counts
    assert [(k[0], k[1], k[2], k[6], n) for k, n in counts.items()] == [
        ("unknown", "POST", "/api/tickets", host, 1)
    ], road
    origin_watch.observe_unknown(
        scope, headers_of(scope), SESSION_COOKIE
    )  # the same request seen again (a second guard): still once
    assert list(counts.values()) == [1]


def test_a_read_from_the_world_origin_and_a_refused_host_are_not_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(origin_watch, "route_template", lambda s: "/api/tickets")
    get = scope_of(origin="https://world.example", method="GET", path="/api/dm/threads")
    assert refuse_through_the_guard(get) in (
        0,
        403,
    )  # whatever the guard says of a read, it is no write
    host = scope_of(origin=None, host="nowhere.example")
    assert refuse_through_the_guard(host) == 403
    assert (
        "origin_watch" not in get["app"].state.chl.services
        or get["app"].state.chl.services["origin_watch"].counts == {}
    )
    assert "origin_watch" not in host["app"].state.chl.services
