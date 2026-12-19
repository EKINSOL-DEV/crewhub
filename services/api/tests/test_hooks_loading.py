"""CL-852 (S2): SDK 2 manifests, the hook registry the plugin loader builds, and the proof that an
SDK 1 plugin loads as it did. Five tests; the plugin folders are built here or are the repository's
own three. Nothing here calls a hook but `on_unload` (at the stop): every other hook is in observe mode."""

import ast
import json
import re
import shutil
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.main import create_app
from crewhub_loops.api.security import iter_api_routes
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.contracts.plugins import HOOK_API_VERSION, PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.feature_catalogue import manifest_meta
from crewhub_loops.hooks import Mode
from crewhub_loops.hooks.errors import HookRegistrationError
from crewhub_loops.hooks.nudge_views import DECISION_HOOKS
from crewhub_loops.hooks.registry import Registry
from crewhub_loops.hooks.specs import DECISION_SPECS, SPECS
from crewhub_loops.plugins import bundled, hook_load, loader_state, migrations
from crewhub_loops.plugins.context import ContextBase, PluginContext
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.hook_context import SDK2_CTX_NAMES, Sdk2Context
from crewhub_loops.plugins.loader import (
    _load_module,
    _migrate,
    discover_plugins,
    read_manifest,
    setup_plugins,
    unload_plugins,
)
from crewhub_loops.plugins.source_scan import internal_references
from crewhub_loops.plugins.window import Window, WindowControl
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID
from test_report_system import _world
from world_db import migrated

ROOT = Path(__file__).resolve().parents[3]

SDK2_PLUGIN = """
from crewhub_loops.hooks import hookimpl

def register(ctx):
    @hookimpl("on_state_changed")
    def changed(feature_id, enabled):
        pass

    ctx.hooks.register(changed)
"""
SDK1_PLUGIN = """
def register(ctx):
    @ctx.router.get("/projects/{slug}/notes")
    def notes(slug: str):
        return {}

    ctx.every(120, lambda: None)
    ctx.on_unload(lambda: None)
"""


def plugin(
    directory: Path,
    plugin_id: str,
    code: str,
    sdk: int = 2,
    sql: str = "",
    no_hooks: bool = False,
    **manifest: Any,
) -> Path:
    folder = directory / plugin_id
    (folder / "migrations").mkdir(parents=True)
    requires = dict(manifest.pop("requires", {}))
    if sdk == 2 and "hooks" not in requires and not no_hooks:  # an SDK 2 manifest names its API
        requires["hooks"] = ">=2.0.0 <3.0.0"
    body = {
        "id": plugin_id,
        "version": "0.1.0",
        "title": plugin_id.title(),
        "sdk": sdk,
        "requires": requires,
        **manifest,
    }
    (folder / "plugin.json").write_text(json.dumps(body))
    (folder / "plugin.py").write_text(code)
    if sql:
        (folder / "migrations" / "001_init.sql").write_text(sql)
    return folder


def bare(manifest: PluginManifest) -> Sdk2Context:
    """An SDK 2 context with no database behind it: its gate is shut, which is all `collect` meets."""
    return Sdk2Context(manifest, None, None, APIRouter(), lambda name: None)  # type: ignore[arg-type]


def control_of(ctx: object) -> WindowControl:
    """The loader's control of a context, from the loader's table (a test plays the loader)."""
    return loader_state.of(ctx).control


WINDOW_WORDS = (
    "loader_state",
    "WindowControl",
    "_SHUT_UNTIL_OPENED",
    "Window.",
    ".registering(",
    "._st",
)
WINDOW_NAMES = re.compile(
    r"\b(loader_state|WindowControl|_SHUT_UNTIL_OPENED)\b|\bWindow\.[A-Z]|\.registering\(|\._st\b"
)


def window_names(text: str) -> list[str]:
    """The names that move a context's registration window, found in a source text (a cheap
    substring test first: the scan reads every file of the server)."""
    if not any(name in text for name in WINDOW_WORDS):
        return []
    found = WINDOW_NAMES.search(text)
    return [found.group()] if found else []


def app_for(tmp_path: Path, plugins: Path) -> Any:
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


UNLOAD_SINK: list[str] = []  # what the plugins below say at the stop (they import it by name)


def _unloading(name: str, *raises: str) -> str:
    """A plugin whose `on_unload` implementations say `name` (one per exception class in `raises`,
    each raising that class after saying `name:Class`; none: one that does not raise)."""
    classes = raises or ("",)
    impls = "".join(
        f"""
    @hookimpl("on_unload")
    def stopping_{n}():
        UNLOAD_SINK.append({(f"{name}:{cls}" if cls else name)!r})
        if {cls!r}:
            raise {cls or "Exception"}("secret text of a person")

    ctx.hooks.register(stopping_{n})
"""
        for n, cls in enumerate(classes)
    )
    return f"""
from crewhub_loops.hooks import hookimpl
from test_hooks_loading import UNLOAD_SINK

def register(ctx):{impls}"""


# the dependent is named so that it sorts BEFORE what it needs: the order is the graph's, not the alphabet's
DEPENDENT, BASE = "alpha", "zeta"


def test_on_unload_is_executed_at_the_stop_after_the_sdk1_undos_and_a_standalone_load_only_observes(
    tmp_path: Path,
) -> None:
    """S8, through the real loader and lifespan: an SDK 1 undo, then every SDK 2 `on_unload`
    dependents first. The lifecycle port is what switches it: `setup_plugins` alone leaves every
    hook in observe. (The observe mode of a bare dispatcher is `test_hook_jobs`.)"""
    UNLOAD_SINK.clear()
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    plugin(plugins, BASE, _unloading(BASE))
    plugin(plugins, DEPENDENT, _unloading(DEPENDENT), requires={"features": {BASE: ">=0.1.0"}})
    plugin(
        plugins,
        "old",
        "def register(ctx):\n    from test_hooks_loading import UNLOAD_SINK\n"
        '    ctx.on_unload(lambda: UNLOAD_SINK.append("sdk1 undo"))\n',
        sdk=1,
    )
    db = Database(":memory:")
    migrated(db)
    standalone = AppState(
        settings=Settings(
            state_dir=tmp_path, db_path=Path(":memory:"), plugins_dir=plugins, watchdog_mode="off"
        ),
        db=db,
        bus=Bus(),
    )
    setup_plugins(FastAPI(docs_url=None, redoc_url=None, openapi_url=None), standalone)
    bare = standalone.services["hooks"]
    assert {s.name: bare.mode(s.name) for s in SPECS} == {s.name: Mode.OBSERVE for s in SPECS}
    app = app_for(tmp_path, plugins)
    with TestClient(app):
        dispatcher = app.state.chl.services["hooks"]
        assert dispatcher.mode("on_unload") is Mode.EXECUTE
        assert UNLOAD_SINK == []  # nothing runs until the stop
    assert UNLOAD_SINK == ["sdk1 undo", DEPENDENT, BASE]  # SDK 1 undos first, then dependents first


