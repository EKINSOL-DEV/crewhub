"""CL-950: what the plugin guide promises of each name on `ctx` (docs/plugins.md, section 3), asked by a
plugin of somebody else. PROMISED is the one list: a field that goes, or gives another answer, is red, and so is
a guide that names other fields. `on_unload` has its tests in test_hooks_loading.py and test_plugin_unload_budget.py."""

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.auth.deps import current_principal
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID
from roles_stand import roles_off
from test_plugins import ADMIN, A, B, app_for, switch

PROJECT = ("id", "slug", "key", "name", "archived_at")
PROMISED: dict[str, tuple[str, ...]] = {
    "project": PROJECT,
    "active_project": PROJECT,
    "ticket": ("id", "key", "project_id", "title", "status", "archived_at"),
    "comment": ("id",),
    "person": ("id", "display_name", "is_admin"),
    "first_repo": ("owner", "name", "default_branch"),
    "enabled_projects": ("id",),
    "this_machine": ("id", "twg_installed"),
    "host_task": ("id", "state", "answer"),
    "host_task_result": ("id", "state", "answer"),
}
READS = ("query", "query_one")
LIMITS = {"commands": 8, "host tasks": 8, "features": 16, "characters": 60, "from": 60, "to": 86400}
GUIDE = (Path(__file__).resolve().parents[3] / "docs/plugins.md").read_text(encoding="utf-8")
MANIFEST: dict[str, Any] = {
    "id": "mine",
    "version": "1.2.3",
    "title": "Of somebody else",
    "sdk": 2,
    "requires": {"hooks": ">=2.1.0 <3.0.0"},
    "commands": ["comment.create", "host_task.ask"],
    "hostTasks": ["twg.bitbucket.prs"],
    "contributes": {"projectTabs": ["one", "two"], "ticketCards": ["card"]},
}
CODE = '''
from typing import Annotated, Any

from fastapi import Depends

from crewhub_loops.api.errors import ApiError


def register(ctx):
    ctx.every(60, lambda: None)
    ctx.every(86400, lambda: None)
    person = Annotated[Any, Depends(ctx.person)]

    def fields(name, value):
        read = value.__getitem__ if hasattr(value, "keys") else lambda f: getattr(value, f)
        return {f: read(f) for f in PROMISED[name]}

    @ctx.router.post("/tickets/{ref}/all")
    def all_names(ref: str, slug: str, principal: person):
        project = ctx.project(slug)
        task = ctx.host_task("twg.bitbucket.prs", {"workspace": "ws", "repo": "ra"}, asked_by=principal)
        return {
            "project": fields("project", project),
            "active_project": fields("active_project", ctx.active_project(project["id"])),
            "ticket": fields("ticket", ctx.ticket(ref)),
            "comment": fields("comment", ctx.comment(ref, actor_id=principal.id, text="hi")),
            "person": fields("person", principal),
            "first_repo": fields("first_repo", ctx.first_repo(project["id"])),
            "enabled_projects": [fields("enabled_projects", p) for p in ctx.enabled_projects(9)],
            "this_machine": fields("this_machine", ctx.this_machine()),
            "host_task": fields("host_task", task),
        }

    @ctx.router.get("/projects/{slug}/tasks/{task_id}")
    def task(slug: str, task_id: str):
        return fields("host_task_result", ctx.host_task_result(task_id))

    @ctx.router.put("/projects/{slug}/note")
    def write(slug: str, text: str):
        project_id = ctx.active_project(ctx.project(slug)["id"])["id"]
        with ctx.write() as tx:
            tx.execute("DELETE FROM p_mine_notes WHERE project_id = ?", (project_id,))
            tx.execute("INSERT INTO p_mine_notes VALUES (?, ?, ?)", (project_id, text, ctx.now()))
            one = tx.query_one("SELECT text FROM p_mine_notes WHERE project_id = ?", (project_id,))
            return [one["text"], len(tx.query("SELECT 1 FROM p_mine_notes WHERE text = ?", (text,)))]

    @ctx.router.get("/projects/{slug}/note")
    def read(slug: str):
        asked = ("SELECT text, at FROM p_mine_notes WHERE project_id = ?", (ctx.project(slug)["id"],))
        rows = [dict(r) for r in ctx.read.query(*asked)]
        if not rows:
            raise ApiError("not_found", "No note here")
        assert dict(ctx.read.query_one(*asked)) == rows[0]
        return rows
'''  # fmt: skip
SQL = (
    "CREATE TABLE p_mine_notes (project_id TEXT PRIMARY KEY, text TEXT NOT NULL, at TEXT NOT NULL);"
)
KEY = "chh_" + "P" * 43
MINE = "/api/plugins/mine"


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """One app for the file: a start costs more than all its tests together. Each test has its own project."""
    tmp = tmp_path_factory.mktemp("promise")
    folder = tmp / "plugins" / "mine"
    (folder / "migrations").mkdir(parents=True)
    (folder / "plugin.json").write_text(json.dumps(MANIFEST))
    (folder / "plugin.py").write_text(f"PROMISED = {PROMISED!r}\n{CODE}")
    (folder / "migrations" / "001_notes.sql").write_text(SQL)
    app = app_for(tmp, tmp / "plugins")
    with (
        record_in_memory_for_module_app(),
        TestClient(
            app, base_url="http://localhost", headers={"origin": Settings().public_url}
        ) as c,
    ):
        app.dependency_overrides[current_principal] = lambda: ADMIN
        yield c


