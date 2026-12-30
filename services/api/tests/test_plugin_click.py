"""CL-854: a plugin writes in a person's name only while that person's click on it runs. Through the
real door: a real login, the loader's own guard, `ctx.comment` and `ctx.host_task` as they are."""

import json
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from owner_id import OWNER_ID
from roles_stand import roles_off
from starting_point import StartingPoint, same_login
from test_plugins import make_plugin

PROJECT = "crewhub-loops"
NO_CLICK = "A plugin can do this only while the click of a person runs."
OTHER_NAME = "A plugin can do this only in the name of the person who clicked."
ONLY_READ = "A plugin can comment only when the person changes something, not on opening a page."
OTHER_PROJECT = "A plugin can comment only in the project where the person clicked."
TASK, VALUES = "twg.bitbucket.prs", {"workspace": "ws", "repo": "repo"}

METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]

CODE = """
import asyncio, contextvars, threading
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any
import click_box as box
from fastapi import BackgroundTasks, Depends

def register(ctx):
    P = Annotated[Any, Depends(ctx.person)]
    def write(what, ref, person):
        if what == "comment":
            return str(ctx.comment(ref, actor_id=person.id, text="x")["id"])
        return ctx.host_task(box.task, box.values, asked_by=person)["id"]
    def told(what, ref, person):
        try:
            write(what, ref, person)
            box.out.append("written")
        except Exception as error:
            box.out.append(getattr(error, "message", "") or repr(error))
        box.done.set()
    def later(what, ref, person):
        box.go.wait(10)
        told(what, ref, person)
    ctx.every(3600, lambda: told(box.what, box.ref, box.person))

    @ctx.router.post("/tickets/{ref}/say/{what}")
    def say(ref: str, what: str, principal: P, other: bool = False, meet: bool = False):
        if meet:
            box.meet.wait(10)
        box.within()
        return {"id": write(what, ref, box.person if other else principal)}

    @ctx.router.post("/tickets/{ref}/say-async/{what}")
    async def say_async(ref: str, what: str, principal: P):
        return {"id": write(what, ref, principal)}

    @ctx.router.api_route("/tickets/{ref}/by/{what}", methods=box.methods)
    def by(ref: str, what: str, principal: P):
        return {"id": write(what, ref, principal)}

    @ctx.router.post("/projects/{slug}/say-on/{ticket}")
    def say_on(slug: str, ticket: str, principal: P):
        return {"id": write("comment", ticket, principal)}

    @ctx.router.post("/tickets/{ref}/hold")
    def hold(ref: str, principal: P):
        box.inside.set()
        box.leave.wait(10)

    @ctx.router.post("/tickets/{ref}/start/{kind}/{what}")
    async def start(ref: str, kind: str, what: str, principal: P, tasks: BackgroundTasks):
        args = (what, ref, principal)
        if kind == "thread":
            threading.Thread(target=later, args=args).start()
        elif kind == "copied":
            threading.Thread(target=contextvars.copy_context().run, args=(later, *args)).start()
        elif kind == "pool":
            box.pool.submit(later, *args)
        elif kind == "background":
            tasks.add_task(later, *args)
        elif kind == "task":
            box.kept = asyncio.create_task(asyncio.to_thread(later, *args))

    @ctx.router.post("/tickets/{ref}/busy/{what}")
    def busy(ref: str, what: str, principal: P):
        run = contextvars.copy_context().run
        threading.Thread(target=run, args=(told, what, ref, principal)).start()
        box.began.wait(10)
"""


def door_settings(tmp_path: Path) -> dict[str, Any]:
    plugins = tmp_path / "plugins"
    for name in ("demo", "second"):
        folder = make_plugin(plugins, name, f"CREATE TABLE p_{name}_notes (text TEXT);", CODE)
        told = json.loads((folder / "plugin.json").read_text())
        told["requires"] = {"hooks": ">=2.1.0 <3.0.0"}
        told["commands"], told["hostTasks"] = ["comment.create", "host_task.ask"], [TASK]
        (folder / "plugin.json").write_text(json.dumps(told))
    sys.modules["click_box"] = box = ModuleType("click_box")
    box.methods = METHODS  # type: ignore[attr-defined]
    return {"plugins_dir": plugins}


START = StartingPoint[tuple[Any, Any, str]]()