def test_an_on_unload_that_raises_is_counted_and_named_once_per_feature_and_the_next_still_runs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    UNLOAD_SINK.clear()
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    plugin(plugins, BASE, _unloading(BASE))
    plugin(
        plugins,
        DEPENDENT,
        _unloading(DEPENDENT, "RuntimeError", "ValueError"),  # two implementations, two classes
        requires={"features": {BASE: ">=0.1.0"}},
    )
    app = app_for(tmp_path, plugins)
    with caplog.at_level("WARNING", logger="crewhub_loops.hooks.dispatch"), TestClient(app):
        pass
    assert sorted(UNLOAD_SINK[:2]) == [f"{DEPENDENT}:RuntimeError", f"{DEPENDENT}:ValueError"]
    assert UNLOAD_SINK[2:] == [BASE]  # the failing ones ran first and stopped nobody
    said = [r.getMessage() for r in caplog.records if "on_unload" in r.getMessage()]
    assert len(said) == 1  # one line for the feature, whatever the number of failures
    assert said[0] in {
        f"hooks: on_unload: {DEPENDENT} raised (RuntimeError)",
        f"hooks: on_unload: {DEPENDENT} raised (ValueError)",
    }  # the class of the first one only, never the message
    assert app.state.chl.services["hooks"].report()["failures"] == 2  # every failure is counted


def test_an_sdk2_manifest_is_read_and_its_hook_range_is_held_to_this_servers_api(
    tmp_path: Path,
) -> None:
    ok = plugin(tmp_path, "newer", SDK2_PLUGIN, requires={"hooks": ">=2.0.0 <3.0.0"})
    manifest = read_manifest(ok)
    assert (manifest.sdk, manifest.requires.hooks) == (2, ">=2.0.0 <3.0.0")
    assert manifest_meta(manifest, {}).compatibility.compatible  # the range holds for 2.0.0
    cases = [
        (
            plugin(tmp_path, "future", SDK2_PLUGIN, requires={"hooks": ">=3.0.0"}),
            "hook API",
            "invalid_manifest",
        ),
        (
            plugin(tmp_path, "sdk3", SDK2_PLUGIN, sdk=3),
            "this server speaks sdk 1 and 2",
            "invalid_manifest",
        ),
        (
            plugin(tmp_path, "keyed", SDK2_PLUGIN, secrets=["k"], hosts=["a.com"]),
            "declares no",
            "invalid_manifest",
        ),
        # an SDK 2 manifest must name its hook API: the field is left out, not null
        (
            plugin(tmp_path, "norange", SDK2_PLUGIN, no_hooks=True),
            "requires.hooks",
            "hooks_invalid",
        ),
    ]
    for folder, why, reason in cases:
        with pytest.raises(PluginError, match=why) as stopped:
            read_manifest(folder)
        assert stopped.value.reason == reason
    # an SDK 1 plugin keeps its answer: a range of hooks is not one it can meet
    old = PluginManifest.model_validate(
        {
            "id": "old",
            "version": "1.0.0",
            "title": "Old",
            "sdk": 1,
            "requires": {"hooks": ">=2.0.0"},
        }
    )
    assert not manifest_meta(old, {}).compatibility.compatible


def test_the_three_real_plugins_are_declared_as_they_are_today(tmp_path: Path) -> None:
    """The registry snapshot: what the real loader recorded of the repository's own three plugins
    (their routes, timer, undos and capabilities), read from the app's `services`. All three are on
    SDK 2: hello (one comment), bitbucket and git (their host tasks). The loader runs alone on a
    migrated in-memory database (no app, no lifespan: the seeds and the route checks of a started
    app are not what is snapshotted, and cost most of the test's time)."""
    db = Database(":memory:")
    migrated(db)
    state = AppState(
        settings=Settings(
            state_dir=tmp_path,
            db_path=Path(":memory:"),
            uploads_dir=tmp_path / "uploads",
            config_dir=ROOT / "config",
            plugins_dir=ROOT / "plugins",
            watchdog_mode="off",
        ),
        db=db,
        bus=Bus(),
    )
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    setup_plugins(app, state)
    registry = state.services[hook_load.HOOKS_SERVICE_KEY].registry
    installed = registry.describe_installed()
    seen = [(r["feature"], r["method"], r["path"]) for r in installed["routes"]]
    assert installed["declared"] == []  # none of the three registers an undo
    assert installed["capabilities"] == [  # what the three SDK 2 manifests declare, nothing else
        {
            "feature": "bitbucket",
            "commands": ["host_task.ask"],
            "host_tasks": ["twg.bitbucket.prs"],
        },
        {
            "feature": "git",
            "commands": ["host_task.ask"],
            "host_tasks": [
                "git.gh.commits",
                "git.gh.issues",
                "git.gh.prs",
                "git.gh.rate",
                "git.gh.search",
            ],
        },
        {"feature": "hello", "commands": ["comment.create"], "host_tasks": []},
    ]
    jobs = [(j["feature"], j["id"], j["cadence"]) for j in registry.describe_installed()["jobs"]]
    assert jobs == [("git", "every 60s", 60)]  # the one bundled timer: named in one place
    assert [i for i in installed["impls"] if i["feature"] == "git"] == []  # git adds no hook
    # CL-858 (S4): SDK 1 plugins mount first, SDK 2 ones after, so the route order CAN differ
    # from the sorted one (from S5 on it does). That is harmless because every route lives under
    # its own plugin's prefix: each route ACTUALLY mounted on the app is one the registry says
    # that plugin owns, and none is mounted twice or left out
    ids = set(state.services["plugins"].installed)
    mounted = sorted(
        (r.path.split("/")[3], m, r.path)
        for r in iter_api_routes(app)
        if r.path.startswith("/api/plugins/") and r.path.split("/")[3] in ids
        for m in r.methods or ()
    )
    owned = sorted(
        (r["feature"], r["method"], f"/api/plugins/{r['feature']}{r['path']}")
        for r in installed["routes"]
    )
    assert mounted == owned
    # the one thing a user sees change: the catalogue answer of each moved plugin
    for moved in ("bitbucket", "git", "hello"):
        meta = manifest_meta(read_manifest(ROOT / "plugins" / moved), {})
        assert meta.compatibility.model_dump() == {
            "sdk": 2,
            "hooks": ">=2.1.0 <3.0.0",
            "compatible": True,
        }, moved
    assert seen == [
        ("bitbucket", "GET", "/projects/{slug}/machine"),
        ("bitbucket", "GET", "/projects/{slug}/pull-requests"),
        ("bitbucket", "GET", "/projects/{slug}/repo"),
        ("bitbucket", "POST", "/projects/{slug}/refresh"),
        ("bitbucket", "PUT", "/projects/{slug}/repo"),
        ("git", "GET", "/projects/{slug}/commits"),
        ("git", "GET", "/projects/{slug}/issues"),
        ("git", "GET", "/projects/{slug}/overview"),
        ("git", "GET", "/projects/{slug}/pull-requests"),
        ("git", "GET", "/projects/{slug}/tickets/{ref}/git"),
        ("git", "POST", "/projects/{slug}/refresh"),
        ("git", "POST", "/projects/{slug}/tickets/{ref}/git/search"),
        ("hello", "GET", "/projects/{slug}/greeting"),
        ("hello", "POST", "/tickets/{ref}/say-hello"),
        ("hello", "PUT", "/projects/{slug}/greeting"),
    ]


