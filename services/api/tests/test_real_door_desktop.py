"""CL-610.9 batches 2 and 3 (desktop, service and server settings): the /api/desktop routes (and POST /api/desktop/proof) through the REAL door (`real_door`: all access checks run). The fixture
is parametrized indirectly, one app setting per case, as route-access.txt's `settings` column names them: `desktop` (the sidecar: the desktop-only
flag, plus the link to its own program that makes the assistant route exist), `service` (`service_profile=True`) and `server` (neither: these routes
are not mounted there, except the assistant setup, which answers its own `not_desktop`). This file is the one test file that scripts/check_owner_id.py
allows to name the desktop-only flag.

No secret appears in an asserted expression: every request goes into a variable first and an assert reads only the response.
Denied cases run first (they change nothing), the success case last."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import os
import time
from pathlib import Path

import pytest

from crewhub_loops import desktop_proof
from door_checks import credential_classes
from owner_id import OWNER_ID


def door_settings(tmp_path):  # type: ignore[no-untyped-def]
    """CL-637: every world of this module keeps its API socket, and so the `run/keys-ready` marker that a service-profile lifespan clears, in the world's own temp
    folder. The default `Settings.socket_path` is the live install's `/run/crewhub-loops/api.sock`."""
    return {"socket_path": tmp_path / "run" / "api.sock"}


# `command_tool`: the sidecar's link to its own program. Nothing runs it: every case here answers before the start.
SIDECAR_PROGRAM = Path("/nonexistent/crewhub-sidecar-program")
SETTINGS = {
    "desktop": {"owner_from_setup": True, "command_tool": SIDECAR_PROGRAM},
    "service": {"service_profile": True},
    "server": {},
}
_BY_SETTING = pytest.mark.parametrize(
    "real_door", list(SETTINGS.values()), ids=list(SETTINGS), indirect=True
)


# What a class gets where the route says nothing of it: a host key opens its own report route only (`host_not_allowed`), a terminal login
# only its own routes (`pairing_not_allowed`); every other refused class is `forbidden`.
CLASS_CODES = {"host key": "host_not_allowed", "terminal login": "pairing_not_allowed"}
GUARD_BEFORE_ROUTING = (
    "host key",
    "terminal login",
)  # refused by AuthGuard itself, before any route is looked up


def _code(response) -> str:  # type: ignore[no-untyped-def]
    return str(response.json()["error"]["code"])


def _denied(send, who: dict, status: int, code: str | dict[str, str]) -> None:  # type: ignore[no-untyped-def,type-arg]
    for name, client in who.items():
        got = send(client)
        want = code if isinstance(code, str) else code.get(name, CLASS_CODES.get(name, "forbidden"))
        assert got.status_code == status, name
        assert _code(got) == want, name


def _classes(door, owner):  # type: ignore[no-untyped-def]
    """Every class that is not the owner (`door_checks.credential_classes`), a terminal login included."""
    return credential_classes(door, owner)


# Each route is judged in two halves (the keys, then the people) so every test stays well under the 50 ms rule.
_BY_GROUP = pytest.mark.parametrize("group", ["keys", "people"])


def _half(who, group):  # type: ignore[no-untyped-def]
    """The key classes (every name ends in `key`) or the people (a member, another admin, a terminal login)."""
    return {k: v for k, v in who.items() if k.endswith("key") == (group == "keys")}


