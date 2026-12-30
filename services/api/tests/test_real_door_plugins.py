"""CL-610.9 (plugins): the plugin WRITE routes through the real door, with `real_door` (nothing overridden) and `door_checks`. One table (`ROUTES`) says, per
route, how its state is made by the PRODUCT's own routes or domain functions (no SQL row), how it is called, who it is open to, the real code of each class
it refuses and what a success is; `door_checks.check_route` reads it in the halves `keys`, `refused`, `owner`, `member` and `another admin`: no credential
is 401; every class the route is not open to is 403 with its real code; every class it IS open to succeeds on a state of its own.

Who each is open to: docs/route-access.txt AND the plugin's own code (a guard line is not the whole decision). Every plugin route has the loader's guard: a
signed-in PERSON (an agent key is refused: `forbidden`), and, where the path names a project or a ticket, the plugin must be ON there (`plugin_off`, 409,
shown in its own test). Then the plugin decides: `hello` lets any person write; `bitbucket` asks a human admin for the repository of a project
(its refresh is open to any person; CL-768: there is no machine to choose); `git` asks a human admin for its refresh (its older-commits search is open to any person). The secrets routes and the project's plugin switch are a human admin's (`require_human_admin` in the route / the domain).

NOTHING HERE REACHES THE NETWORK, GIT, SSH, A MACHINE OR A PROCESS. The `git` and `bitbucket` plugins have no network, git, ssh or subprocess call of their own:
what they reach is `ctx.host_task`, which queues a task for an enrolled MACHINE. A module-wide guard (`_no_outside_work`, active from before the app is built
to the end of the module) replaces every function those plugins can reach, and any that the process could use to leave it, with a fake that FAILS the test
when it is called; the routes below stop before any of them (no coupled repository, no repository), which the PR names per route.

NO BACKGROUND WORK EITHER. The door world schedules no plugin timer (conftest: `start_plugin_timers` is replaced; the git plugin's `ctx.every` tick is
registered and never run), and the shared door guard (`_door_guard` in conftest.py, tests/nothing_starts.py) fails any test of this module that calls a process
starter or leaves a thread, a task or a queued job behind.

The secrets are generated here (`secrets.token_urlsafe`), never printed and never in an asserted expression. No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import os
import secrets
import shutil
from pathlib import Path

import pytest

from door_checks import (
    EXTRA_KEYS,
    PROJECT_LEAD,
    Route,
    check_route,
    denied,
    door_cases,
    half_door,
    new_ticket,
)
from roles_stand import roles_off
from sdk2_context import seed_secret_owner

ROOT = Path(__file__).resolve().parents[3]
PROJECT = "/api/projects/crewhub-loops"
SECRET = secrets.token_urlsafe(24)  # made here: never printed, never in an asserted expression
HUMAN_ADMINS = ("another admin",)  # the owner is a caller of the successes too
ANY_HUMAN = ("member", "another admin")

# Every function the plugin routes could use to leave the process, replaced by a fake that fails the test when it is called (`_no_outside_work`).
NEVER_CALLED = (
    "crewhub_loops.plugins.context.ContextBase.host_task",  # asks an enrolled machine for a task (the only way `git` and `bitbucket` reach one)
    "crewhub_loops.domain.host_tasks.ask",  # what `host_task` calls: the row a machine would pick up
    "crewhub_loops.domain.host_tasks.ask_tx",  # the same, inside a transaction
    "crewhub_loops.plugins.context.ContextBase.http",  # a plugin's HTTP client
    "crewhub_loops.plugins.http.plugin_client",  # the client itself
    "crewhub_loops.plugins.context.plugin_client",  # the SAME function, as `plugins/context.py` captured it by name (`from ... import plugin_client`)
    "socket.socket.connect",  # every outgoing connection (git, ssh, http, a machine)
    "socket.socket.connect_ex",
    "socket.create_connection",
)
CALLS: list[str] = []


@pytest.fixture(autouse=True, scope="module")
def _no_outside_work():  # type: ignore[no-untyped-def]
    """From before the app is built to the end of the module: every function of `NEVER_CALLED` is a fake that records the call and fails it."""

    def fake(name):  # type: ignore[no-untyped-def]
        def refuse(*args, **kwargs):  # type: ignore[no-untyped-def]
            CALLS.append(name)
            raise AssertionError(f"{name} was called: a plugin route reached outside work")

        return refuse

    CALLS.clear()
    with pytest.MonkeyPatch.context() as mp:
        for name in NEVER_CALLED:
            mp.setattr(name, fake(name))
        yield
    assert not CALLS


@pytest.fixture(autouse=True)
def _nothing_was_called():  # type: ignore[no-untyped-def]
    """After every test: none of the fakes was called (a call that a route swallowed would still show here)."""
    yield
    assert not CALLS


def door_settings(tmp_path):  # type: ignore[no-untyped-def]
    """Load the shipped plugins and prepare the test store for retained inventory."""
    plugins = tmp_path / "plugins"
    for name in ("hello", "git", "bitbucket"):
        shutil.copytree(
            ROOT / "plugins" / name, plugins / name, ignore=shutil.ignore_patterns("__pycache__")
        )
    key = tmp_path / "plugin-secrets.key"
    key.write_bytes(os.urandom(32))
    key.chmod(0o400)
    return {"plugins_dir": plugins, "plugin_secrets_key_file": key}


def _switch(owner, o, plugin, slug="crewhub-loops", enabled=True):  # type: ignore[no-untyped-def]
    """The plugin switched for the project by the product's `PUT /api/projects/{slug}/plugins/{id}`, on the revision the product shows."""
    seen = owner.get(f"/api/plugins?project={slug}").json()["plugins"]
    revision = next(p["revision"] for p in seen if p["id"] == plugin)
    done = owner.put(
        f"/api/projects/{slug}/plugins/{plugin}",
        json={"enabled": enabled, "revision": revision},
        headers=o,
    )
    assert done.status_code == 200, (done.status_code, done.text[:200])


