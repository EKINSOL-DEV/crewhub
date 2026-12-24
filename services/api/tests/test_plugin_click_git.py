"""CL-854: the one exception to "only while a click runs": the timer of our own Git asks this
computer for its own fixed tasks. The package decides that, not its name."""

import asyncio
import json
import shutil
import sys
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.db.connection import commit_guard
from crewhub_loops.plugins import bundled, click, loader_state
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.loader import (
    _load_module,
    read_manifest,
    start_plugin_timers,
    stop_plugin_timers,
)
from owner_id import OWNER_ID
from sdk2_context import clicked

ROOT = Path(__file__).resolve().parents[3]
PROJECT = "crewhub-loops"
OWNER = Principal(OWNER_ID, "user", "Owner", "session", role="admin")
ADA = Principal("ada", "user", "Ada", "session", role="admin")
REPO = {"owner": "acme", "repo": "tiny"}
OTHER_REPOSITORY = "only about a repository of the project where the person clicked"
TIMER = {"git.gh.commits", "git.gh.prs", "git.gh.issues", "git.gh.rate"}


def door_settings(tmp_path: Path) -> dict[str, Any]:
    return {"plugins_dir": ROOT / "plugins"}  # the program's own folder: only there is it ours


class World:
    def __init__(self, door: Any) -> None:
        self.door, self.db = door, door.db
        self.owner = door.session(OWNER_ID)
        door.session("ada")
        self.ctx = door.services["plugins"].get("git").context
        self.project = self.db.query_one("SELECT id FROM projects WHERE slug = ?", (PROJECT,))["id"]
        HostKeys(self.db).enroll("mac-a", host_key_digest("k" * 43), local=True)
        self.sql("DELETE FROM project_repos")
        self.sql(
            "INSERT INTO project_repos (id, project_id, owner, name, default_branch, position,"
            " created_at, updated_at) VALUES ('rp_1', ?, 'acme', 'tiny', 'main', 1, 't', 't')",
            self.project,
        )
        self.switch(True)

    def sql(self, text: str, *params: Any) -> None:
        with self.db.write() as conn:
            conn.execute(text, params)

    def switch(self, on: bool) -> None:
        listed = self.owner.get(f"/api/plugins?project={PROJECT}").json()["plugins"]
        body = {"enabled": on, "revision": next(p["revision"] for p in listed if p["id"] == "git")}
        path = f"/api/projects/{PROJECT}/plugins/git"
        done = self.owner.put(path, json=body, headers={"origin": self.door.origin})
        assert done.status_code == 200, done.text

    def on_timer(self, task: str, values: dict[str, str], person: Principal = OWNER) -> None:
        click.run_timer("git", lambda: self.ctx.host_task(task, values, asked_by=person))

    def asked(self) -> list[tuple[str, str]]:
        rows = self.db.query("SELECT task, asked_by FROM host_tasks ORDER BY task")
        return [(r["task"], r["asked_by"]) for r in rows]


@pytest.fixture
def world(real_door: Any) -> World:
    return World(real_door)


def test_the_tick_of_git_asks_as_before(world: World) -> None:
    tick = next(fn for plugin, _, fn in world.door.plugin_timers() if plugin == "git")
    tick()
    assert world.asked() == [("git.gh.rate", OWNER_ID)]
    world.on_timer("git.gh.prs", REPO)
    world.on_timer("git.gh.issues", REPO)
    world.on_timer("git.gh.commits", {**REPO, "branch": "main", "page": "1"})
    assert {task for task, _ in world.asked()} == TIMER


@pytest.mark.parametrize(
    "case", ["another task", "another person", "another repository", "retired", "off", "no timer"]
)
def test_nothing_else_goes_through_without_a_click(world: World, case: str) -> None:
    task, values, person = "git.gh.prs", REPO, OWNER
    if case == "another task":
        task, values = "git.gh.search", {**REPO, "key": "CL-1"}
    elif case == "another person":
        person = ADA
    elif case == "another repository":
        values = {**REPO, "repo": "secret"}
    elif case == "retired":
        world.sql("UPDATE project_repos SET retired_at = 't'")
    elif case == "off":
        world.switch(False)
    with pytest.raises(ApiError) as refused:
        if case == "no timer":
            world.ctx.host_task(task, values, asked_by=person)
        else:
            world.on_timer(task, values, person)
    assert (refused.value.status, refused.value.message) == (403, click.NO_CLICK)
    assert world.asked() == []