def test_the_rows_of_a_plugin_survive_its_move_to_sdk_2() -> None:
    """CL-858 (S4): data that can break. It holds the migration step both SDKs share (`_migrate`) to
    "applies nothing and keeps every row, the version and the checksum" for each real plugin that
    has moved to SDK 2 (git's is the last). Every own table of the plugin holds a row, the obsolete
    `p_bitbucket_machine` included (nothing reads or writes it, so it must stay as it is). It cannot
    tell SDK 1 from SDK 2: the proof of the MOVE itself, the SDK 2 order of register, publish,
    migrate, open on data that is already there, is the deploy proof's two loads (start as SDK 1,
    then as SDK 2, on the same data)."""
    db = _world()
    project_id = str(db.query_one("SELECT id FROM projects WHERE slug = 'demo'")["id"])  # type: ignore[index]
    host_id, _, _ = HostKeys(db).enroll("mac-a", host_key_digest("chh_" + "A" * 43), local=True)
    seeds = {  # a row in each of a plugin's own tables: (insert, select)
        "bitbucket": (
            (
                "INSERT INTO p_bitbucket_repos (project_id, workspace, repo, updated_at, updated_by)"
                " VALUES (:p, 'ws', 'repo', '2026-01-01T00:00:00Z', 'lead')",
                "SELECT project_id, workspace, repo, updated_at, updated_by FROM p_bitbucket_repos",
            ),
            (
                "INSERT INTO p_bitbucket_last (project_id, task_id, asked_at, kept_result, kept_at,"
                " last_word, last_word_at) VALUES (:p, 'ht_1', '2026-01-01T00:00:00Z', '[]',"
                " '2026-01-01T00:00:01Z', 'ok', '2026-01-01T00:00:01Z')",
                "SELECT * FROM p_bitbucket_last",
            ),
            (
                "INSERT INTO p_bitbucket_machine (id, host_id, updated_at, updated_by)"
                " VALUES (1, :h, '2026-01-01T00:00:00Z', 'lead')",
                "SELECT id, host_id, updated_at, updated_by FROM p_bitbucket_machine",
            ),
        ),
        "git": (
            (
                "INSERT INTO p_git_last (project_id, kind, page, repo_key, task_id, asked_at,"
                " kept_result, kept_at, last_word, last_word_at, fails) VALUES (:p, 'commits', 1,"
                " 'gh/ws/repo', 'ht_1', '2026-01-01T00:00:00Z', '[]', '2026-01-01T00:00:01Z', 'ok',"
                " '2026-01-01T00:00:01Z', 0)",
                "SELECT * FROM p_git_last",
            ),
            (
                "INSERT INTO p_git_rate (host_id, core_remaining, core_reset, read_at, last_word,"
                " last_word_at) VALUES (:h, 4999, '2026-01-01T01:00:00Z', '2026-01-01T00:00:00Z',"
                " 'ok', '2026-01-01T00:00:00Z')",
                "SELECT * FROM p_git_rate",
            ),
            (
                "INSERT INTO p_git_search (project_id, ticket_key, repo_key, task_id, asked_at,"
                " kept_result, kept_at, last_word, last_word_at) VALUES (:p, 'DM-1', 'gh/ws/repo',"
                " 'ht_2', '2026-01-01T00:00:00Z', '[]', '2026-01-01T00:00:01Z', 'ok',"
                " '2026-01-01T00:00:01Z')",
                "SELECT * FROM p_git_search",
            ),
        ),
        "hello": (
            (
                "INSERT INTO p_hello_greetings (project_id, text, updated_at, updated_by)"
                " VALUES (:p, 'Hi there', '2026-01-01T00:00:00Z', 'lead')",
                "SELECT project_id, text, updated_at, updated_by FROM p_hello_greetings",
            ),
        ),
    }
    moved = [
        (f, m)
        for f, m in discover_plugins(ROOT / "plugins")
        if m.sdk == 2 and m.id not in bundled.BUNDLED_BUILT_INS  # a built-in never had SDK 1 rows
    ]
    assert [f.name for f, _m in moved] == sorted(seeds)  # a plugin that moves is added to `seeds`
    schema_sql = "SELECT version, checksum FROM plugin_schema WHERE plugin_id = ?"
    for folder, manifest in moved:
        applied = migrations.apply(db, manifest.id, folder)  # what its SDK 1 days left behind
        assert applied == {"bitbucket": 1, "git": 2, "hello": 1}[manifest.id]  # pinned, not derived
        rows = []
        for insert, select in seeds[manifest.id]:
            with db.write() as conn:
                conn.execute(insert, {"p": project_id, "h": host_id})
            rows.append((select, [tuple(r) for r in db.query(select)]))
        schema = tuple(db.query_one(schema_sql, (manifest.id,)) or ())  # type: ignore[arg-type]
        installed, before = _migrate(SimpleNamespace(db=db), manifest, folder)  # type: ignore[arg-type]
        assert (before, installed.version_applied) == (applied, applied)  # 0 applied now
        for select, was in rows:
            assert [tuple(r) for r in db.query(select)] == was and len(was) == 1, select
        assert tuple(db.query_one(schema_sql, (manifest.id,)) or ()) == schema  # type: ignore[arg-type]