def test_each_name_gives_what_the_guide_promises(client: TestClient) -> None:
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    roles_off(db)  # a plugin of somebody else
    switch(client, A, "mine", True)
    host, _, _ = HostKeys(db).enroll("mac", host_key_digest(KEY), local=True)
    project = db.query_one("SELECT * FROM projects WHERE slug = ?", (A,))
    with db.write() as conn:  # "first" is the release target, not the highest in the list
        conn.execute("DELETE FROM project_repos WHERE project_id = ?", (project["id"],))
        for name, target, position in (("top", 0, 1), ("target", 1, 2)):
            conn.execute(
                "INSERT INTO project_repos (id, project_id, owner, name, default_branch,"
                " is_release_target, position, created_at, updated_at)"
                " VALUES (?, ?, 'acme', ?, 'trunk', ?, ?, 't', 't')",
                (f"rp_{name}", project["id"], name, target, position),
            )
    made = client.post("/api/tickets", json={"project": A, "title": "T", "kind": "task"})
    ticket = made.json()["ticket"]

    got = client.post(f"{MINE}/tickets/{ticket['key']}/all?slug={A}")
    assert got.status_code == 200, got.text
    said = got.json()
    comment, task = said.pop("comment"), said.pop("host_task")
    row = {"id": project["id"], "slug": A, "key": "CL", "name": A, "archived_at": None}
    assert said == {
        "project": row,
        "active_project": row,
        "ticket": {"id": ticket["id"], "key": ticket["key"], "project_id": project["id"], "title": "T",
                   "status": ticket["status"], "archived_at": None},
        "person": {"id": OWNER_ID, "display_name": "Owner", "is_admin": True},
        "first_repo": {"owner": "acme", "name": "target", "default_branch": "trunk"},
        "enabled_projects": [{"id": project["id"]}],
        "this_machine": {"id": host, "twg_installed": None},
    }  # fmt: skip
    comments = client.get(f"/api/tickets/{ticket['key']}/comments").json()["comments"]
    assert [(c["id"], c["bodyMarkdown"]) for c in comments] == [(comment["id"], "hi")]

    assert (task["state"], task["answer"]) == ("open", None)
    key = {"authorization": f"Bearer {KEY}"}
    asked = client.get(f"/api/hosts/{host}/tasks", headers=key).json()["tasks"]
    assert [t["id"] for t in asked] == [task["id"]]
    answered = client.post(
        f"/api/hosts/{host}/tasks/{task['id']}/answer",
        json={"word": "no_twg", "version": 1},
        headers=key,
    )
    assert answered.status_code == 204, answered.text
    later = client.get(f"{MINE}/projects/{A}/tasks/{task['id']}").json()
    assert later == {"id": task["id"], "state": "answered", "answer": "no_twg"}
    unknown = client.post(f"{MINE}/tickets/{ticket['key']}/all?slug=nowhere")
    assert unknown.status_code == 404