class World:
    def __init__(self, door: Any, box: Any) -> None:
        self.door, self.box = door, box
        owner, ada, self.ref = START.reach(door.db, self.prepare, of=door.app)
        self.owner, self.ada = door.anonymous(), door.anonymous()
        same_login(owner, self.owner)
        same_login(ada, self.ada)

    def prepare(self) -> tuple[Any, Any, str]:
        self.owner = self.door.session(OWNER_ID)
        ada = self.door.session("ada", "member")
        roles_off(self.door.db)  # a plugin of somebody else goes on only while they are off
        self.switch(True)
        made = self.send(
            self.owner, "/api/tickets", {"project": PROJECT, "title": "T", "kind": "task"}
        )
        HostKeys(self.door.db).enroll("mac-a", host_key_digest("k" * 43), local=True)
        return self.owner, ada, made.json()["ticket"]["key"]

    def send(self, who: Any, path: str, body: Any = None, method: str = "POST") -> Any:
        return who.request(method, path, json=body, headers={"origin": self.door.origin})

    def switch(self, on: bool, plugin: str = "demo", project: str = PROJECT) -> None:
        listed = self.owner.get(f"/api/plugins?project={project}").json()["plugins"]
        body = {
            "enabled": on,
            "revision": next(p["revision"] for p in listed if p["id"] == plugin),
        }
        path = f"/api/projects/{project}/plugins/{plugin}"
        done = self.send(self.owner, path, body, "PUT")
        assert done.status_code == 200, done.text

    def click(self, who: Any, path: str) -> Any:
        return self.send(who, f"/api/plugins/demo/tickets/{self.ref}/{path}")

    def written(self) -> list[tuple[str, str]]:
        """Who wrote what, as it stands in the database."""
        said = self.door.db.query("SELECT author_id AS who FROM comments ORDER BY created_at, id")
        asked = self.door.db.query("SELECT asked_by AS who FROM host_tasks")
        return [("comment", r["who"]) for r in said] + [("host_task", r["who"]) for r in asked]


@pytest.fixture
def world(real_door: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    box: Any = sys.modules["click_box"]
    for name in ("go", "done", "inside", "leave", "began"):
        setattr(box, name, threading.Event())
    box.out, box.meet, box.within = [], threading.Barrier(2), lambda: None
    box.task, box.values, box.pool = TASK, VALUES, ThreadPoolExecutor(1)
    yield World(real_door, box)
    box.go.set()
    box.leave.set()
    box.pool.shutdown()


WHAT = pytest.mark.parametrize("what", ["comment", "host_task"])


@WHAT
@pytest.mark.parametrize("road", ["say", "say-async"])
def test_a_click_writes_as_the_person_who_clicked(world: World, road: str, what: str) -> None:
    done = world.click(world.ada, f"{road}/{what}")
    assert done.status_code == 200, done.text
    assert world.written() == [(what, "ada")]


@WHAT
def test_a_click_cannot_write_as_somebody_else(world: World, what: str) -> None:
    from crewhub_loops.auth.deps import Principal

    world.box.person = Principal(OWNER_ID, "user", "Owner", "session", role="admin")
    refused = world.click(world.ada, f"say/{what}?other=true")
    assert (refused.status_code, refused.json()["error"]["message"]) == (403, OTHER_NAME)
    assert world.written() == []


@WHAT
def test_a_timer_has_no_click(world: World, what: str) -> None:
    from crewhub_loops.auth.deps import Principal

    world.box.what, world.box.ref = what, world.ref
    world.box.person = Principal(OWNER_ID, "user", "Owner", "session", role="admin")
    tick = next(fn for plugin, _, fn in world.door.plugin_timers() if plugin == "demo")
    tick()
    assert (world.box.out, world.written()) == ([NO_CLICK], [])


@WHAT
def test_the_click_of_another_plugin_is_no_click(world: World, what: str) -> None:
    from crewhub_loops.auth.deps import Principal

    world.switch(True, "second")
    ada = Principal("ada", "user", "Ada", "session", role="member")
    second = world.door.services["plugins"].get("second").context

    def within() -> None:
        if what == "comment":
            second.comment(world.ref, actor_id="ada", text="x")
        else:
            second.host_task(TASK, VALUES, asked_by=ada)

    world.box.within = within
    refused = world.click(world.ada, f"say/{what}")
    assert (refused.status_code, refused.json()["error"]["message"]) == (403, NO_CLICK)
    assert world.written() == []


@WHAT
def test_a_plugin_switched_off_during_the_click_writes_nothing(world: World, what: str) -> None:
    world.box.within = lambda: world.switch(False)
    refused = world.click(world.ada, f"say/{what}")
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "plugin_off")
    assert world.written() == []