def test_a_context_reaches_the_database_only_through_its_one_gate() -> None:
    """CL-858 (S2): every database road of a plugin context, `ctx.secret` included, goes through
    `_db` and its `_gate_database`; the loader alone opens it. The source of every `plugins/*.py` is read
    (`async def` too): `_database` is named in `__init__` (the assignment) and in `_db` only. And
    the gate BITES: a context that starts shut refuses before it reaches the database, an SDK 1
    context starts open, the registration window closes on failure and cannot be set by a plugin."""
    users = {
        (path.name, fn.name)
        for path in sorted((ROOT / "services/api/src/crewhub_loops/plugins").glob("*.py"))
        for fn in ast.walk(ast.parse(path.read_text()))
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef)
        for node in ast.walk(fn)
        if isinstance(node, ast.Attribute) and node.attr == "_database"
    }
    assert users == {("context.py", "__init__"), ("context.py", "_db")}
    # CL-858 (S3): the window's control, its state, its policy and the old spellings are the
    # loader's own (and the files that define them): no other module of the server, no plugin
    # folder, names them
    window = {
        str(path.relative_to(ROOT))
        for base in ("services/api/src", "plugins")
        for path in (ROOT / base).rglob("*.py")
        if window_names(path.read_text())
    }
    src = "services/api/src/crewhub_loops/plugins/"
    owners = ("context.py", "hook_context.py", "hook_load.py", "loader.py", "loader_state.py")
    owners += ("source_scan.py", "window.py")
    assert window == {src + n for n in owners}
    for mistake in (  # the scan BITES on the honest shortcuts
        "from crewhub_loops.plugins import loader_state",
        "loader_state.of(ctx).control.open()",
        "ctx._st.control",
        "WindowControl().open()",
        "class Quick(ContextBase):\n    _SHUT_UNTIL_OPENED = False",
        "with ctx.registering():\n    pass",
        "ctx.state = Window.OPEN",
    ):
        assert window_names(mistake), mistake
    manifest = PluginManifest.model_validate(
        {"id": "probe", "version": "1.0.0", "title": "Probe", "sdk": 1}
    )
    database: Any = object()  # never reached while the gate is shut
    shut = ContextBase(manifest, database, None, APIRouter(), lambda name: "secret")  # type: ignore[arg-type]
    control = control_of(shut)
    for road in (lambda: shut.read, lambda: shut.secret("x"), lambda: shut.project("a")):
        with pytest.raises(PluginError) as refused:
            road()
        assert (refused.value.reason, refused.value.plugin) == ("hooks_invalid", "probe")
    with pytest.raises(RuntimeError):
        control.open()  # (only after the registration window has closed)
    with control.register():
        with pytest.raises(PluginError):
            shut.read  # noqa: B018  (still shut inside the window)
        with pytest.raises(RuntimeError):
            with control.register():  # (one window, once)
                pass
    with pytest.raises(PluginError):
        shut.read  # noqa: B018  (and shut after it, until the loader opens it)
    control.open()  # (the loader's call)
    assert cast(Any, shut.read)._db is database and shut.secret("x") == "secret"  # noqa: SLF001
    old = PluginContext(manifest, database, None, APIRouter(), lambda name: "s")  # type: ignore[arg-type]
    old_control = control_of(old)
    assert cast(Any, old.read)._db is database  # noqa: SLF001  (SDK 1: open from the start)
    with pytest.raises(RuntimeError), old_control.register():
        assert old.in_register
        raise RuntimeError
    assert not old.in_register  # closed in a finally
    with pytest.raises(RuntimeError):
        old_control.open()  # (a registration that failed never opens the database)
    with pytest.raises(AttributeError):
        old.in_register = True  # type: ignore[misc]


def test_an_sdk1_route_with_a_malformed_method_never_stops_a_start() -> None:
    """CL-858 (S2): what an SDK 1 plugin contributes is observation; a route the registry would
    refuse (a method that is an empty string, which loaded fine before) is dropped from the record
    inside `_declared`'s fallback, and the plugin is registered with nothing. A good one is read."""
    manifest = PluginManifest.model_validate(
        {"id": "old", "version": "1.0.0", "title": "Old", "sdk": 1}
    )

    def contributes(methods: list[str]) -> Any:
        router = APIRouter(prefix="/api/plugins/old")
        router.add_api_route("/projects/{slug}/x", lambda slug: {}, methods=methods)
        return SimpleNamespace(router=router, timers=[], undo=[])

    def recorded(methods: list[str]) -> list[dict[str, str]]:
        registry = Registry(SPECS)
        registry.publish([hook_load._declared(manifest, contributes(methods), 0)])  # noqa: SLF001
        return registry.describe_installed()["routes"]

    assert recorded(["GET", ""]) == []  # the fallback: nothing recorded, and it still publishes
    assert recorded(["GET"]) == [{"feature": "old", "method": "GET", "path": "/projects/{slug}/x"}]


def test_every_sdk2_plugin_is_imported_and_validated_before_any_sdk2_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plugins = tmp_path / "plugins"
    plugin(plugins, "aaa", SDK2_PLUGIN, sql="CREATE TABLE p_aaa_t (x TEXT);")
    bad = SDK2_PLUGIN.replace("on_state_changed", "no_such_hook")
    plugin(plugins, "zzz", bad, sql="CREATE TABLE p_zzz_t (x TEXT);")
    ran: list[str] = []
    real = migrations.apply

    def spy(db: Any, plugin_id: str, folder: Path) -> int:
        ran.append(plugin_id)
        return real(db, plugin_id, folder)

    monkeypatch.setattr(migrations, "apply", spy)
    with pytest.raises(PluginError) as stopped:
        with TestClient(app_for(tmp_path, plugins)):
            pass
    assert (stopped.value.reason, stopped.value.plugin) == ("hooks_invalid", "zzz")
    assert "plugin zzz: its hooks are not valid" in str(stopped.value)
    assert ran == []  # the good plugin is before the bad one in order, and still not migrated


def test_an_sdk1_plugin_loads_unchanged_beside_an_sdk2_one_and_the_registry_is_observing(
    tmp_path: Path,
) -> None:
    plugins = tmp_path / "plugins"
    plugin(plugins, "old", SDK1_PLUGIN, sdk=1, sql="CREATE TABLE p_old_t (x TEXT);")
    plugin(
        plugins,
        "new",
        SDK2_PLUGIN,
        sql="CREATE TABLE p_new_t (x TEXT);",
        requires={"features": {"old": ">=0.1.0"}},
    )
    app = app_for(tmp_path, plugins)
    with TestClient(app):
        services = app.state.chl.services
        loaded = services["plugins"]
        assert [(i.manifest.id, i.manifest.sdk, i.version_applied) for i in loaded.list()] == [
            ("new", 2, 1),
            ("old", 1, 1),
        ]
        assert loaded.get("old").context is not None and loaded.get("new").context is not None
        dispatcher = services["hooks"]
        assert {s.name: dispatcher.mode(s.name) for s in SPECS} == {
            s.name: Mode.EXECUTE if s.name == "on_unload" else Mode.OBSERVE for s in SPECS
        }  # S8: on_unload is the one hook that executes
        data = dispatcher.registry.describe_installed()
        # it requires `old` (SDK 1): the rank comes from the whole graph, so it is 1
        assert [(i["feature"], i["spec"], i["rank"]) for i in data["impls"]] == [
            ("automations", "on_event", 0),  # the core's own, in observation (S5)
            ("new", "on_state_changed", 1),
        ]
        assert [(d["feature"], d["kind"], d["name"]) for d in data["declared"]] == [
            ("old", "on_unload", "undo 1"),
        ]
        assert [(r["feature"], r["method"], r["path"]) for r in data["routes"]] == [
            ("old", "GET", "/projects/{slug}/notes"),
        ]
        assert services["plugins"].timers  # the SDK 1 timer started as always


