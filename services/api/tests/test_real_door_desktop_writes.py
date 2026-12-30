"""CL-610.9 (desktop writes): the six desktop WRITE routes that no door test sent (`POST /api/desktop/claude-install`, `.../claude-install/retry`, `.../command/replace`,
`.../lead`, `.../lead/plan`, `.../trust-terminal`) through the REAL door (`real_door`, nothing overridden), in the three app settings of docs/route-access.txt: `desktop`
(the sidecar's link to its own program and its status file), `service` (`service_profile=True`, Linux) and `server` (neither). One route table (`ROUTES`) read by
`door_checks.check_route`, as in the other families: no credential is 401; every class that is not the owner is 403 with its real code (a member `forbidden`, another admin
`owner_only`, a key `forbidden`, a host key `host_not_allowed`, a terminal login `pairing_not_allowed`); the owner's session with an Origin gets the route's own answer.

WHO MAY CALL (route-access.txt and the domain agree; no door is a policy bug): the owner's signed-in session with an Origin, in `desktop`; in `service` the three routes the
service table KEEPS (`command/replace`, `lead`, `lead/plan`: the owner's session) and a 404 `not_supported` for EVERY caller on the three Mac-only ones (the service profile
answers before the credential is looked at); in `server` every person is told 404 `not_desktop` (the guard's own 401 and 403 for nobody and for a key or login come first).

HOW FAR A SUCCESS GOES (nothing here starts a process, installs, downloads, opens a terminal or writes outside the test's temp folders):
- `lead/plan` (200) and `lead` (201) run FULLY: database rows only (a project, its lead and its lane, an open start request; no key, no process). The `generic` config is a fresh
  install, which owns its lanes from the start, so the card has no problem.
- `command/replace` (200) and `claude-install/retry` (200) are no-ops AFTER the door: no wrapper is shown as dead and no vendor word is held, so neither the app's program nor
  anything else is run. (`retry` does take and release the install's run lock, which creates a lock file in the world's own temp data folder: harmless.)
- `claude-install` stops at its own first refusal after the door: 409 `stale`. The offer exists on macOS only, so on Linux no digest is the offered one and the install thread
  never starts (the install, its download and the vendor's installer are behind that).
- `trust-terminal` stops at its own first refusal after the door: 409 `not_mac` (Terminal is opened by the Mac app only), before the card, the `.command` file and `open`.
Every function those routes could reach that would start a process, install, download or open a terminal is a FAILING fake for every test of the module (`NEVER_CALLED`, named
in the pull request); the shared door guard (`conftest._door_guard`) fakes the process starters besides, and the CL-637 and CL-639 guards keep every path and port off the live ones.

No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from crewhub_loops.api import security
from crewhub_loops.domain import claude_install, desktop_trust, project_access
from door_checks import (
    Route,
    check_route,
    credential_classes,
    denied,
    door_cases,
    error_code,
    half_door,
)
from owner_id import OWNER_ID
from test_real_door_roles_off import _switch

DOOR_CONFIG = "generic"  # a fresh install: it owns its lanes from the start (`lanes_authority = db`), so the lead card has no problem
RUN = claude_install._run  # as it is, before `_nothing_reaches_outside_work` refuses it
HOLD = "0" * 64  # a digest that is never the offered one


def door_settings(tmp_path):  # type: ignore[no-untyped-def]
    """Every world of this module: the API socket (and the `keys-ready` marker a service lifespan clears) and the sidecar's link to its program and its status file, all in the
    world's own temp folder. The default `socket_path` is the live install's `/run/crewhub-loops/api.sock`; nothing runs the link."""
    data = tmp_path / "data"
    return {
        "socket_path": tmp_path / "run" / "api.sock",
        "command_tool": data / "bin" / "crewhub-sidecar",
        "command_status_file": data / "bin" / "command-status.json",
    }


DESKTOP: dict[str, object] = {}
SERVICE: dict[str, object] = {
    "service_profile": True,
    "command_tool": Path(),
    "command_status_file": Path(),
}
SERVER: dict[str, object] = {"command_tool": Path(), "command_status_file": Path()}

# Every function the six routes could reach that would start a process, install, download or open a terminal: a FAILING fake for each test, recorded and asserted at the end.
NEVER_CALLED = (
    "crewhub_loops.domain.claude_install._run",  # the install thread's target
    "crewhub_loops.domain.claude_install.install",  # the install itself (download, verify, run the vendor's installer)
    "crewhub_loops.domain.claude_install._install",
    "crewhub_loops.domain.claude_install.default_fetch",  # a download
    "crewhub_loops.domain.claude_install.default_fetch_file",  # a download to a file
    "crewhub_loops.domain.claude_install.default_run",  # a process (the installer, `codesign`)
    "crewhub_loops.domain.desktop_trust._open",  # `/usr/bin/open -a Terminal`
    "crewhub_loops.domain.desktop_trust._write_command",  # the `.command` file in the trust folder
    "socket.socket.connect",  # every outgoing connection (the vendor's host, a machine)
    "socket.socket.connect_ex",
    "socket.create_connection",
    "http.client.HTTPConnection.connect",  # the installer's own client
    "http.client.HTTPSConnection.connect",
)
CALLS: list[str] = []


@pytest.fixture(scope="module", autouse=True)
def _linux_service() -> Iterator[None]:
    # This door matrix describes Linux. The gate captures the platform at app construction.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(security, "sys", SimpleNamespace(platform="linux"))
        patch.setattr(desktop_trust, "PLATFORM", "linux")
        env = claude_install.Env(system="linux")
        patch.setattr(claude_install, "Env", lambda: env)
        yield


@pytest.fixture(autouse=True)
def _nothing_reaches_outside_work(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """Every function of `NEVER_CALLED` is a fake that records the call and fails it; the list is asserted empty after the test (a call a route swallowed still shows)."""

    def fake(name):  # type: ignore[no-untyped-def]
        def refuse(*args, **kwargs):  # type: ignore[no-untyped-def]
            CALLS.append(name)
            raise AssertionError(f"{name} was called: a desktop route reached outside work")

        return refuse

    CALLS.clear()
    for name in NEVER_CALLED:
        monkeypatch.setattr(name, fake(name))
    yield
    assert not CALLS


def _fields(i: int) -> dict[str, str]:
    """The wizard's fields for lead number `i`: its own project and lead names, a folder under the agents' home (the world's own temp folder)."""
    return {
        "projectName": f"Chimes {i}",
        "projectKey": f"CH{chr(65 + i)}",
        "projectSlug": f"chimes-{i}",
        "leadName": f"chime-lead-{i}",
        "kind": "claude",
        "model": "opus",
        "effort": "medium",
        "folder": f"{os.environ['CHL_AGENT_HOME']}/chimes-{i}",
        "session": "work",
        "where": "split",
    }


def _cards(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n wizard cards made by the product's own `POST /api/desktop/lead/plan` (the owner): the fields and the digest to send back."""
    from test_real_door_users_setup import this_computer

    this_computer(
        door
    )  # CL-768: the wizard's start is claimed by this install's computer (without one: no_local_host)
    states = []
    for i in range(n):
        fields = _fields(i)
        card = owner.post("/api/desktop/lead/plan", json=fields, headers=o)
        assert card.status_code == 200, (card.status_code, card.text[:120])
        assert card.json()["problems"] == []
        states.append({"fields": fields, "digest": card.json()["digest"]})
    return states


def _nothing(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [{} for _ in range(n)]


OWNER_ONLY = {
    "another admin": "owner_only"
}  # the owner's routes: a member is not an admin (`forbidden`), another admin is not the owner

ROUTES: dict[str, Route] = {
    "claude-install": Route(  # stops at the route's own first refusal after the door: no digest is the offered one on Linux
        _nothing,
        lambda c, o, s: c.post("/api/desktop/claude-install", json={"digest": HOLD}, headers=o),
        success=409,
        success_code="stale",
        codes=OWNER_ONLY,
    ),
    "claude-install-retry": Route(  # a no-op after the door: no vendor word is held, the status is not wiped
        _nothing,
        lambda c, o, s: c.post("/api/desktop/claude-install/retry", headers=o),
        codes=OWNER_ONLY,
    ),
    "command-replace": Route(  # a no-op after the door: no dead wrapper is shown, so the program is not run
        _nothing,
        lambda c, o, s: c.post(
            "/api/desktop/command/replace", json={"fingerprint": f"{HOLD}:1:1:1"}, headers=o
        ),
        codes=OWNER_ONLY,
        check=lambda response: bool(response.json()["message"]),
    ),
    "lead-plan": Route(
        _cards,
        lambda c, o, s: c.post("/api/desktop/lead/plan", json=s["fields"], headers=o),
        codes=OWNER_ONLY,
        check=lambda response: response.json()["problems"] == [],
    ),
    "lead": Route(  # runs fully: a project, its lead and its lane, an open start request; no key, no process
        _cards,
        lambda c, o, s: c.post(
            "/api/desktop/lead", json={**s["fields"], "planDigest": s["digest"]}, headers=o
        ),
        success=201,
        codes=OWNER_ONLY,
        after=lambda owner, s: (
            owner.get(f"/api/projects/{s['fields']['projectSlug']}").status_code == 200
        ),
    ),
    "trust-terminal": Route(  # stops at the route's own first refusal after the door: Terminal is opened by the Mac app only
        _nothing,
        lambda c, o, s: c.post(
            "/api/desktop/trust-terminal", json={"agent": "boing", "digest": HOLD}, headers=o
        ),
        success=409,
        success_code="not_mac",
        codes=OWNER_ONLY,
    ),
}
KEPT = (
    "command-replace",
    "lead-plan",
    "lead",
)  # the routes the service table keeps (the owner's session); the other three are Mac-only
MAC_ONLY = ("claude-install", "claude-install-retry", "trust-terminal")

CASES = [(DESKTOP, name, half) for name, half in door_cases(ROUTES)] + [
    (SERVICE, name, half) for name, half in door_cases({k: ROUTES[k] for k in KEPT})
]
IDS = [
    f"{'service' if setting is SERVICE else 'desktop'}-{name}-{half}"
    for setting, name, half in CASES
]


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
@pytest.mark.parametrize(("real_door", "name", "half"), CASES, ids=IDS, indirect=["real_door"])
def test_the_door_of_a_desktop_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


ORIGIN_CASES = [(DESKTOP, name) for name in ROUTES] + [(SERVICE, name) for name in KEPT]
ORIGIN_IDS = [
    f"{'service' if setting is SERVICE else 'desktop'}-{name}" for setting, name in ORIGIN_CASES
]


@pytest.mark.parametrize(
    ("real_door", "name"), ORIGIN_CASES, ids=ORIGIN_IDS, indirect=["real_door"]
)
def test_the_owners_session_without_an_origin_is_refused_on_every_route(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """Every request above carries an Origin; here the OWNER's signed-in session sends the route's own prepared request with NO Origin header: 403 `origin_required` (CL-642
    step 2: the global rule in `AuthGuard` refuses a session write without an Origin before the handler's own check, which stays), and nothing is made (the wizard's project
    does not exist)."""
    origin = {"origin": real_door.origin}
    owner = real_door.session(OWNER_ID, "admin")
    route = ROUTES[name]
    state = route.make(real_door, owner, origin, 1)[
        0
    ]  # prepared WITH an Origin (the card of `lead` is the product's own `lead/plan`)
    got = route.send(owner, {}, state)
    assert got.status_code == 403
    assert error_code(got) == "origin_required"
    if name == "lead":
        assert owner.get(f"/api/projects/{state['fields']['projectSlug']}").status_code == 404


def _everyone(door):  # type: ignore[no-untyped-def]
    """Nobody, every class and the owner: what the service profile answers before it looks at any of them."""
    owner = door.session(OWNER_ID, "admin")
    return {"anonymous": door.anonymous(), **credential_classes(door, owner), "owner": owner}


@pytest.mark.parametrize("name", MAC_ONLY)
@pytest.mark.parametrize("real_door", [SERVICE], ids=["service"], indirect=True)
def test_the_mac_only_routes_are_404_not_supported_for_everyone_on_a_linux_service(  # type: ignore[no-untyped-def]
    real_door, name
) -> None:
    """The service profile's table (`linux: 404 not_supported`) answers before the credential is looked at: nobody, a key of every class, a host key, a terminal login, a member,
    another admin and the owner alike."""
    origin = {"origin": real_door.origin}
    state = ROUTES[name].make(real_door, None, origin, 1)[0]
    denied(
        lambda c: ROUTES[name].send(c, origin, state),
        _everyone(real_door),
        404,
        "not_supported",
    )


@pytest.mark.parametrize("name", list(ROUTES))
@pytest.mark.parametrize("real_door", [SERVER], ids=["server"], indirect=True)
def test_a_plain_server_tells_every_person_404_not_desktop(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """No program link and no service profile: nobody is 401, a key and a terminal login are refused by the guard as everywhere (`forbidden`, `host_not_allowed`,
    `pairing_not_allowed`), and a signed-in person, the owner too, is told 404 `not_desktop`."""
    door, origin = real_door, {"origin": real_door.origin}
    owner, _, classes = half_door(door, "keys")
    people = {
        "member": door.session("bob", "member"),
        "another admin": door.session("ann", "admin"),
    }
    route = ROUTES[name]
    state = {"fields": _fields(0), "digest": HOLD} if name.startswith("lead") else {}
    send = lambda c: route.send(c, origin, state)
    denied(send, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(send, classes, 403, {})
    denied(send, {"terminal login": door.login(owner)}, 403, {})
    denied(send, {**people, "owner": owner}, 404, "not_desktop")


def test_the_offered_install_starts_once_and_says_how_it_ended(
    real_door, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:  # type: ignore[no-untyped-def]
    """CL-853: the good answer, with the project roles on. The computer is a Mac here and the installer itself is not run: only its start, its end and what is written."""
    env = replace(claude_install.Env(), system="darwin", machine="arm64", home=tmp_path)
    monkeypatch.setattr(claude_install, "Env", lambda: env)
    ran = []
    monkeypatch.setattr(claude_install, "_run", RUN)
    monkeypatch.setattr(claude_install, "install", lambda *a: ran.append(a) or "ok")
    monkeypatch.setattr(real_door.db.workers, "start_daemon", lambda name, work: work())
    owner, o = real_door.session(OWNER_ID), {"origin": real_door.origin}
    _switch(real_door.db, "true")
    assert project_access.position(real_door.db) == "on"
    url = "/api/desktop/claude-install"
    offer = owner.get(url).json()["offer"]
    began = owner.post(url, json={"digest": offer["digest"]}, headers=o)
    assert (began.status_code, began.json()["run"]["state"]) == (202, "running")
    run = owner.get(url).json()["run"]
    assert (run["state"], run["answer"], len(ran)) == ("finished", "ok", 1)
    lines = real_door.db.query(
        "SELECT outcome, actor_id FROM audit_entries WHERE action = 'desktop.claude_install'"
    )
    assert [tuple(r) for r in lines] == [("started", OWNER_ID), ("finished", OWNER_ID)]