@WHAT
def test_two_clicks_at_once_stay_apart(world: World, what: str) -> None:
    rounds = 10
    with ThreadPoolExecutor(2) as pool:
        for _ in range(rounds):
            both = [
                pool.submit(world.click, who, f"say/{what}?meet=true")
                for who in (world.owner, world.ada)
            ]
            assert [one.result().status_code for one in both] == [200, 200]
    names = [who for _, who in world.written()]
    if what == "comment":
        assert (names.count(OWNER_ID), names.count("ada")) == (rounds, rounds)
    else:  # one task of a kind is open at a time: the second click gets the first one's
        assert len(names) == 1 and names[0] in (OWNER_ID, "ada")


@WHAT
@pytest.mark.parametrize("again", [False, True])
@pytest.mark.parametrize("kind", ["thread", "copied", "pool", "background", "task"])
def test_work_that_goes_on_after_the_click_writes_nothing(
    world: World, kind: str, again: bool, what: str
) -> None:
    """`again`: the same person has a new click open at that moment. It is another click."""
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(world.click, world.ada, f"start/{kind}/{what}")
        if kind != "background":  # the test client gives the answer only after that one
            assert first.result().status_code == 200
        if again:
            second = pool.submit(world.click, world.ada, "hold")
            assert world.box.inside.wait(10)
        world.box.go.set()
        assert world.box.done.wait(10)
        world.box.leave.set()
        assert first.result().status_code == 200
        assert not again or second.result().status_code == 200
    assert (world.box.out, world.written()) == ([NO_CLICK], [])


@WHAT
def test_a_write_that_is_busy_when_the_click_ends_is_taken_back(
    world: World, what: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewhub_loops.plugins import context

    ended = threading.Event()
    module, name = (
        (context.comments, "create_comment_in_tx")
        if what == "comment"
        else (context.host_tasks, "ask_tx")
    )
    make = getattr(module, name)

    def slow(*args: Any, **more: Any) -> Any:
        made = make(*args, **more)
        world.box.began.set()
        assert ended.wait(10)
        return made

    monkeypatch.setattr(module, name, slow)
    assert world.click(world.ada, f"busy/{what}").status_code == 200
    ended.set()
    assert world.box.done.wait(10)
    assert (world.box.out, world.written()) == ([NO_CLICK], [])
    monkeypatch.undo()
    assert world.click(world.ada, f"say/{what}").status_code == 200


@pytest.mark.parametrize("what", ["comment", "host_task"])
@pytest.mark.parametrize("method", METHODS)
def test_a_comment_needs_a_request_that_changes_something(
    world: World, method: str, what: str
) -> None:
    """A task may also be asked when a page is opened: Bitbucket does."""
    done = world.send(world.ada, f"/api/plugins/demo/tickets/{world.ref}/by/{what}", method=method)
    if (method, what) == ("GET", "comment"):
        assert (done.status_code, done.json()["error"]["message"]) == (403, ONLY_READ)
        assert world.written() == []
    else:
        assert done.status_code == 200, done.text
        assert world.written() == [(what, "ada")]


def test_a_comment_stays_in_the_project_that_was_clicked(world: World) -> None:
    world.switch(True, project="acme-ops")  # on in both
    for project, status in ((PROJECT, 200), ("acme-ops", 403)):
        done = world.send(world.owner, f"/api/plugins/demo/projects/{project}/say-on/{world.ref}")
        assert done.status_code == status, done.text
    assert done.json()["error"]["message"] == OTHER_PROJECT
    assert world.written() == [("comment", OWNER_ID)]


def test_the_click_knows_its_road(world: World) -> None:
    from crewhub_loops.plugins import click

    seen: list[Any] = []
    world.box.within = lambda: seen.append(click.running("demo", "ada"))
    assert world.click(world.ada, "say/comment").status_code == 200
    project = world.door.db.query_one("SELECT id FROM projects WHERE slug = ?", (PROJECT,))["id"]
    (one,) = seen
    assert (one.method, one.path) == ("POST", "/tickets/{ref}/say/{what}")
    assert (one.who, one.plugin, one.projects, one.ended) == ("ada", "demo", (project,), True)


def test_a_refused_click_is_no_click(world: World) -> None:
    world.switch(False)
    assert world.click(world.ada, "say/comment").json()["error"]["code"] == "plugin_off"
    signed_out = world.door._client()
    assert world.click(signed_out, "say/comment").status_code == 401
    assert world.written() == []