def _sharing_denied(door, who, send, server, group):  # type: ignore[no-untyped-def]
    """The refusals of one sharing route in one app setting (`server`: the plain server, which does not mount it) for one half of the classes; True when not mounted."""
    if group == "keys":
        _denied(send, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    if server:
        # not mounted: 404 for a signed-in caller or a key the route's own dependency would have judged; the GUARD, which runs before routing, still
        # refuses a host key (`host_not_allowed`: it opens its report route only) and a terminal login (`pairing_not_allowed`)
        guard = {k: v for k, v in who.items() if k in GUARD_BEFORE_ROUTING}
        _denied(send, {k: v for k, v in who.items() if k not in guard}, 404, "not_found")
        _denied(send, guard, 403, {})
        return True
    _denied(send, who, 403, {"another admin": "owner_only"})
    return False


@pytest.fixture
def _sharing_workers(real_door, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    """The one-shot daemon can still be exiting after it delivers the awaited result.
    Use this app's tracked AnyIO workers for the sharing requests and port reconciliation.
    The door guard still checks for busy workers, new threads and unfinished tasks.
    """
    workers = real_door.db.workers
    monkeypatch.setattr(workers, "offload", workers.run_sync)


@pytest.mark.usefixtures("_sharing_workers")
@_BY_SETTING
@_BY_GROUP
def test_desktop_sharing_is_read_by_the_owners_session(real_door, request, group) -> None:  # type: ignore[no-untyped-def]
    """GET /api/desktop/sharing: the owner's signed-in session only (`require_human`, then the owner). Mounted in `desktop` and `service`; in
    `server` the route does not exist (404 for a signed-in caller, the guard's 401 before that for nobody)."""
    door = real_door
    owner = door.session(OWNER_ID, "admin")
    who = _half(_classes(door, owner), group)
    read = lambda c: c.get("/api/desktop/sharing")
    unmounted = _sharing_denied(
        door, who, read, request.node.callspec.params["real_door"] == {}, group
    )
    if group == "people" and not unmounted:
        seen = read(owner)
        assert seen.status_code == 200


@pytest.mark.usefixtures("_sharing_workers")
@_BY_SETTING
@_BY_GROUP
def test_desktop_sharing_is_changed_by_the_owners_session(real_door, request, group) -> None:  # type: ignore[no-untyped-def]
    """PUT /api/desktop/sharing: the same door, and a write needs an Origin that is PRESENT (`origin_required`: the global rule of CL-642 step 2 answers before the
    handler's own `origin_forbidden`, which stays)."""
    door, origin = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    who = _half(_classes(door, owner), group)
    put = lambda c, h=origin: c.put("/api/desktop/sharing", json={"host": None}, headers=h)
    unmounted = _sharing_denied(
        door, who, put, request.node.callspec.params["real_door"] == {}, group
    )
    if group == "people" and not unmounted:
        no_origin = put(owner, {})
        assert no_origin.status_code == 403
        assert _code(no_origin) == "origin_required"
        changed = put(owner)  # sharing stays off: `host: null`
        assert changed.status_code == 200


@_BY_SETTING
@_BY_GROUP
def test_assistant_setup_is_the_owners_click(real_door, request, group) -> None:  # type: ignore[no-untyped-def]
    """POST /api/desktop/assistant/setup: a signed-in person (`require_human`), then the owner, then an Origin. Its SUCCESS starts the setup
    program on a thread of the server, which a test never does (no process): the owner is shown to pass the door by the route's OWN refusal
    that comes after it (409: the assistant is not named, or the plan is not the one shown), never by a faked start."""
    server = request.node.callspec.params["real_door"] == {}
    door, origin = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    who = _half(_classes(door, owner), group)
    body = {"kind": "claude", "model": "opus", "effort": "medium", "planDigest": "0" * 64}
    start = lambda c, h=origin: c.post("/api/desktop/assistant/setup", json=body, headers=h)
    if group == "keys":
        _denied(start, {"anonymous": door.anonymous()}, 401, "unauthenticated")
        _denied(start, who, 403, {})  # a key is no person (`require_human`), whatever the setting
        return
    if server:  # no program link, no service profile: a signed-in person is told `not_desktop` (404); a login is refused before
        persons = {k: v for k, v in who.items() if k != "terminal login"} | {"owner": owner}
        _denied(start, persons, 404, "not_desktop")
        _denied(start, {"terminal login": who["terminal login"]}, 403, {})
        return
    # a member is no admin (`forbidden`); another admin is an admin but not the owner (`owner_only`)
    _denied(start, who, 403, {"another admin": "owner_only"})
    no_origin = start(
        owner, {}
    )  # CL-642 step 2: the global rule answers before the handler's own `origin_forbidden`
    assert no_origin.status_code == 403
    assert _code(no_origin) == "origin_required"
    passed = start(owner)  # the door is passed: the answer is the route's own, not a 401 or a 403
    assert passed.status_code == 409
    assert _code(passed) in ("no_lead", "stale")


# -- POST /api/desktop/proof (batch 3) ------------------------------------------------------------------------------------------------------------
# The route is PUBLIC (`credentials never resolved`) and exists only in the desktop sidecar, and only when the shell wrote its secret BEFORE the app
# was built (the router is mounted by `desktop_proof.configured()`). So the secret is made here, before `real_door` is built, and cleared after.

PROOF_DESKTOP = {
    **SETTINGS["desktop"],
    "_proof_router": True,
}  # the proof route is mounted only when the shell's secret exists as the app is built
LIMITED = (
    "builder key",
    "gate-sync key",
    "reader key",
    "viewer key",
    "host key",
    "terminal login",
)  # refused by the guard, even on a public route


@pytest.fixture
def proof_secret():  # type: ignore[no-untyped-def]
    """The shell's secret (made here, never printed) AND the route's process-global rate bucket: another test (`test_desktop_proof.py`) may leave it
    empty, so it is saved, filled for this test and put back after (it refills at `RATE_PER_S` a second, from `_bucket[1]`)."""
    saved = list(desktop_proof._bucket)  # noqa: SLF001
    desktop_proof._bucket[0], desktop_proof._bucket[1] = (
        float(desktop_proof.RATE_PER_S),
        time.monotonic(),
    )  # noqa: SLF001
    desktop_proof.set_material(os.urandom(desktop_proof.SECRET_LEN + desktop_proof.START_ID_LEN))
    yield
    desktop_proof.clear_material()
    desktop_proof._bucket[0], desktop_proof._bucket[1] = saved  # noqa: SLF001


def _proof_sender(door, host=None):  # type: ignore[no-untyped-def]
    port = door.state.settings.port
    headers = {"host": host or f"localhost:{port}"}
    return lambda c: c.post(
        "/api/desktop/proof",
        json={"challenge": "ab" * desktop_proof.CHALLENGE_LEN},
        headers=headers,
    )


@pytest.mark.parametrize("real_door", [PROOF_DESKTOP], ids=["desktop"], indirect=True)
def test_the_desktop_proof_refuses_the_limited_keys_and_answers_everyone_else(
    proof_secret, real_door
) -> None:  # type: ignore[no-untyped-def]
    """POST /api/desktop/proof (desktop setting). The builder, gate-sync, reader and viewer keys are `forbidden`, a host key `host_not_allowed`
    and a terminal login `pairing_not_allowed`: the guard refuses a limited credential even on a public route. Every other caller, nobody
    included (credentials are never resolved; an ordinary probe is `anonymous`), gets the route's own answer: the shell's proof of the secret."""
    door = real_door
    owner = door.session(OWNER_ID, "admin")
    who = _classes(door, owner)
    send = _proof_sender(door)
    refused = {k: v for k, v in who.items() if k in LIMITED}
    _denied(send, refused, 403, {})
    open_to = {"anonymous": door.anonymous(), "owner": owner} | {
        k: v for k, v in who.items() if k not in LIMITED
    }
    challenge = bytes.fromhex("ab" * desktop_proof.CHALLENGE_LEN)
    expected = desktop_proof.proof_for(door.state.settings.port, challenge).hex()
    for name, client in open_to.items():
        got = send(client)
        assert got.status_code == 200, name
        same = got.json()["proof"] == expected  # a variable first: an assert never prints the proof
        assert same, name


@pytest.mark.parametrize("real_door", [PROOF_DESKTOP], ids=["desktop"], indirect=True)
def test_the_desktop_proof_answers_the_loopback_name_only(proof_secret, real_door) -> None:  # type: ignore[no-untyped-def]
    """The route's own refusal AFTER the door: a request that came by another ALLOWED name (the guard lets `api`, a name of the compose network,
    through; the Tailscale name the owner shares the app under is the same case) is `not_found` (404), before it takes a token. A name the guard
    does not allow never reaches the route: it is `origin_forbidden` (403)."""
    door = real_door
    other = _proof_sender(door, "api")
    stranger = _proof_sender(door, "mac.tail1234.ts.net")(door.anonymous())
    assert stranger.status_code == 403
    assert _code(stranger) == "origin_forbidden"
    got = other(door.anonymous())
    assert got.status_code == 404
    assert _code(got) == "not_found"


@pytest.mark.parametrize("real_door", [SETTINGS["service"]], ids=["service"], indirect=True)
def test_the_desktop_proof_is_absent_in_the_service_profile(real_door) -> None:  # type: ignore[no-untyped-def]
    """route-access.txt: `service-table kind=absent` for POST /api/desktop/proof: the service profile has no such route, for anybody."""
    door = real_door
    owner = door.session(OWNER_ID, "admin")
    who = {"anonymous": door.anonymous(), "owner": owner} | _classes(door, owner)
    _denied(_proof_sender(door), who, 404, "not_found")