def test_only_the_package_that_came_with_crewhub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ours = ROOT / "plugins" / "git"
    manifest = read_manifest(ours)
    assert bundled.timer_tasks(ours, manifest) == TIMER == bundled.TIMER_TASKS["git"]
    assert not bundled.is_bundled(ours, manifest)  # it is no built-in
    hello = ROOT / "plugins" / "hello"
    assert not bundled.timer_tasks(hello, read_manifest(hello))

    program = tmp_path / "plugins"
    skip = shutil.ignore_patterns("__pycache__")
    folder = Path(shutil.copytree(ours, program / "git", ignore=skip))
    listed = json.loads((ROOT / "plugins" / "bundled.json").read_text())
    told = program / "bundled.json"
    told.write_text(json.dumps(listed))
    assert not bundled.timer_tasks(folder, manifest)  # the same files, not the program's folder
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    assert bundled.timer_tasks(folder, manifest) == TIMER
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "plugin.cpython-313.pyc").write_bytes(b"x")  # Python's own
    assert bundled.timer_tasks(folder, manifest) == TIMER
    listed["plugins"] = [p for p in listed["plugins"] if p["id"] != "git"]
    without = json.dumps(listed)
    told.write_text(without)
    assert not bundled.timer_tasks(folder, manifest)
    shutil.copy(ROOT / "plugins" / "bundled.json", told)
    code = folder / "plugin.py"
    code.write_text(code.read_text() + "# one line more\n")
    assert not bundled.timer_tasks(folder, manifest)