def test_a_plugin_writes_in_a_live_project_and_never_in_an_archived_one(client: TestClient) -> None:
    roles_off(client.app.state.chl.db)  # type: ignore[attr-defined]  # a plugin of somebody else
    switch(client, B, "mine", True)
    note = f"{MINE}/projects/{B}/note"
    none = client.get(note)  # ApiError: the plugin's own code and sentence
    assert (none.status_code, none.json()["error"]["message"]) == (404, "No note here")
    assert client.put(f"{note}?text=kept").json() == ["kept", 1]
    [kept] = client.get(note).json()
    assert kept["text"] == "kept"
    assert abs(datetime.now(UTC) - datetime.fromisoformat(kept["at"])) < timedelta(minutes=1)

    revision = client.get(f"/api/projects/{B}").json()["project"]["revision"]
    archived = client.post(f"/api/projects/{B}/archive", json={"revision": revision})
    assert archived.status_code == 200, archived.text
    refused = client.put(f"{note}?text=late")
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "project_archived")
    assert client.get(note).json() == [kept]


def test_the_list_of_plugins_says_what_plugin_json_says(client: TestClient) -> None:
    [mine] = client.get("/api/plugins").json()["plugins"]
    named = ("id", "version", "title")
    assert [mine[k] for k in named] == [MANIFEST[k] for k in named]
    for kind, names in MANIFEST["contributes"].items():  # another kind may come beside these
        assert mine["contributes"][kind] == names


def _guide(before: str, after: str) -> tuple[str, ...]:
    """The names in backticks between two pieces of the guide; each piece stands in it once."""
    assert GUIDE.count(before) == 1, before
    return tuple(re.findall(r"`(\w+)`", GUIDE.split(before)[1].split(after)[0]))


def test_the_guide_promises_these_fields_and_no_others() -> None:
    row, only = "Promised columns: ", "of which only "
    [project] = [line for line in GUIDE.splitlines() if line.startswith("| `ctx.project(slug)` |")]
    [ticket] = [line for line in GUIDE.splitlines() if line.startswith("| `ctx.ticket(ref)` |")]
    [active] = [x for x in GUIDE.splitlines() if x.startswith("| `ctx.active_project(project_id)`")]
    assert "the project row (the same promised columns)" in active
    task = _guide("  - A host task: ", ". Not")
    said = {
        "project": tuple(re.findall(r"`(\w+)`", project.split(row)[1])),
        "active_project": tuple(re.findall(r"`(\w+)`", project.split(row)[1])),
        "ticket": tuple(re.findall(r"`(\w+)`", ticket.split(row)[1])),
        "comment": _guide(only, " is promised"),
        "person": _guide("Promised of that person: ", ". `is_admin` is about"),
        "first_repo": _guide("  - `ctx.first_repo`: ", ". `ctx.enabled_projects`"),
        "enabled_projects": _guide(". `ctx.enabled_projects`: ", ". `ctx.this_machine`"),
        "this_machine": _guide(". `ctx.this_machine`: ", ".\n"),
        "host_task": task,
        "host_task_result": task,
    }
    assert said == PROMISED
    assert _guide("  - `ctx.read`: ", ". Inside") == READS
    assert _guide("Inside `ctx.write()`: ", ".\n") == ("execute", *READS)
    # whatever is added to that list needs a test here too
    listed = GUIDE.split("- **Promised of what a name gives.**")[1].split("\n- **")[0]
    assert listed.count("\n  - ") == 5


def test_the_limits_of_the_guide_are_accepted(client: TestClient) -> None:
    """The two timers of `CODE` stand at both ends: a stricter limit stops the start of this file."""
    line = GUIDE.split("- **The limits are promised too:** ")[1].split(". They do")[0]
    assert [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", line)] == list(LIMITS.values())
    full = MANIFEST | {
        "title": "t" * LIMITS["characters"],
        "commands": ["comment.create"] * LIMITS["commands"],
        "hostTasks": ["twg.bitbucket.prs"] * LIMITS["host tasks"],
        "requires": {"features": {f"f{n}": ">=1.0.0 <2.0.0" for n in range(LIMITS["features"])}},
    }
    assert PluginManifest.model_validate(full).title == full["title"]
