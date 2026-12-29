"""CL-259 plugin core, in memory: a plugin folder built here is loaded, its own migration runs once,
its table names are held to `p_<id>_`, its routes answer only where a human admin switched it on,
off and on again keeps the data, and the hello plugin's button writes one comment through the
comment function."""

import json
import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from comment_notices import has_mention
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.auth.permission_roles import ROLES
from crewhub_loops.domain import held_roles, owner_requests, project_access, role_asks
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins import fit, migrations
from crewhub_loops.plugins.context import OwnTables
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.loader import discover_plugins
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
MEMBER = Principal(
    id="member-a", kind="user", display_name="Member A", via="session", role="member"
)
LEAD = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)
ROOT = Path(__file__).resolve().parents[3]
A, B = "crewhub-loops", "acme-ops"  # two projects of the repo's seed

DEMO_PLUGIN = """
def register(ctx):
    @ctx.router.get("/projects/{slug}/notes")
    def notes(slug: str):
        rows = ctx.read.query("SELECT text FROM p_demo_notes WHERE project_id = ?",
                              (ctx.project(slug)["id"],))
        return {"notes": [r["text"] for r in rows]}

    @ctx.router.get("/projects/{slug}/tickets/{ref}/both")
    def both(slug: str, ref: str):
        return {"ok": True}

    @ctx.router.post("/projects/{slug}/notes")
    def add(slug: str, text: str):
        with ctx.write() as tx:
            tx.execute("INSERT INTO p_demo_notes (project_id, text) VALUES (?, ?)",
                       (ctx.project(slug)["id"], text))
        return {"ok": True}
"""


def make_plugin(directory: Path, plugin_id: str, sql: str, code: str = DEMO_PLUGIN) -> Path:
    folder = directory / plugin_id
    (folder / "migrations").mkdir(parents=True)
    manifest = {
        "id": plugin_id,
        "version": "0.1.0",
        "title": plugin_id.title(),
        "sdk": 2,
        "requires": {"hooks": ">=2.0.0 <3.0.0"},
    }
    (folder / "plugin.json").write_text(json.dumps(manifest))
    (folder / "plugin.py").write_text(code)
    (folder / "migrations" / "001_init.sql").write_text(sql)
    return folder


def app_for(tmp_path: Path, plugins: Path) -> FastAPI:
    return create_app(
        Settings(
            state_dir=tmp_path,
            db_path=Path(":memory:"),
            uploads_dir=tmp_path / "uploads",
            config_dir=ROOT / "config",
            plugins_dir=plugins,
            watchdog_mode="off",
        )
    )


def door_settings(tmp_path: Path) -> dict[str, Any]:
    """The app of `client`: built once, and put back as it was before every test."""
    plugins = tmp_path / "plugins"
    make_plugin(
        plugins, "demo", "CREATE TABLE p_demo_notes (project_id TEXT NOT NULL, text TEXT NOT NULL);"
    )
    shutil.copytree(ROOT / "plugins" / "hello", plugins / "hello")
    return {"plugins_dir": plugins}


@pytest.fixture
def client(real_door: Any) -> Iterator[TestClient]:
    c = real_door.anonymous()
    c.headers["origin"] = real_door.origin
    real_door.app.dependency_overrides[current_principal] = lambda: ADMIN
    yield c
    real_door.app.dependency_overrides.clear()


def switch(client: TestClient, slug: str, plugin: str, enabled: bool) -> int:
    seen = client.get(f"/api/plugins?project={slug}").json()["plugins"]
    revision = next(p["revision"] for p in seen if p["id"] == plugin)
    r = client.put(
        f"/api/projects/{slug}/plugins/{plugin}", json={"enabled": enabled, "revision": revision}
    )
    assert r.status_code == 200, r.text
    return r.status_code


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_a_plugin_is_loaded_and_its_migration_runs_once(client: TestClient) -> None:
    listed = client.get("/api/plugins").json()["plugins"]
    assert [p["id"] for p in listed] == ["demo", "hello"]
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    row = db.query_one("SELECT version FROM plugin_schema WHERE plugin_id = 'demo'")
    assert row["version"] == 1
    again = migrations.apply(db, "demo", Path(client.app.state.chl.settings.plugins_dir) / "demo")  # type: ignore[attr-defined]
    assert again == 1  # nothing pending: not run twice (a second CREATE TABLE would fail)