def _on(plugin):  # type: ignore[no-untyped-def]
    """A state maker: the plugin is ON in the seeded project; n empty states."""

    def make(door, owner, o, n):  # type: ignore[no-untyped-def]
        _switch(owner, o, plugin)
        return [{} for _ in range(n)]

    return make


def _on_without_roles(plugin):  # type: ignore[no-untyped-def]
    """`_on`, while the project roles are off."""

    def make(door, owner, o, n):  # type: ignore[no-untyped-def]
        roles_off(door.db)
        return _on(plugin)(door, owner, o, n)

    return make


def _ticketed(plugin):  # type: ignore[no-untyped-def]
    """The plugin ON and n tickets of the seeded project (made by the product's `POST /api/tickets`)."""

    def make(door, owner, o, n):  # type: ignore[no-untyped-def]
        _switch(owner, o, plugin)
        return [{"ref": new_ticket(owner, o, f"T{i}")["key"]} for i in range(n)]

    return make


def _vault_set(door, owner, o, n):  # type: ignore[no-untyped-def]
    """The secret `vault/token` set by the product's `PUT /api/plugins/vault/secrets/token` (the owner)."""
    done = owner.put("/api/plugins/vault/secrets/token", json={"value": SECRET}, headers=o)
    assert done.status_code == 200
    return [{} for _ in range(n)]


def _no_secret(response):  # type: ignore[no-untyped-def]
    """The answer never carries the value (checked here, so the secret is in no asserted expression)."""
    leaked = SECRET in response.text
    return not leaked


def _greeting_is(text):  # type: ignore[no-untyped-def]
    return lambda owner, s: (
        owner.get("/api/plugins/hello/projects/crewhub-loops/greeting").json()["text"] == text
    )