def test_a_cycle_a_failing_register_and_a_late_registration_each_stop_with_one_sentence(
    tmp_path: Path,
) -> None:
    assert hook_load.dependency_ranks({"a": [], "b": ["a"], "c": ["b", "a"], "d": []}) == {
        "a": 0,
        "b": 1,
        "c": 2,
        "d": 0,
    }
    with pytest.raises(PluginError, match="cycle: a -> b -> a") as cycle:
        hook_load.dependency_ranks({"a": ["b"], "b": ["a"]})
    assert cycle.value.reason == "hooks_invalid"
    plugins = tmp_path / "plugins"
    boom = plugin(plugins, "boom", "def register(ctx):\n    raise ValueError('no')\n")
    manifest = discover_plugins(plugins)[0][1]
    with pytest.raises(PluginError, match=r"plugin boom: register\(ctx\) failed") as failed:
        hook_load.collect(manifest, _load_module(manifest, boom), bare(manifest), 0)
    assert failed.value.reason == "register_failed"
    ctx = bare(manifest)
    ctx.hooks.close()
    with pytest.raises(PluginError, match="inside register") as late:
        ctx.hooks.register(lambda: None)
    assert (late.value.reason, late.value.plugin) == ("hooks_invalid", "boom")
    # ranks come from the WHOLE graph: aa needs old (SDK 1), which needs zz (SDK 2)
    graph = {"aa": ["old"], "old": ["zz"], "zz": []}
    assert hook_load.dependency_ranks(graph, {"aa", "zz"}) == {"aa": 2, "old": 1, "zz": 0}
    with pytest.raises(PluginError, match="aa -> old -> aa"):  # a cycle through SDK 1 is refused
        hook_load.dependency_ranks({"aa": ["old"], "old": ["aa"]}, {"aa"})
    # a pure SDK 1 cycle must not hide a mixed one that shares a plugin with it (aa and bb are
    # SDK 1; cc is SDK 2): aa -> cc -> bb -> aa is refused
    hidden = {"aa": ["bb", "cc"], "bb": ["aa"], "cc": ["bb"]}
    with pytest.raises(PluginError, match="cycle") as mixed:
        hook_load.dependency_ranks(hidden, {"cc"})
    assert mixed.value.plugin == "cc"
    assert set(hook_load.dependency_ranks(hidden, {"zz"})) == {"aa", "bb", "cc"}  # none is SDK 2
    pure = hook_load.dependency_ranks({"x": ["y"], "y": ["x"]}, {"aa"})
    assert set(pure) == {"x", "y"}  # a cycle of SDK 1 plugins only is left alone, as ever
    # register(ctx) must be a plain function: an async def or a generator runs no code
    for name, code in (
        ("asyn", "async def register(ctx):\n    pass\n"),
        ("gen", "def register(ctx):\n    yield\n"),
    ):
        folder = plugin(plugins, name, code)
        manifest = read_manifest(folder)
        with pytest.raises(PluginError, match="returns nothing") as bad:
            hook_load.collect(manifest, _load_module(manifest, folder), bare(manifest), 0)
        assert (bad.value.reason, bad.value.plugin) == ("hooks_invalid", name)
    # a failed register leaves its context closed, and its own PluginError names its folder
    kept: list[Any] = []
    own = plugin(
        plugins, "own", "def register(ctx):\n    KEPT.append(ctx)\n    raise PluginError('x')\n"
    )
    module = _load_module(read_manifest(own), own)
    module.KEPT, module.PluginError = kept, PluginError
    with pytest.raises(PluginError) as own_error:
        hook_load.collect(read_manifest(own), module, bare(read_manifest(own)), 0)
    assert own_error.value.plugin == "own"
    with pytest.raises(PluginError, match="inside register"):
        kept[0].hooks.register(lambda: None)


ASK = "host_task.ask"
# (what the manifest declares, the capabilities the registry then holds, or how it is refused)
# `refused` is the reason word of the `PluginError` the manifest reader raises, or the exception
# class the registry raises when the manifest read is skipped on purpose
CAPABILITY_CASES = [
    ({}, ([], []), None),
    ({"commands": ["comment.create"]}, (["comment.create"], []), None),
    (
        {"commands": [ASK], "hostTasks": ["twg.bitbucket.prs"]},
        ([ASK], ["twg.bitbucket.prs"]),
        None,
    ),
    (
        {"commands": [ASK, "comment.create"], "hostTasks": ["git.gh.prs", "git.gh.commits"]},
        (["comment.create", ASK], ["git.gh.commits", "git.gh.prs"]),
        None,
    ),
    ({"hostTasks": ["twg.bitbucket.prs"]}, None, "invalid_manifest"),
    ({"commands": [ASK]}, None, "invalid_manifest"),
    ({"commands": ["comment.create", "comment.create"]}, None, "invalid_manifest"),
    ({"commands": [ASK], "hostTasks": ["git.gh.prs", "git.gh.prs"]}, None, "invalid_manifest"),
    ({"commands": [ASK], "hostTasks": ["no.such.task"]}, None, "invalid_manifest"),
    ({"commands": [ASK], "hostTasks": ["git.clone"]}, None, "invalid_manifest"),
    ({"commands": ["comment.delete"]}, None, "invalid_manifest"),
    ({"sdk": 1, "commands": ["comment.create"]}, None, "invalid_manifest"),
    # the manifest read skipped: `collect` still hands the registry the ORIGINAL list (a set made
    # there would hide the duplicate), and the registry refuses it before it publishes anything
    (
        {"commands": [ASK, ASK], "hostTasks": ["git.gh.prs"], "skip": True},
        None,
        HookRegistrationError,
    ),
]
CAPABILITY_IDS = [
    "none",
    "comment",
    "ask-with-a-task",
    "two-commands-two-tasks",
    "tasks-without-the-command",
    "the-command-without-tasks",
    "command-twice",
    "task-twice",
    "unknown-task",
    "core-only-task",
    "unknown-command",
    "sdk1-with-commands",
    "duplicate-through-collect",
]