@pytest.mark.parametrize("changed", [False, True])
def test_the_package_is_read_again_before_its_timers_start(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    program = tmp_path / "plugins"
    skip = shutil.ignore_patterns("__pycache__")
    folder = Path(shutil.copytree(ROOT / "plugins" / "git", program / "git", ignore=skip))
    shutil.copy(ROOT / "plugins" / "bundled.json", program)
    if changed:  # after its code was loaded
        (folder / "plugin.py").write_text("# another one\n")
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    # the app is shared by this file: put back what a changed package takes away
    monkeypatch.setitem(loader_state._TABLE, world.ctx, loader_state.of(world.ctx))
    registry = world.door.services["plugins"]

    async def start() -> None:
        start_plugin_timers(registry)
        await stop_plugin_timers(registry)

    asyncio.run(start())
    if changed:
        with pytest.raises(ApiError, match=click.NO_CLICK):
            world.on_timer("git.gh.prs", REPO)
    else:
        world.on_timer("git.gh.prs", REPO)
    assert len(world.asked()) == (0 if changed else 1)


def test_the_timer_of_another_plugin_gets_nothing_through_git(world: World) -> None:
    """Also with Git's own `ctx`: no task, and no comment. Nor does Git's timer comment."""
    ref = world.db.query_one(
        "SELECT p.key || '-' || t.number AS ref FROM tickets t"
        " JOIN projects p ON p.id = t.project_id WHERE p.id = ?",
        (world.project,),
    )["ref"]
    count = "SELECT count(*) AS n FROM comments"
    before = world.db.query_one(count)["n"]
    for task, values in (
        ("git.gh.prs", REPO),
        ("git.gh.rate", {}),
        ("git.gh.search", {**REPO, "key": "CL-1"}),
    ):
        with pytest.raises(ApiError, match=click.NO_CLICK):
            click.run_timer("hello", partial(world.ctx.host_task, task, values, asked_by=OWNER))
    for plugin in ("hello", "git"):
        with pytest.raises(PluginError, match="does not declare the command comment.create"):
            comment = partial(world.ctx.comment, ref, actor_id=OWNER_ID, text="made up")
            click.run_timer(plugin, comment)
    assert (world.asked(), world.db.query_one(count)["n"]) == ([], before)


def _second(world: World, by: str) -> None:
    """Another project with a repository; `by`: who switched Git on there."""
    world.sql(
        "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
        " SELECT 'pr_x', 'xx', 'XX', 'XX', lead_id, 't', 't' FROM projects WHERE id = ?",
        world.project,
    )
    world.sql(
        "INSERT INTO project_repos (id, project_id, owner, name, default_branch, position,"
        " created_at, updated_at) VALUES ('rp_x', 'pr_x', 'acme', 'other', 'main', 1, 't', 't')"
    )
    if by:
        world.sql("INSERT INTO project_plugins VALUES ('pr_x','git',1,1,'t',?)", by)


@pytest.mark.parametrize("by", ["", "ada"])
def test_a_repository_of_a_project_where_this_person_has_not_switched_git_on(
    world: World, by: str
) -> None:
    _second(world, by)
    with pytest.raises(ApiError):
        world.on_timer("git.gh.prs", {"owner": "acme", "repo": "other"})
    assert world.asked() == []


@pytest.mark.parametrize("where", ["clicked", "other project", "no project", "retired"])
def test_a_click_asks_only_about_a_repository_of_its_project(world: World, where: str) -> None:
    _second(world, OWNER_ID)  # Git is on there too, by the same person
    if where == "retired":
        world.sql("UPDATE project_repos SET retired_at = 't' WHERE id = 'rp_1'")
    repo = {**REPO, "repo": {"other project": "other", "no project": "secret"}.get(where, "tiny")}
    commits = {**repo, "branch": "main", "page": "1"}
    asks = {
        "git.gh.commits": commits,
        "git.gh.issues": repo,
        "git.gh.prs": repo,
        "git.gh.search": {**repo, "key": "CL-1"},
    }
    for task, values in asks.items():
        with clicked("git", OWNER_ID, world.project):
            if where == "clicked":
                world.ctx.host_task(task, values, asked_by=OWNER)
            else:
                with pytest.raises(ApiError, match=OTHER_REPOSITORY) as refused:
                    world.ctx.host_task(task, values, asked_by=OWNER)
                assert refused.value.status == 403
    assert [task for task, _ in world.asked()] == (list(asks) if where == "clicked" else [])


def test_the_allowance_is_not_asked_while_git_is_on_nowhere(world: World) -> None:
    world.switch(False)
    with pytest.raises(ApiError):
        world.on_timer("git.gh.rate", {})
    assert world.asked() == []


def test_the_code_of_the_timer_inside_a_click_is_a_click(world: World) -> None:
    with clicked("git", "ada", world.project), pytest.raises(ApiError):
        world.on_timer("git.gh.prs", REPO)
    assert world.asked() == []


def test_a_click_without_a_project_is_no_click(world: World) -> None:
    now = click.Click(OWNER_ID, "git")
    token = click._current.set(now)
    try:
        with pytest.raises(ApiError):
            world.ctx.host_task("git.gh.prs", REPO, asked_by=OWNER)
    finally:
        click._current.reset(token)
    assert world.asked() == []


def test_a_guard_that_stood_before_the_commit_still_counts(world: World) -> None:
    def no(_: Any) -> None:
        raise ApiError("forbidden", "stood there")

    token = commit_guard.set(no)
    try:
        with clicked("git", OWNER_ID, world.project), pytest.raises(ApiError, match="stood there"):
            world.ctx.host_task("git.gh.prs", REPO, asked_by=OWNER)
    finally:
        commit_guard.reset(token)
    assert world.asked() == []


@pytest.mark.parametrize("name", ["git", "hello"])
def test_our_git_runs_from_its_source_and_leaves_no_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """`hello`, an ordinary plugin, shows that Python would leave one here."""
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    monkeypatch.setattr(sys, "pycache_prefix", None)
    skip = shutil.ignore_patterns("__pycache__")
    folder = Path(shutil.copytree(ROOT / "plugins" / name, tmp_path / name, ignore=skip))
    try:
        _load_module(read_manifest(folder), folder)
    finally:
        sys.modules.pop(loader_state.module_name(name), None)
    assert bool(bundled.python_cache(folder)) == (name == "hello")
