"""CL-610.9 (agent terminal): the 9 WRITE routes of `/api/agents/{name}/terminal` that no test sent through the real door, with `real_door` (nothing overridden)
and `door_checks`. One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes or domain functions (no SQL row), how it is called and what a
success is; `door_checks.check_route` reads it in the halves `keys`, `refused` and `owner`: no credential is 401; every class but the owner is refused with its real code;
the owner's own signed-in session, with an Origin, gets the route's success.

Who may call (docs/route-access.txt AND the domain behind the guard; they agree): the OWNER's signed-in web session WITH an Origin (`require_owner_session`) on every one
of the nine, reads included (a screen may show a secret). Nobody is 401; a host key and a terminal login are refused by the global guard (`host_not_allowed`,
`pairing_not_allowed`); every other class, a member and another admin included, is 403 `owner_only`.

NOTHING TYPES INTO A PANE, STARTS A PROCESS OR OPENS A TERMINAL. The service only QUEUES: a view is a lease in an in-memory channel (`domain/pane_channel.py`), and `key`,
`text` and `trust` put ONE item on the lease's queue. The typing is done by the HOST client on the other computer, which fetches the item through a host-key route; it is
never started here. Read from `routers/agent_terminal.py`, `domain/pane_service.py`, `domain/pane_channel.py`, `domain/lane_host.py`, `domain/audit.py`: no `subprocess`, `socket`,
`pty`, `herdr` or file write is reachable. The tripwires below keep it so: each is a fake that FAILS the test when it is called (named in `NEVER_CALLED` and below), on top of the
shared door guard (`_door_guard`: processes, threads, tasks) and the live-path guard.

The views live in a channel in process memory (made on first use); the world's `reset` drops it between tests (conftest), so no test sees another's lease or read count.

State (a host and a lane that names it) is made without a SQL row: the agent by `POST /api/agents`, its lane by `PUT /api/agents/{name}/lane`, the computer by the product's
host enrollment (`auth.hosts.enroll`), and the lane's `host_id` by the product's own road for it (`domain.lead_starts`: the owner's request, the host's claim and its `ok` answer
with the pane; "the only place a lane gets its host"). The host's side of a view (its poll, its screen answer) is the product's `domain.pane_service.poll` and `answer`, the
functions behind its host-key routes."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import builtins
import os
import sys
import types

import pytest

from crewhub_loops.domain import lead_starts, pane_service
from door_checks import Route, check_route, door_cases, error_code
from owner_id import OWNER_ID

HOST_DIGEST = "ab" * 32  # a host key's digest is never a secret in a test: it is made here
NO_INPUT = {"input": False}
AGENT = "/api/agents"
OWNER_ONLY = {  # `require_owner_session` answers `owner_only` to every caller that reaches it; the global guard refuses the other key classes first (`forbidden`)
    "member": "owner_only",
    "another admin": "owner_only",
    "lead key": "owner_only",
    "probe key": "owner_only",
    "lead admin key": "owner_only",
}
INSTANCE = {"pid": 4242, "start": "boot:1"}

# Every outside function these routes (and the state they need) can reach, replaced by a fake that FAILS the test when it is called. Nothing below is reached today: they are tripwires.
NEVER_CALLED = (
    "socket.socket.connect",  # every outgoing connection: a host, herdr's socket, the network
    "socket.socket.connect_ex",
    "socket.create_connection",
    "http.client.HTTPConnection.connect",  # an HTTP call out
    "http.client.HTTPSConnection.connect",
    "pty.fork",  # a pty: the service never opens a terminal
    "pty.openpty",
    "os.openpty",
)
TTY_PREFIXES = ("/dev/pts/", "/dev/tty", "/dev/ptmx")  # a write to a real terminal device
CALLS: list[str] = []


def _tty(path: object) -> bool:
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    return isinstance(path, (str, os.PathLike)) and os.fspath(path).startswith(TTY_PREFIXES)


@pytest.fixture(autouse=True)
def _nothing_reaches_outside_work(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """Per test: the failing fakes. A device path is refused by `open` and `os.open` (every other path goes through); `import crewhub` (the host client, the code that types into
    a pane through herdr) is replaced by a module that fails on any use, so it can never run in the API process."""
    CALLS.clear()

    def refuse(name: str):  # type: ignore[no-untyped-def]
        def fake(*args, **kwargs):  # type: ignore[no-untyped-def]
            CALLS.append(name)
            raise AssertionError(f"{name} was called: a terminal route reached outside work")

        return fake

    for name in NEVER_CALLED:
        monkeypatch.setattr(name, refuse(name))
    for owner_module, attribute in ((builtins, "open"), (os, "open")):
        real = getattr(owner_module, attribute)

        def guarded(
            path, *args, _real=real, _name=f"{owner_module.__name__}.{attribute}", **kwargs
        ):  # type: ignore[no-untyped-def]
            if _tty(path):
                CALLS.append(f"{_name}({path!r})")
                raise AssertionError(f"{_name} was called on a terminal device: {path!r}")
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(owner_module, attribute, guarded)

    class HostClient(types.ModuleType):
        def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
            if name.startswith(
                "__"
            ):  # `__file__`, `__spec__`: asked by tools that walk sys.modules, not by a route
                raise AttributeError(name)
            CALLS.append(f"crewhub.{name}")
            raise AssertionError(f"crewhub.{name}: the host client ran inside the API process")

    monkeypatch.setitem(sys.modules, "crewhub", HostClient("crewhub"))
    yield
    assert not CALLS, CALLS


def _agents_on_a_host(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n lead agents, each with a lane of its own that names ONE enrolled computer: the agent and its lane by the product's routes, the computer by its enrollment, the lane's
    `host_id` by the start road (the owner asks, the host claims and answers `ok` with the pane). No row is written by hand."""
    # CL-768 (one device): the computer is THIS install's own (the local host): the door's, when a key class made it first
    local = door.db.query_one("SELECT id FROM hosts WHERE is_local = 1")
    host_id = (
        local["id"]
        if local
        else door.services["auth"].hosts.enroll("lab", HOST_DIGEST, local=True)[0]
    )
    states = []
    for i in range(n):
        name = f"term{i}"
        made = owner.post(
            AGENT,
            json={"name": name, "displayName": f"Term {i}", "herdrSession": "door"},
            headers=o,
        )
        assert made.status_code == 201, (made.status_code, made.text[:120])
        lane = {
            "session": "door",
            "pane": f"door:{i + 1}",
            "kind": "claude",
            "model": "opus",
            "effort": "high",
            "cwd": f"{os.environ['CHL_AGENT_HOME']}/{name}",
            "accountId": 1,
        }
        put = owner.put(f"{AGENT}/{name}/lane", json=lane, headers=o)
        assert put.status_code == 200, (put.status_code, put.text[:120])
        request = lead_starts.request_start(door.db, name, OWNER_ID)
        assert [r["id"] for r in lead_starts.open_for_host(door.db, host_id)] == [request["id"]]
        lead_starts.answer(door.db, door.state.bus, host_id, request["id"], "ok", f"w{i + 1}:p1")
        states.append({"agent": name, "host": host_id, "origin": o["origin"]})
    return states