def test_a_table_outside_the_plugins_own_name_stops_the_start(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    make_plugin(plugins, "demo", "CREATE TABLE tickets_copy (id TEXT);")
    with pytest.raises(PluginError, match="not a table of its own"):
        with TestClient(app_for(tmp_path, plugins)):
            pass
    # No trigger either, even one named like its own on a core table
    trig = "CREATE TRIGGER p_demo_x AFTER INSERT ON tickets BEGIN SELECT 1; END;"
    with pytest.raises(PluginError, match="may not CREATE TRIGGER"):
        migrations.check_statement("demo", trig)
    # a temp table shadows a core table (searched first) and a rename can take its name: neither passes
    for sql in (
        "CREATE TEMP TABLE p_demo_users AS SELECT * FROM users",
        "create temporary table p_demo_users (id TEXT)",
        "ALTER TABLE p_demo_users RENAME TO users",
        "UPDATE temp.users SET role = 'admin'",
        "INSERT INTO main.p_demo_notes (text) VALUES ('x')",
        "CREATE TABLE p_demo_x AS SELECT * FROM main.users",
    ):
        with pytest.raises(PluginError):
            migrations.check_statement("demo", sql)
    migrations.check_statement("demo", "ALTER TABLE p_demo_notes RENAME COLUMN a TO b")
    migrations.check_statement("demo", "ALTER TABLE p_demo_notes RENAME TO p_demo_old")
    migrations.check_statement("demo", "INSERT INTO p_demo_notes (text) VALUES ('a.b') -- x. Y")


def test_overlapping_ids_and_a_symlinked_folder_stop_the_start(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    make_plugin(plugins, "demo", "CREATE TABLE p_demo_a (id TEXT);")
    make_plugin(plugins, "demo-other", "CREATE TABLE p_demo_other_a (id TEXT);")
    with pytest.raises(PluginError, match="plugins demo and demo-other"):
        discover_plugins(plugins)
    shutil.rmtree(plugins / "demo-other")
    real = make_plugin(tmp_path / "elsewhere", "linked", "CREATE TABLE p_linked_a (id TEXT);")
    (plugins / "linked").symlink_to(real, target_is_directory=True)
    with pytest.raises(PluginError, match="not a symlink"):
        discover_plugins(plugins)


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_a_route_answers_where_it_is_on_and_is_409_where_it_is_off(client: TestClient) -> None:
    roles(client.app.state.chl.db, "false")  # type: ignore[attr-defined]
    assert client.get(f"/api/plugins/demo/projects/{A}/notes").status_code == 409
    switch(client, A, "demo", True)
    assert client.get(f"/api/plugins/demo/projects/{A}/notes").json() == {"notes": []}
    other = client.post("/api/tickets", json={"project": B, "title": "T", "kind": "task"})
    both = f"/api/plugins/demo/projects/{A}/tickets/{other.json()['ticket']['key']}/both"
    assert client.get(both).status_code == 409  # on for the slug's project, off for the ticket's
    off = client.get(f"/api/plugins/demo/projects/{B}/notes")
    assert off.status_code == 409 and "off for this project" in off.json()["error"]["message"]


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_off_and_on_again_keeps_the_data_and_the_switch_is_audited(client: TestClient) -> None:
    roles(client.app.state.chl.db, "false")  # type: ignore[attr-defined]
    switch(client, A, "demo", True)
    assert client.post(f"/api/plugins/demo/projects/{A}/notes?text=kept").status_code == 200
    switch(client, A, "demo", False)
    assert client.get(f"/api/plugins/demo/projects/{A}/notes").status_code == 409
    switch(client, A, "demo", True)
    assert client.get(f"/api/plugins/demo/projects/{A}/notes").json() == {"notes": ["kept"]}
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    actions = [r["action"] for r in db.query("SELECT action FROM audit_entries ORDER BY id")]
    assert [a for a in actions if a.startswith("plugins.")] == [
        "plugins.enable",
        "plugins.disable",
        "plugins.enable",
    ]


@pytest.mark.usefixtures("private_home")
@pytest.mark.parametrize("road", ["plugins", "features"])
def test_a_plugin_that_is_gone_can_be_switched_off_and_not_on(
    client: TestClient, road: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-854: its folder was taken away or it did not start. Taking access away always works."""
    roles(client.app.state.chl.db, "false")  # type: ignore[attr-defined]
    app = client.app.state.chl  # type: ignore[attr-defined]
    switch(client, A, "demo", True)
    monkeypatch.delitem(app.services["plugins"].installed, "demo")
    url = f"/api/projects/{A}/{road}/demo"

    def row() -> dict[str, Any] | None:
        entries = client.get(f"/api/projects/{A}/feature-states").json()["entries"]
        return next((e for e in entries if e["id"] == "demo"), None)

    shown = row()
    assert shown is not None
    assert (shown["value"], shown["reason"], shown["canChange"]) == (True, "plugin_gone", True)

    def put(enabled: bool, revision: int) -> Any:
        return client.put(url, json={"enabled": enabled, "revision": revision})

    client.app.dependency_overrides[current_principal] = lambda: MEMBER  # type: ignore[attr-defined]
    assert put(False, 1).status_code == 403
    client.app.dependency_overrides[current_principal] = lambda: ADMIN  # type: ignore[attr-defined]
    assert put(True, 1).status_code == 404
    assert put(False, 0).status_code == 409  # somebody else switched it meanwhile
    off = put(False, 1)
    assert off.status_code == 200, off.text
    assert off.json()["revision"] == 2
    project = app.db.query_one("SELECT id FROM projects WHERE slug = ?", (A,))["id"]
    stands = app.db.query_one(
        "SELECT enabled FROM project_plugins WHERE project_id = ? AND plugin_id = 'demo'",
        (project,),
    )
    assert stands["enabled"] == 0
    said = app.db.query(
        "SELECT action FROM audit_entries WHERE action LIKE 'plugins.%' ORDER BY id"
    )
    assert [r["action"] for r in said] == ["plugins.enable", "plugins.disable"]
    assert row() is None  # nothing left to switch
    assert put(False, 2).status_code == put(True, 2).status_code == 404
    assert (
        client.put(
            f"/api/projects/{A}/{road}/never", json={"enabled": False, "revision": 0}
        ).status_code
        == 404
    )


NOT_NOW = (
    "A plugin that does not come with crewhub cannot be switched on while the project roles are on."
    " The owner can turn the roles off in Settings > Features. Then they decide nothing any more,"
    " in any project, and they cannot go on again while such a plugin is on."
)


def roles(db: Any, value: str) -> None:
    """Where the switch of the project roles stands, as it is stored."""
    with db.write() as conn:
        if not project_access.is_seeded(db):
            conn.execute("INSERT INTO project_access_seed VALUES (1,'s1',?,'t')", (OWNER_ID,))
        conn.execute(
            "INSERT INTO global_features (key,value,updated_at,updated_by) VALUES"
            " ('roles_enforced',?,'t',?) ON CONFLICT DO UPDATE SET value=excluded.value",
            (value, OWNER_ID),
        )


@pytest.mark.parametrize("road", ["plugins", "features"])
@pytest.mark.parametrize(
    ("stands", "ours", "status", "words"),
    [
        ("true", False, 409, NOT_NOW),
        ('"loog"', False, 409, NOT_NOW),  # it cannot be read
        ('"log"', False, 200, None),  # Log changes nothing
        ("false", False, 200, None),
        ("true", True, 200, None),
    ],
)
def test_a_plugin_of_somebody_else_goes_on_only_while_the_roles_are_not(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    road: str,
    stands: str,
    ours: bool,
    status: int,
    words: str | None,
) -> None:
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    if ours:
        monkeypatch.setattr(fit, "OURS", fit.OURS | {"demo"})

    def put(enabled: bool, revision: int) -> Any:
        url, body = f"/api/projects/{A}/{road}/demo", {"enabled": enabled, "revision": revision}
        return client.put(url, json=body)

    roles(db, stands)
    said = put(True, 0)
    assert said.status_code == status, said.text
    if words is None:
        assert put(False, 1).json()["enabled" if road == "plugins" else "value"] is False
        return
    assert words == said.json()["error"]["message"]
    assert not db.query("SELECT 1 FROM project_plugins")
    assert not db.query("SELECT 1 FROM audit_entries WHERE action LIKE 'plugins.%'")
    roles(db, "false")
    assert put(True, 0).status_code == 200
    roles(db, stands)
    assert put(False, 1).status_code == 200  # off always works


def test_nothing_else_switches_a_plugin_on(client: TestClient) -> None:
    """The two roads above end in one write. No other code writes the switch, no request that the
    owner confirms is about a plugin, and a new project begins without one."""
    root = ROOT / "services/api/src/crewhub_loops"
    code = {f.relative_to(root).as_posix(): f.read_text() for f in root.rglob("*.py")}
    assert not [n for n, t in code.items() if re.search(r"(INTO|UPDATE) project_plugins", t)]
    assert {n for n, t in code.items() if '"project_plugins"' in t} == {
        "auth/write_catalogue.py",  # the list of all tables
        "domain/plugins.py",
        "domain/settings_store.py",  # how it is stored; `set_enabled` calls it
    }
    assert code["domain/plugins.py"].count('"project_plugins"') == 1
    assert not [o for o in owner_requests.ADAPTERS if "plugin" in o or "feature" in o]
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    roles(db, "true")
    body = {"slug": "brand-new", "name": "Brand new", "leadId": "loop-lead", "key": "NEW"}
    made = client.post("/api/projects", json=body)
    assert made.status_code == 201, made.text
    assert not db.query("SELECT 1 FROM project_plugins")


def test_only_a_human_admin_switches_a_plugin(client: TestClient) -> None:
    client.app.dependency_overrides[current_principal] = lambda: LEAD  # type: ignore[attr-defined]
    r = client.put(f"/api/projects/{A}/plugins/demo", json={"enabled": True, "revision": 0})
    assert r.status_code in (401, 403)


@pytest.mark.usefixtures("private_home")
def test_say_hello_asks_the_roles_for_its_own_right(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-853: without it nothing is written."""
    switch(client, A, "hello", True)
    made = client.post("/api/tickets", json={"project": A, "title": "T", "kind": "task"})
    url = f"/api/tickets/{made.json()['ticket']['key']}"
    say = url.replace("/api/tickets", "/api/plugins/hello/tickets") + "/say-hello"
    asked: list[str] = []
    ask = role_asks.ask

    def listen(tx: Any, who: str, action: str, project: str, **more: Any) -> None:
        asked.append(action)
        ask(tx, who, action, project, **more)

    monkeypatch.setattr(role_asks, "ask", listen)
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ())
    monkeypatch.setattr(project_access, "position", lambda _: "log")
    assert client.post(say).status_code == 201
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    refused = client.post(say)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["detail"]["action"] == "plugin.hello.say_hello"
    assert asked == ["plugin.hello.say_hello"] * 2
    assert len(client.get(f"{url}/comments").json()["comments"]) == 1


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
@pytest.mark.parametrize("greeting", ["Hi", "Welcome @catalog-lead and @member-a"])
def test_say_hello_writes_one_comment_through_the_comment_function(
    client: TestClient, greeting: str
) -> None:
    switch(client, A, "hello", True)
    made = client.post("/api/tickets", json={"project": A, "title": "T", "kind": "task"})
    key = made.json()["ticket"]["key"]
    assert (
        client.put(f"/api/plugins/hello/projects/{A}/greeting", json={"text": greeting}).status_code
        == 200
    )
    said = client.post(f"/api/plugins/hello/tickets/{key}/say-hello")
    assert said.status_code == 201, said.text
    comments = client.get(f"/api/tickets/{key}/comments").json()["comments"]
    assert [c["bodyMarkdown"] for c in comments] == [f"Hello from the hello plugin: {greeting}"]
    assert comments[0]["author"]["id"] == OWNER_ID  # as the caller, not as the plugin
    assert set(comments[0]["body"]) == {"v", "profile", "doc"}
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    comment_id = comments[0]["id"]
    assert not has_mention(db, comment_id, "member-a")
    routes = db.query(
        "SELECT recipient_id, reason FROM deliveries WHERE comment_id = ?", (comment_id,)
    )
    assert [tuple(row) for row in routes] == [("loop-lead", "comment")]


@pytest.mark.usefixtures("private_home")
def test_the_greeting_asks_the_right_on_the_settings_of_the_project(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-853: a text of the project is a setting of it. Off and Log let through who may today; On
    lets through who may change the settings: of the people that is an admin."""
    switch(client, A, "hello", True)
    url = f"/api/plugins/hello/projects/{A}/greeting"
    monkeypatch.setattr(held_roles, "_held", lambda *_: ROLES)  # every role: a ceiling stays one
    for position, who, status in (
        ("off", MEMBER, 200),
        ("log", MEMBER, 200),
        ("on", MEMBER, 403),
        ("on", ADMIN, 200),
    ):
        monkeypatch.setattr(project_access, "position", lambda _, p=position: p)
        client.app.dependency_overrides[current_principal] = lambda who=who: who  # type: ignore[attr-defined]
        text = f"{position} {who.id}"
        said = client.put(url, json={"text": text})
        assert said.status_code == status, said.text
        assert (client.get(url).json()["text"] == text) == (status == 200)


@pytest.mark.usefixtures("private_home")
def test_a_plugin_asks_only_for_a_right_of_its_own_roads(client: TestClient) -> None:
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    for plugin, action in (("hello", "project.repos"), ("mine", "project.configure")):
        with pytest.raises(PluginError, match="none of its roads asks"), write_tx(db, None) as tx:
            OwnTables(tx, plugin, db).ask(ADMIN.id, action, A)