@pytest.mark.parametrize(("declared", "held", "refused"), CAPABILITY_CASES, ids=CAPABILITY_IDS)
def test_an_sdk2_manifests_commands_and_host_tasks_reach_the_published_registry_whole(
    tmp_path: Path,
    declared: dict[str, Any],
    held: tuple[list[str], list[str]] | None,
    refused: str | type[HookRegistrationError] | None,
) -> None:
    """CL-858 (S1): what an SDK 2 manifest declares is what `collect` hands the registry (as
    tuples) and what the registry then publishes; a half pair, a duplicate and a name the core does
    not know each stop the start. A refusal is told by its exception class, its reason word and the
    plugin it names, never by its wording."""
    declared = dict(declared)
    skip = declared.pop("skip", False)
    folder = plugin(tmp_path, "asks", SDK2_PLUGIN, **declared)
    module = types.ModuleType("asks")
    module.register = lambda ctx: None  # type: ignore[attr-defined]
    registry = Registry(SPECS)
    if refused is None:
        manifest = read_manifest(folder)
        registry.publish([hook_load.collect(manifest, module, bare(manifest), 0)])
        expected = [{"feature": "asks", "commands": held[0], "host_tasks": held[1]}] if held else []
        # a feature that declares nothing holds no capabilities, and is not listed
        assert registry.describe_installed()["capabilities"] == (
            expected if any(held or ()) else []
        )
    elif isinstance(refused, str):
        with pytest.raises(PluginError) as stopped:
            read_manifest(folder)
        assert (stopped.value.reason, stopped.value.plugin) == (refused, "asks")
    else:
        assert (
            skip
        )  # only the case that bypasses the manifest read expects the registry's own class
        manifest = PluginManifest.model_validate(json.loads((folder / "plugin.json").read_text()))
        with pytest.raises(refused) as stopped_by_registry:
            registry.publish([hook_load.collect(manifest, module, bare(manifest), 0)])
        assert stopped_by_registry.value.feature_id == "asks"
        assert registry.describe_installed()["capabilities"] == []  # nothing was published


TWIN_BODY = """
    @ctx.router.get("/projects/{slug}/notes")
    def notes(slug: str):
        return {"seen": [r[0] for r in ctx.read.query("SELECT 1")]}

    ctx.every(120, lambda: None)
"""
TWIN_SDK1 = "def register(ctx):" + TWIN_BODY + "    ctx.on_unload(lambda: ctx.timers.clear())\n"
TWIN_SDK2 = "def register(ctx):" + TWIN_BODY
ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")


def test_an_sdk2_plugin_contributes_routes_and_timers_exactly_as_its_sdk1_twin_does(
    tmp_path: Path,
) -> None:
    """CL-858 (S3): the same plugin under both SDKs, loaded through the real start with a signed-in
    person on an allowed host: its route is mounted under its own prefix, off it is 409
    `plugin_off`, a real load ends with the database OPEN, the SDK 2 plugin
    declares what its manifest says, it has no `ctx.on_unload`, and the hook API lists the SDK 2
    `ctx` names. (The timers and the unload are the next test.)"""
    plugins = tmp_path / "plugins"
    plugin(plugins, "one", TWIN_SDK1, sdk=1, sql="CREATE TABLE p_one_t (x TEXT);")
    plugin(
        plugins, "two", TWIN_SDK2, sql="CREATE TABLE p_two_t (x TEXT);", commands=["comment.create"]
    )
    app = app_for(tmp_path, plugins)
    with TestClient(
        app, base_url="http://localhost", headers={"origin": Settings().public_url}
    ) as client:
        app.dependency_overrides[current_principal] = lambda: ADMIN
        loaded = app.state.chl.services["plugins"]
        dispatcher = app.state.chl.services["hooks"]
        data = dispatcher.registry.describe_installed()
        assert [(r["feature"], r["method"], r["path"]) for r in data["routes"]] == [
            ("one", "GET", "/projects/{slug}/notes"),
            ("two", "GET", "/projects/{slug}/notes"),
        ]
        assert [(j["feature"], j["cadence"]) for j in data["jobs"]] == [("one", 120), ("two", 120)]
        assert data["capabilities"] == [  # SDK 1 holds none; SDK 2 what its manifest declares
            {"feature": "two", "commands": ["comment.create"], "host_tasks": []}
        ]
        mounted = {getattr(r, "path", "") for r in app.state.plugin_routes}
        assert mounted == {f"/api/plugins/{n}/projects/{{slug}}/notes" for n in ("one", "two")}
        url = "/api/plugins/two/projects/crewhub-loops/notes"
        off = client.get(url)
        assert (off.status_code, off.json()["error"]["code"]) == (409, "plugin_off")
        two = loaded.installed["two"].context
        assert two.read is not None  # a real load ends with the database OPEN
        assert not hasattr(two, "on_unload") and not hasattr(two, "undo")
        assert dispatcher.describe_api(HOOK_API_VERSION)["ctx"] == sorted(SDK2_CTX_NAMES)


def test_the_timers_of_both_sdks_start_and_the_real_unload_runs_sdk1s_undo_only(
    tmp_path: Path,
) -> None:
    """CL-858 (S3): the loader starts the timers of an SDK 1 and an SDK 2 plugin alike (the real
    start list), and the real unload runs SDK 1's undo (here it clears its timers) and skips the SDK 2
    context, which has no undo list."""
    plugins = tmp_path / "plugins"
    plugin(plugins, "one", TWIN_SDK1, sdk=1, sql="CREATE TABLE p_one_t (x TEXT);")
    plugin(plugins, "two", TWIN_SDK2, sql="CREATE TABLE p_two_t (x TEXT);")
    app = app_for(tmp_path, plugins)
    with TestClient(app):
        loaded = app.state.chl.services["plugins"]
        started = sorted((t.plugin_id, t.seconds) for t in loaded.timers)
        assert started == [("one", 120), ("two", 120)]
        unload_plugins(loaded)
        assert loaded.installed["one"].context.timers == []
        assert len(loaded.installed["two"].context.timers) == 1