def _url(state, tail=""):  # type: ignore[no-untyped-def]
    return f"{AGENT}/{state['agent']}/terminal{tail}"


def _lease_url(state, tail):  # type: ignore[no-untyped-def]
    return f"{AGENT}/{state['agent']}/terminal/{state['lease']}/{tail}"


def _screen(door, state, hint):  # type: ignore[no-untyped-def]
    """The host's side of one read, as the product does it: the host polls (`pane_service.poll`, behind `POST /hosts/{id}/pane-work`), is handed the open read and answers
    it with its binding echoed whole and the screen (`pane_service.answer`). The first `ok` binds the pane's process."""
    _, items = pane_service.poll(door.state, state["host"])
    (item,) = [i for i in items if i["lease"] == state["lease"] and i["kind"] == "read"]
    binding = {
        key: item[key] for key in ("lease", "agent", "host", "session", "pane", "revision")
    } | {"instance": INSTANCE}
    pane_service.answer(
        door.state, state["host"], item["id"], binding, "ok", ["claude is waiting"], hint
    )


def _views(door, owner, o, n, *, input=False, screen=None):  # type: ignore[no-untyped-def]
    """n views opened by the owner (`POST .../terminal`); with `screen` ("none" or "trust") the host has also answered a read; with `input` the owner has tapped once."""
    states = _agents_on_a_host(door, owner, o, n)
    for state in states:
        opened = owner.post(_url(state), headers=o)
        assert opened.status_code == 201, (opened.status_code, opened.text[:120])
        state["lease"] = opened.json()["lease"]
        if screen is not None:
            assert owner.post(_lease_url(state, "read"), headers=o).status_code == 200
            _screen(door, state, screen)
        if input:
            assert owner.post(_lease_url(state, "input"), headers=o).status_code == 204
    return states