ROUTES: dict[str, Route] = {
    "bitbucket-repo": Route(
        _on("bitbucket"),
        lambda c, o, s: c.put(
            "/api/plugins/bitbucket/projects/crewhub-loops/repo",
            json={"workspace": "ws", "repo": "ra"},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: (
            owner.get("/api/plugins/bitbucket/projects/crewhub-loops/repo").json()["repo"]["repo"]
            == "ra"
        ),
    ),
    "bitbucket-refresh": Route(  # no repository is coupled: the route asks nothing and shows the view
        _on("bitbucket"),
        lambda c, o, s: c.post("/api/plugins/bitbucket/projects/crewhub-loops/refresh", headers=o),
        open_to=ANY_HUMAN,
        check=lambda response: response.json()["taskOpen"] is False,
    ),
    "git-refresh": Route(  # an admin's; the project has no repository, so nothing is asked of a machine
        _on("git"),
        lambda c, o, s: c.post("/api/plugins/git/projects/crewhub-loops/refresh", headers=o),
        open_to=HUMAN_ADMINS,
    ),
    "git-search": Route(  # stops at the route's own first refusal after the door: the project has no repository to search (409 `conflict`)
        _ticketed("git"),
        lambda c, o, s: c.post(
            f"/api/plugins/git/projects/crewhub-loops/tickets/{s['ref']}/git/search", headers=o
        ),
        success=409,
        success_code="conflict",
        open_to=ANY_HUMAN,
    ),
    "hello-greeting": Route(  # to configure a project is for an admin
        _on("hello"),
        lambda c, o, s: c.put(
            "/api/plugins/hello/projects/crewhub-loops/greeting", json={"text": "Hi"}, headers=o
        ),
        open_to=HUMAN_ADMINS,
        after=_greeting_is("Hi"),
    ),
    "hello-greeting, roles off": Route(
        _on_without_roles("hello"),
        lambda c, o, s: c.put(
            "/api/plugins/hello/projects/crewhub-loops/greeting", json={"text": "Hi"}, headers=o
        ),
        open_to=ANY_HUMAN,
        after=_greeting_is("Hi"),
    ),
    "hello-say": Route(
        _ticketed("hello"),
        lambda c, o, s: c.post(f"/api/plugins/hello/tickets/{s['ref']}/say-hello", headers=o),
        success=201,
        open_to=ANY_HUMAN,
    ),
    "secret-set": Route(
        _on("hello"),
        lambda c, o, s: c.put(
            "/api/plugins/vault/secrets/token", json={"value": SECRET}, headers=o
        ),
        open_to=HUMAN_ADMINS,
        check=_no_secret,
    ),
    "secret-remove": Route(
        _vault_set,
        lambda c, o, s: c.delete("/api/plugins/vault/secrets/token", headers=o),
        open_to=HUMAN_ADMINS,
        check=_no_secret,
    ),
    "project-switch": Route(  # part A showed it for `hello`; here for `bitbucket`
        _on("hello"),
        lambda c, o, s: c.put(
            f"{PROJECT}/plugins/bitbucket", json={"enabled": True, "revision": 0}, headers=o
        ),
        open_to=HUMAN_ADMINS,
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_a_plugin_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    seed_secret_owner(real_door.state)
    check_route(real_door, ROUTES[name], half)


@pytest.mark.parametrize("name", list(ROUTES))
def test_no_agent_has_a_door_into_a_plugin(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """A plugin's route is a person's: the project's own lead, the crewhub lead's ordinary key, an operator and an agent holding the project-administration
    right are refused with 403 `forbidden`, whatever the plugin."""
    route = ROUTES[name]
    seed_secret_owner(real_door.state)
    owner, origin, _ = half_door(real_door, "owner")
    identities = {
        "project lead": real_door.key(PROJECT_LEAD, "lead"),
        "crewhub lead key": EXTRA_KEYS["crewhub lead key"](real_door, owner, origin),
        "operator key": EXTRA_KEYS["operator key"](real_door, owner, origin),
        "project admin key": EXTRA_KEYS["project admin key"](real_door, owner, origin),
    }
    states = route.make(real_door, owner, origin, len(identities))
    for (who, client), state in zip(identities.items(), states, strict=True):
        denied(lambda c, s=state: route.send(c, origin, s), {who: client}, 403, "forbidden")


@pytest.mark.parametrize(
    "name",
    [
        "bitbucket-repo",
        "bitbucket-refresh",
        "git-refresh",
        "git-search",
        "hello-greeting",
        "hello-say",
    ],
)
def test_a_plugin_that_is_off_for_the_project_answers_409_to_a_person(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """The loader's guard: the same route, the plugin OFF for the project (the product's own switch turns it off), is 409 `plugin_off` for the owner."""
    route = ROUTES[name]
    seed_secret_owner(real_door.state)
    owner, origin, _ = half_door(real_door, "owner")
    state = route.make(real_door, owner, origin, 1)[0]
    plugin = name.split("-")[0]
    _switch(owner, origin, plugin, enabled=False)
    got = route.send(owner, origin, state)
    assert got.status_code == 409
    assert got.json()["error"]["code"] == "plugin_off"


def test_the_world_schedules_no_plugin_timer(real_door) -> None:  # type: ignore[no-untyped-def]
    """The git plugin REGISTERS a `ctx.every` tick; the door world schedules none of it (conftest replaces `start_plugin_timers`)."""
    registry = real_door.services["plugins"]
    assert any(plugin == "git" for plugin, _seconds, _fn in real_door.plugin_timers())
    assert registry.timers == []  # nothing was scheduled when the app started