REFUSED = {  # case: (plugin code, the reason word it stops the start with)
    "a route with no project": (TWIN_SDK2.replace("/projects/{slug}/notes", "/open"), None),
    "a websocket under a project": (
        "def register(ctx):\n    ctx.router.add_api_websocket_route('/projects/{slug}/live',"
        " lambda ws: None)\n",
        "hooks_invalid",
    ),
    "a plain route under a project": (
        "def register(ctx):\n    ctx.router.add_route('/projects/{slug}/plain', lambda r: None)\n",
        "hooks_invalid",
    ),
    "a replaced router": (
        "from fastapi import APIRouter\n\ndef register(ctx):\n"
        "    ctx._router = APIRouter(prefix='/api/plugins/zzz')\n",
        "hooks_invalid",
    ),
    "an own copy of the manifest widened": (
        "def register(ctx):\n    ctx.manifest.installation_wide.append('/open')\n"
        "    ctx.router.add_api_route('/open', lambda: {}, methods=['GET'])\n",
        None,
    ),
    "a login guard copied from a core route": (
        "from fastapi import Depends\nfrom crewhub_loops.auth.deps import require_owner_or_login\n\n"
        "def register(ctx):\n    @ctx.router.get('/projects/{slug}/mine')\n"
        "    def mine(slug: str, who=Depends(require_owner_or_login)):\n        return {}\n",
        "hooks_invalid",
    ),
    "a write road the permission catalogue does not match (a newline inside the path)": (
        "def register(ctx):\n    ctx.router.add_api_route('/projects/{slug}/a\\nb',"
        " lambda slug: {}, methods=['POST'])\n",
        "hooks_invalid",
    ),
    "the database inside register, with data in it": (
        "def register(ctx):\n    ctx.project('crewhub-loops')\n",
        "hooks_invalid",
    ),
}