def _typed(tail, **body):  # type: ignore[no-untyped-def]
    return lambda c, o, s: c.post(_lease_url(s, tail), json=body or None, headers=o)


def _plain(tail):  # type: ignore[no-untyped-def]
    return lambda c, o, s: c.post(_lease_url(s, tail), headers=o)


def _read_says(owner, state, **want):  # type: ignore[no-untyped-def]
    got = owner.post(_lease_url(state, "read"), headers={"origin": state["origin"]})
    return got.status_code == 200 and all(got.json()[k] == v for k, v in want.items())


ROUTES: dict[str, Route] = {
    "open": Route(  # a lease: the owner's view of ONE agent's pane, with its audit row
        _agents_on_a_host,
        lambda c, o, s: c.post(_url(s), headers=o),
        success=201,
        codes=OWNER_ONLY,
        check=lambda response: bool(response.json()["lease"]),
    ),
    "read": Route(  # the newest snapshot (none yet) and an open read for the host
        lambda door, owner, o, n: _views(door, owner, o, n),
        _plain("read"),
        codes=OWNER_ONLY,
        check=lambda response: response.json()["snapshot"] is None,
    ),
    "heartbeat": Route(
        lambda door, owner, o, n: _views(door, owner, o, n),
        _plain("heartbeat"),
        success=204,
        codes=OWNER_ONLY,
    ),
    "activity": Route(
        lambda door, owner, o, n: _views(door, owner, o, n),
        _plain("activity"),
        success=204,
        codes=OWNER_ONLY,
    ),
    "input": Route(  # the owner's ONE tap: input is on for this view (and logged)
        lambda door, owner, o, n: _views(door, owner, o, n),
        _plain("input"),
        success=204,
        codes=OWNER_ONLY,
        after=lambda owner, state: _read_says(owner, state, input=True),
    ),
    "key": Route(  # ONE key word, QUEUED for the host: input on and a screen proven first
        lambda door, owner, o, n: _views(door, owner, o, n, input=True, screen="none"),
        _typed("key", key="Enter"),
        success=204,
        codes=OWNER_ONLY,
    ),
    "text": Route(  # ONE text line, QUEUED for the host
        lambda door, owner, o, n: _views(door, owner, o, n, input=True, screen="none"),
        _typed("text", text="hello"),
        success=204,
        codes=OWNER_ONLY,
    ),
    "trust": Route(  # the closed folder-trust answer, QUEUED for the host: only while the host's last read showed the question
        lambda door, owner, o, n: _views(door, owner, o, n, input=True, screen="trust"),
        _plain("trust"),
        success=204,
        codes=OWNER_ONLY,
    ),
    "close": Route(
        lambda door, owner, o, n: _views(door, owner, o, n),
        _plain("close"),
        success=204,
        codes=OWNER_ONLY,
    ),
}