@pytest.mark.parametrize("case", list(REFUSED))
def test_a_refused_sdk2_plugin_stops_the_start_before_any_sdk2_migration_or_mounted_route(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-858 (S3): a good SDK 2 plugin first, then one that breaks a rule the start holds: the
    start stops with a `PluginError` naming the second plugin, NO SDK 2 migration ran and no SDK 2
    route was mounted. The cases are the road an honest mistake takes: a route with no project, a
    websocket or a plain route (kinds the boot checks do not judge), a replaced router, a widened
    own manifest copy, the database inside `register` (the seeded one holds data)."""
    code, reason = REFUSED[case]
    plugins = tmp_path / "plugins"
    plugin(plugins, "aaa", TWIN_SDK2, sql="CREATE TABLE p_aaa_t (x TEXT);")
    plugin(plugins, "zzz", code, sql="CREATE TABLE p_zzz_t (x TEXT);")
    ran: list[str] = []
    real = migrations.apply

    def spy(db: Any, plugin_id: str, folder: Path) -> int:
        ran.append(plugin_id)
        return real(db, plugin_id, folder)

    monkeypatch.setattr(migrations, "apply", spy)
    app = app_for(tmp_path, plugins)
    with pytest.raises(PluginError) as stopped, TestClient(app):
        pass
    expected = reason or "route_without_project"
    assert (stopped.value.reason, stopped.value.plugin) == (expected, "zzz")
    assert ran == [] and not getattr(app.state, "plugin_routes", [])
    if case.startswith("a login guard"):
        assert "guard is the core's" in str(
            stopped.value
        )  # the pre-migration check, not the last net


def test_an_sdk2_context_holds_the_permissions_it_was_reviewed_with() -> None:
    """CL-858 (S3): the `ctx.manifest` a plugin sees is its own copy: widening it widens nothing.
    `ctx.comment` needs `comment.create`; `ctx.host_task` needs `host_task.ask` and the task in
    `hostTasks`, with a real task name of the core. `ctx.router` cannot be replaced."""
    body = {"id": "perm", "version": "1.0.0", "title": "Perm", "sdk": 2}
    manifest = PluginManifest.model_validate(
        body | {"requires": {"hooks": ">=2.1.0 <3.0.0"}, "hostTasks": ["git.gh.commits"]}
    )
    router = APIRouter()
    ctx = Sdk2Context(manifest, object(), None, router, lambda name: None)  # type: ignore[arg-type]
    control = control_of(ctx)
    ctx.id = "other"  # the context decides from the frozen copy, not from this
    ctx.manifest.commands.append("comment.create")
    ctx.manifest.commands.append("host_task.ask")
    ctx.manifest.host_tasks.append("twg.bitbucket.prs")
    ctx.manifest.hosts.append("evil.example")
    assert (
        manifest.commands == []
        and manifest.hosts == []
        and manifest.host_tasks == ["git.gh.commits"]
    )
    with control.register():  # a test plays the loader
        pass
    control.open()
    with pytest.raises(PluginError, match="comment.create") as refused:
        ctx.comment("T-1", actor_id="a", text="x")
    assert refused.value.plugin == "perm"
    principal: Any = SimpleNamespace(is_human=True, id="u")
    for task in ("git.gh.commits", "twg.bitbucket.prs"):  # no `host_task.ask`: none is asked
        with pytest.raises(PluginError, match="not a host task it declares"):
            ctx.host_task(task, {}, asked_by=principal)
    assert loader_state.of(ctx).reviewed.hosts == ()  # the added host is not a host of the plugin
    with pytest.raises(AttributeError):
        ctx.router = APIRouter()  # type: ignore[misc]
    assert ctx.router is router


def test_the_sdk2_context_names_are_one_closed_list_without_the_removed_sdk1_names() -> None:
    """CL-858 (S3): what an SDK 2 plugin may call on `ctx` is `SDK2_CTX_NAMES`, equal to the public
    names of a context (a new name on the base class is a deliberate change of the hook API); the
    CL-768 stubs and SDK 1's undo road are not among them."""
    manifest = PluginManifest.model_validate(
        {"id": "names", "version": "1.0.0", "title": "Names", "sdk": 2}
    )
    ctx = Sdk2Context(manifest, None, None, APIRouter(), lambda name: None)  # type: ignore[arg-type]
    public = {n for n in dir(ctx) if not n.startswith("_")}
    assert public == set(SDK2_CTX_NAMES) and len(SDK2_CTX_NAMES) == len(set(SDK2_CTX_NAMES))
    for gone in ("on_unload", "undo", "in_register", "usable_machine", "machine_label"):
        assert gone not in SDK2_CTX_NAMES


def test_overwriting_the_old_private_attributes_of_a_context_changes_no_decision() -> None:
    """CL-858 (S3, structural round): the context decides nothing; the loader's table does. A
    plugin that assigns the names that used to hold the window, the frozen manifest, the router, the
    id, the gate or the secret reader changes nothing: the database stays shut, the command is
    refused, the router and the id stay the loader's."""
    manifest = PluginManifest.model_validate(
        {"id": "kept", "version": "1.0.0", "title": "Kept", "sdk": 2}
    )
    router = APIRouter()
    ctx = Sdk2Context(manifest, object(), None, router, lambda name: "real")  # type: ignore[arg-type]
    other = APIRouter()
    for name, value in {
        "_state_of": lambda: Window.OPEN,
        "_gate_database": lambda: None,
        "_reviewed": SimpleNamespace(commands=("comment.create",), hosts=("evil.example",)),
        "_plugin_id": "someone-else",
        "_set_router": lambda r: None,
        "_router": other,
        "_secret": lambda name: "fake",
        "_control": WindowControl(),
        "_SHUT_UNTIL_OPENED": False,
    }.items():
        setattr(ctx, name, value)
    with pytest.raises(PluginError) as shut:
        ctx.read  # noqa: B018
    assert (shut.value.reason, shut.value.plugin) == ("hooks_invalid", "kept")
    with pytest.raises(PluginError, match="comment.create"):
        ctx.comment("T-1", actor_id="a", text="x")
    assert ctx.router is router and loader_state.of(ctx).plugin_id == "kept"
    with control_of(ctx).register():
        pass
    control_of(ctx).open()
    assert ctx.secret("x") == "real"  # the secret reader is the loader's, not the attribute


def test_plugin_source_may_not_name_ctx_internals_or_the_loaders_table(tmp_path: Path) -> None:
    """CL-858 (S3, structural round): the scan over plugin source refuses `ctx._anything` (also
    under another parameter name) and any import of the loader's table; the repository's own
    plugins are clean; an SDK 2 plugin that names one stops the start before it is imported."""
    for bad in (
        "def register(ctx):\n    ctx._reviewed = None\n",
        "def register(c):\n    c._router = None\n",
        "from crewhub_loops.plugins import loader_state\n",
        "import crewhub_loops.plugins.loader_state\n",
    ):
        assert internal_references(bad), bad
    assert not internal_references("def register(ctx):\n    ctx.every(60, lambda: None)\n")
    for path in sorted((ROOT / "plugins").glob("*/plugin.py")):
        assert not internal_references(path.read_text()), path
    folder = plugin(tmp_path, "peeker", "def register(ctx):\n    ctx._router = None\n")
    manifest = read_manifest(folder)
    with pytest.raises(PluginError) as refused:
        _load_module(manifest, folder)
    assert (refused.value.reason, refused.value.plugin) == ("hooks_invalid", "peeker")


def _loader_alone(tmp_path: Path, plugins: Path) -> Any:
    """What `setup_plugins` returns for a fresh migrated database and a bare app."""
    db = Database(":memory:")
    migrated(db)
    state = AppState(
        settings=Settings(
            state_dir=tmp_path,
            db_path=Path(":memory:"),
            uploads_dir=tmp_path / "uploads",
            config_dir=ROOT / "config",
            plugins_dir=plugins,
            watchdog_mode="off",
        ),
        db=db,
        bus=Bus(),
    )
    return setup_plugins(FastAPI(docs_url=None, redoc_url=None, openapi_url=None), state)


def test_every_start_says_once_for_each_sdk1_plugin_and_for_no_sdk2_one(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    plugins = tmp_path / "plugins"
    plugin(plugins, "old-a", SDK1_PLUGIN, sdk=1, sql="CREATE TABLE p_old_a_t (x TEXT);")
    plugin(plugins, "old-b", SDK1_PLUGIN, sdk=1, sql="CREATE TABLE p_old_b_t (x TEXT);")
    plugin(plugins, "new", SDK2_PLUGIN, sql="CREATE TABLE p_new_t (x TEXT);")
    line = "plugin {}: sdk 1 is deprecated; see docs/plugins.md, section 12"
    for start in range(2):  # a second start in the same process says it again
        caplog.clear()
        with caplog.at_level("WARNING", logger="crewhub_loops.plugins.loader"):
            registry = _loader_alone(tmp_path / f"start{start}", plugins)
        assert [r.getMessage() for r in caplog.records] == [
            line.format("old-a"),
            line.format("old-b"),
        ]
        assert [i.manifest.id for i in registry.list()] == ["new", "old-a", "old-b"]  # all load


def test_a_plugin_cannot_register_a_watchdog_decision_hook_however_it_marks_the_function(
    tmp_path: Path,
) -> None:
    """CL-859 W1: the four decision hooks are declared, not open: `collect` refuses a function marked
    for one of them (the marker is importable by a plugin today, so it is the mark that counts), and
    reads the name as the registry does (a `str`-enum member counts too), while `on_state_changed`,
    declared only since 2.1, still takes a registration."""
    assert DECISION_HOOKS == {s.name for s in DECISION_SPECS}  # the refused names ARE the specs
    plugins = tmp_path / "plugins"
    code = (
        "import enum\n"
        "from crewhub_loops.hooks import hookimpl\n\n"
        "class Name(str, enum.Enum):\n"
        "    HOOK = {hook!r}\n\n"
        "def register(ctx):\n"
        "    @hookimpl({spelled})\n"
        "    def impl():\n"
        "        return None\n\n"
        "    ctx.hooks.register(impl)\n"
    )

    def load(spelled: str, hook: str) -> object:
        folder = plugin(plugins, "hello", code.format(hook=hook, spelled=spelled))
        manifest = discover_plugins(plugins)[0][1]
        try:
            return hook_load.collect(manifest, _load_module(manifest, folder), bare(manifest), 0)
        finally:
            shutil.rmtree(folder)

    for name in sorted(DECISION_HOOKS):
        for spelled in (repr(name), "Name.HOOK"):  # plain text, and an enum member that equals it
            with pytest.raises(PluginError, match="not open to plugins yet") as refused:
                load(spelled, name)
            assert (refused.value.reason, refused.value.plugin) == ("hooks_invalid", "hello")
            assert name in str(refused.value)
    assert load("'on_state_changed'", "on_state_changed")
    assert load("Name.HOOK", "on_state_changed")


def test_a_mark_that_is_not_an_implementation_mark_gets_the_registrys_named_refusal(
    tmp_path: Path,
) -> None:
    """The refusal never turns a hand-set mark into a bare AttributeError: `collect` passes it on and
    the registry says the function is not marked with @hookimpl."""
    plugins = tmp_path / "plugins"
    code = (
        "def register(ctx):\n"
        "    def impl():\n"
        "        return None\n\n"
        "    impl.__chl_hookimpl__ = 'on_observation'\n"
        "    ctx.hooks.register(impl)\n"
    )
    folder = plugin(plugins, "hello", code)
    manifest = discover_plugins(plugins)[0][1]
    registration = hook_load.collect(manifest, _load_module(manifest, folder), bare(manifest), 0)
    with pytest.raises(HookRegistrationError, match="not marked with @hookimpl"):
        Registry(SPECS).publish([registration])