CASES = door_cases(ROUTES)
IDS = [f"{name}-{half}" for name, half in CASES]


@pytest.mark.parametrize(("name", "half"), CASES, ids=IDS)
def test_the_door_of_an_agent_terminal_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


@pytest.mark.parametrize("name", list(ROUTES))
def test_the_owners_session_without_an_origin_is_refused_on_every_route(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """Every request above carries an Origin; here the OWNER's signed-in session sends the route's own prepared request with NO Origin header: refused (`require_owner_session`:
    a click from the web app), and nothing is made or queued."""
    origin = {"origin": real_door.origin}
    owner = real_door.session(OWNER_ID, "admin")
    route = ROUTES[name]
    state = route.make(real_door, owner, origin, 1)[0]
    got = route.send(owner, {}, state)
    assert got.status_code == 403, got.status_code
    assert error_code(got) == "origin_required"


def test_a_view_of_an_agent_that_holds_no_computer_is_refused_and_nothing_is_made(
    real_door,
) -> None:  # type: ignore[no-untyped-def]
    """The door lets the owner in; the route's own first rule is that the agent's lane names a computer: an agent with no lane is `409 no_host`, and no lease is made."""
    owner = real_door.session(OWNER_ID, "admin")
    origin = {"origin": real_door.origin}
    assert (
        owner.post(
            AGENT,
            json={"name": "lonely", "displayName": "Lonely", "herdrSession": "door"},
            headers=origin,
        ).status_code
        == 201
    )
    got = owner.post(f"{AGENT}/lonely/terminal", headers=origin)
    assert got.status_code == 409 and error_code(got) == "no_host"
    assert (
        real_door.services.get("pane_channel") is None
        or not real_door.services["pane_channel"].leases
    )


QUEUED = [  # (the send, the screen its view needs, the item the host is handed: (kind, key, text))
    pytest.param("key", "none", {"key": "Enter"}, ("key", "Enter", None), id="key"),
    pytest.param("text", "none", {"text": "hello"}, ("text", None, "hello"), id="text"),
    pytest.param("trust", "trust", None, ("trust", None, None), id="trust"),
]


@pytest.mark.parametrize(("tail", "screen", "body", "item_seen"), QUEUED)
def test_a_key_a_line_and_the_trust_answer_are_only_queued_for_the_host(  # type: ignore[no-untyped-def]
    real_door, tail, screen, body, item_seen
) -> None:
    """Each of the three sends reaches the host's queue and nowhere else: after the owner's send, the item is what the HOST's poll (the product's `pane_service.poll`) is handed, with
    its kind, the word or the line and the pane it is for; no process was started and no connection made (the failing fakes and the shared guard would fail this test)."""
    owner = real_door.session(OWNER_ID, "admin")
    origin = {"origin": real_door.origin}
    (state,) = _views(real_door, owner, origin, 1, input=True, screen=screen)
    sent = owner.post(_lease_url(state, tail), json=body, headers=origin)
    assert sent.status_code == 204
    _, items = pane_service.poll(real_door.state, state["host"])
    (item,) = [i for i in items if i["lease"] == state["lease"]]
    assert (item["kind"], item["key"], item["text"]) == item_seen
    assert item["agent"] == state["agent"] and item["pane"] == "w1:p1"


def test_the_terminal_routes_are_the_nine_the_owners_door_of_route_access_lists() -> None:
    """The table here and docs/route-access.txt name the same nine routes, each behind `require_owner_session`."""
    from pathlib import Path

    text = (Path(__file__).resolve().parents[3] / "docs" / "route-access.txt").read_text()
    guards = [
        line.split("\t")
        for line in text.splitlines()
        if line.startswith("POST\t/api/agents/{name}/terminal") and "\tguard\t" in line
    ]
    assert len(guards) == len(ROUTES) == 9
    assert all("auth.deps.require_owner_session" in fields[3] for fields in guards)
