"""CL-915: an update does not stop a server over a plugin of somebody else that no longer fits: the server starts without it, says so,
and touches nothing it owns. One of OUR plugins that does not fit still stops the start. In memory."""

import json
import logging
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI

from crewhub_loops.api import security
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.routers import health
from crewhub_loops.api.routers.plugins import list_plugins
from crewhub_loops.api.state import AppState
from crewhub_loops.api.stream import EventFilter, fetch_events
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automation_decider, feature_catalogue
from crewhub_loops.domain.feature_inventory import OUR_PLUGIN_IDS
from crewhub_loops.domain.notifications import update_prefs
from crewhub_loops.domain.tx import verified_storage
from crewhub_loops.hooks.nudge_views import DECISION_HOOKS
from crewhub_loops.hooks.spec import Kind
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins import bundled, check, fit, loader, loader_state
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.hook_load import HOOKS_SERVICE_KEY
from crewhub_loops.plugins.loader import PluginRegistry, setup_plugins
from crewhub_loops.settings import Settings
from lifecycle_world import hand_over_row
from world_db import migrated


@pytest.fixture
def db() -> Database:
    made = Database(":memory:")
    migrated(made)
    return made


def add(directory: Path, plugin_id: str, **manifest: Any) -> None:
    """A plugin with a table, whose code fails loudly when anything imports it."""
    folder = directory / plugin_id
    (folder / "migrations").mkdir(parents=True)
    fields = {"id": plugin_id, "version": "1.0.0", "title": plugin_id, "sdk": 2, **manifest}
    fields.setdefault("requires", {"hooks": ">=2.0.0 <3.0.0"})
    (folder / "plugin.json").write_text(json.dumps(fields))
    (folder / "plugin.py").write_text("raise RuntimeError('it ran')\n")
    table = f"p_{plugin_id.replace('-', '_')}_notes"
    (folder / "migrations" / "001_init.sql").write_text(f"CREATE TABLE {table} (id TEXT);")


def state_for(directory: Path, db: Database) -> AppState:
    settings = Settings(
        state_dir=directory, db_path=Path(":memory:"), plugins_dir=directory, watchdog_mode="off"
    )
    return AppState(settings=settings, db=db, bus=Bus())


def load(directory: Path, db: Database) -> PluginRegistry:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    return setup_plugins(app, state_for(directory, db))


def keep(db: Database, plugin_id: str) -> None:
    with db.write() as w:
        w.execute(
            "INSERT INTO plugin_schema (plugin_id, version, checksum) VALUES (?, 1, ?)",
            (plugin_id, "0" * 64),
        )


MISFITS: list[tuple[str, dict[str, Any], str]] = [
    ("deploy", {}, "reserved_id"),
    ("intake", {}, "reserved_id"),  # the name of our own, which is no plugin here yet
    ("notes-v2", {}, "prefix_overlap"),  # `notes` is kept here
    ("future", {"sdk": 2, "requires": {"hooks": ">=99.0.0"}}, "hook_version"),
    # what it asks for besides is for the server it was made for: the range is read first
    (
        "future-tools",
        {
            "sdk": 2,
            "requires": {"hooks": ">=99.0.0"},
            "commands": ["new.command"],
            "hostTasks": ["new.task"],
            "secrets": ["token"],
        },
        "hook_version",
    ),
    ("newer", {"sdk": 99}, "sdk_version"),
    # nor does the project access it asks for stop the start (CL-854)
    (
        "future-access",
        {
            "sdk": 2,
            "requires": {"hooks": ">=99.0.0"},
            "access": {"permissions": [{"action": "new.action"}]},
        },
        "hook_version",
    ),
    (
        "newer-access",
        {"sdk": 99, "access": {"permissions": [{"action": "ticket.edit"}]}},
        "sdk_version",
    ),
    (
        "wants-more",  # a check that no plugin may have
        {
            "sdk": 2,
            "requires": {"hooks": ">=2.0.0 <3.0.0"},
            "access": {"permissions": [{"action": "comment.create", "guards": ["a"]}]},
        },
        "check_not_allowed",
    ),
]


@pytest.mark.parametrize(("plugin_id", "manifest", "reason"), MISFITS)
def test_the_server_starts_without_a_plugin_that_no_longer_fits(
    tmp_path: Path,
    db: Database,
    caplog: pytest.LogCaptureFixture,
    plugin_id: str,
    manifest: dict[str, Any],
    reason: str,
) -> None:
    keep(db, "notes")
    add(tmp_path, plugin_id, **manifest)
    with caplog.at_level(logging.ERROR):
        registry = load(tmp_path, db)
    assert registry.list() == [] and registry.timers == []
    assert [(p.id, p.reason) for p in registry.left_out] == [(plugin_id, reason)]
    # the exact line: a release check counts it
    counted, *more = [r.getMessage() for r in caplog.records]
    assert counted == f"plugin {plugin_id}: left out ({reason})"
    assert len(more) == (plugin_id in fit.NOT_OURS_IS_LEFT_OUT)  # which folder, what does not run
    # it did not migrate, and what was kept is still there
    assert db.query("SELECT name FROM sqlite_master WHERE name GLOB 'p_*_notes'") == []
    assert [r[0] for r in db.query("SELECT plugin_id FROM plugin_schema")] == ["notes"]


def test_an_sdk1_plugin_is_left_out_with_what_its_maker_must_do_and_keeps_all_it_had(
    tmp_path: Path, db: Database
) -> None:
    """CL-889: SDK 1 is gone. The plugin was on in a project, with rows and a secret."""
    add(
        tmp_path,
        "old",
        sdk=1,
        requires={},
        secrets=["token"],
        hosts=["api.example.com"],
        installationWide=["/status"],
        hostTasks=["a.task.of.then"],
    )
    keep(db, "old")
    with db.write() as w:
        w.execute("CREATE TABLE p_old_notes (id TEXT)")
        w.execute("INSERT INTO p_old_notes VALUES ('kept')")
        w.execute(
            "INSERT INTO principals (id, kind, display_name, created_at)"
            " VALUES ('ada', 'user', 'Ada', '2026-01-01')"
        )
        w.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES ('p1', 'one', 'ONE', 'One', 'ada', '2026-01-01', '2026-01-01')"
        )
        w.execute(
            "INSERT INTO project_plugins (project_id, plugin_id, enabled, revision, updated_at,"
            " updated_by) VALUES ('p1', 'old', 1, 1, '2026-01-01', 'ada')"
        )
        w.execute(
            "INSERT INTO plugin_secrets (plugin_id, name, nonce, ciphertext, updated_at,"
            " updated_by) VALUES ('old', 'token', zeroblob(12), zeroblob(4114), '2026-01-01', 'ada')"
        )
    owned = ("p_old_notes", "project_plugins", "plugin_secrets", "plugin_schema")
    before = [[tuple(r) for r in db.query(f"SELECT * FROM {t}")] for t in owned]
    registry = load(tmp_path, db)
    assert registry.list() == [] and [p.reason for p in registry.left_out] == ["sdk_version"]
    said = registry.left_out[0].message
    assert "made for sdk 1, this server speaks sdk 2. Its maker has to move it to sdk 2" in said
    assert "docs/plugins.md in the crewhub repository, section 12" in said
    assert [[tuple(r) for r in db.query(f"SELECT * FROM {t}")] for t in owned] == before
    # an old copy of one of ours stops the start, and its maker is us
    add(tmp_path, "hello", sdk=1)
    with pytest.raises(PluginError, match="put back the folder of this version"):
        load(tmp_path, db)


def test_a_signed_in_person_reads_what_is_left_out_and_our_own_feature_stays(
    tmp_path: Path, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(tmp_path, "deploy")
    state = state_for(tmp_path, db)
    setup_plugins(FastAPI(docs_url=None, redoc_url=None, openapi_url=None), state)
    monkeypatch.setattr(health, "_connects", lambda *_: False)  # no port is tried
    monkeypatch.setattr(health, "_watchdog_health", lambda _: None)  # no watchdog here
    ada = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")

    def body(who: Principal | None) -> dict[str, Any]:
        return health.health(SimpleNamespace(state=SimpleNamespace(principal=who)), state)  # type: ignore[arg-type]

    assert body(ada)["leftOut"] == [{"id": "deploy", "reason": "reserved_id"}]
    assert "leftOut" not in body(None)  # not for a stranger
    listed = list_plugins(state, ada)
    assert listed.plugins == [] and [p.id for p in listed.left_out] == ["deploy"]
    # the built-in feature of the same name is not taken for the plugin that is gone
    assert "deploy" in feature_catalogue._available(state.services["plugins"])


def manifest_of(plugin_id: str, *needs: str) -> PluginManifest:
    return PluginManifest.model_validate(
        {
            "id": plugin_id,
            "version": "1.0.0",
            "title": plugin_id,
            "sdk": 2,
            "requires": {"features": {n: ">=1.0.0" for n in needs}},
        }
    )


def test_a_plugin_that_needs_a_left_out_one_is_left_out_with_the_chain() -> None:
    out = fit.left_out(
        [
            manifest_of("aaa", "middle"),
            manifest_of("middle", "deploy", "aaa"),  # and they need each other
            manifest_of("deploy"),
            manifest_of("missing", "not-here"),  # not installed is only reported, as ever
            manifest_of("releases-view", "releases"),  # our own feature: it is there
            manifest_of("hello", "deploy"),  # one of ours keeps running
        ],
        {},
        foreign={"deploy"},
    )
    assert [(p.id, p.reason, p.chain) for p in out] == [
        ("aaa", "requires_left_out", ("middle", "deploy")),
        ("deploy", "reserved_id", ()),
        ("middle", "requires_left_out", ("deploy",)),
    ]
    assert "aaa: it needs middle, which needs deploy, and that is left out. plugin deploy:" in (
        out[0].message
    )


def test_a_plugin_of_ours_that_does_not_fit_stops_the_start(tmp_path: Path, db: Database) -> None:
    keep(db, "git-tools")
    add(tmp_path, "git")  # its tables would include the kept ones
    with pytest.raises(PluginError) as clash:
        load(tmp_path, db)
    assert (clash.value.reason, clash.value.plugin) == ("prefix_overlap", "git")
    with pytest.raises(PluginError) as changed:  # a built-in that is not the approved package
        fit.left_out([manifest_of("release-report")], {}, genuine=())
    assert changed.value.reason == "reserved_id"
    assert db.query("SELECT 1 FROM events WHERE type = 'plugin.left_out'") == []


@pytest.mark.parametrize("name", sorted(fit.NOT_OURS_IS_LEFT_OUT))
def test_a_folder_with_one_of_our_names_that_is_not_ours_is_left_out(
    tmp_path: Path, db: Database, name: str
) -> None:
    """The server starts and runs nothing of it. Our genuine package that does not fit still stops."""
    add(tmp_path, name)  # its code fails loudly when anything imports it
    registry = load(tmp_path, db)
    assert [(p.id, p.reason) for p in registry.left_out] == [(name, "reserved_id")]
    assert not registry.installed and not registry.builtins
    rows = feature_catalogue.project_catalogue(db, registry, "no-project")
    (row,) = [e for e in rows if e.kind == "switch" and e.id == name]
    assert row.left_out == "reserved_id"  # and a person sees it beside the switch
    assert db.query("SELECT 1 FROM plugin_schema") == []
    too_new = fit.Misfit("hook_version", PluginError("too new", reason="hook_version", plugin=name))
    with pytest.raises(PluginError, match="too new"):
        fit.left_out([manifest_of(name)], {name: too_new}, genuine={name})


def test_a_left_out_automations_folder_lets_the_server_start_when_the_plugin_decides(
    tmp_path: Path, db: Database
) -> None:
    add(tmp_path, "automations")
    state = state_for(tmp_path, db)
    state.settings.automations_plugin = "on"
    registry = setup_plugins(FastAPI(docs_url=None, redoc_url=None, openapi_url=None), state)
    assert [p.id for p in registry.left_out] == ["automations"]
    assert automation_decider.paused(db)  # the events wait, core does not take over
    automation_decider.use(db, None)


def test_an_automations_plugin_that_is_absent_or_removed_lets_the_server_start_and_the_events_wait(
    tmp_path: Path, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = state_for(tmp_path, db)
    state.settings.automations_plugin = "on"
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    record = bundled.Removal("automations", "owner", "2026-01-01T00:00:00Z", "not wanted", 1)
    for removals in ({}, {"automations": record}):
        monkeypatch.setattr(bundled, "read_removals", lambda db, found=removals: found)
        setup_plugins(app, state)
        assert automation_decider.paused(db)  # the events wait, core does not take over
        automation_decider.use(db, None)


def test_our_own_plugins_are_the_folders_this_repository_ships() -> None:
    plugins = Path(__file__).resolve().parents[3] / "plugins"
    folders = {
        p.name for p in plugins.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))
    }
    assert folders == fit.SHIPPED_PLUGINS | OUR_PLUGIN_IDS


@pytest.mark.parametrize("theirs", [None, "intake-other", "intake"])
def test_the_server_starts_with_our_intake_and_leaves_out_another(
    tmp_path: Path, db: Database, monkeypatch: pytest.MonkeyPatch, theirs: str | None
) -> None:
    """CL-855: ours is storage only, and off. A plugin of somebody else that would own its tables
    is left out and nothing of it is touched; Intake then waits, and the server starts."""
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: tmp_path)
    if theirs != "intake":
        shutil.copytree(
            bundled.plugins_dir_for(Path(bundled.__file__)) / "intake", tmp_path / "intake"
        )
    if theirs:
        add(tmp_path, theirs)
    add(tmp_path, "notes")
    (tmp_path / "notes" / "plugin.py").write_text("def register(ctx):\n    return None\n")
    for _ in range(2):  # and at the next start
        state = state_for(tmp_path, db)
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        registry = setup_plugins(app, state)
        # CL-856: ours is installed only on verified storage
        assert [i.manifest.id for i in registry.list()] == (
            ["notes"] if theirs else ["intake", "notes"]
        )
        assert [p.id for p in registry.left_out] == ([theirs] if theirs else [])
        assert state.services["intake_storage"] == ("unavailable" if theirs else "off")
        tables = db.query("SELECT name FROM sqlite_schema WHERE name GLOB 'p_intake_*'")
        assert bool(tables) is (theirs is None)
        assert bool(verified_storage(db)) is (theirs is None)


def test_the_rename_we_advise_works_for_a_plugin_with_tables(tmp_path: Path, db: Database) -> None:
    """The steps of docs/plugins.md, one by one; its code reads its own table."""
    keep(db, "deploy")
    with db.write() as w:
        w.execute("CREATE TABLE p_deploy_notes (id TEXT)")
        w.execute("INSERT INTO p_deploy_notes VALUES ('kept')")
    add(tmp_path, "deploy")
    old, new = tmp_path / "deploy", tmp_path / "my-deploy"
    (old / "plugin.py").write_text("TABLE = 'p_deploy_notes'\n\ndef register(ctx):\n    pass\n")
    advice = load(tmp_path, db).left_out[0].message
    assert "its folder, its id, and every p_deploy_ name in its migrations and code" in advice
    # no name of our own making: a plugin that is gone may have left its switches or secrets there
    assert "take a name that no plugin had here before" in advice and "my-" not in advice

    def replace(path: Path, was: str, now: str) -> None:
        path.write_text(path.read_text().replace(was, now))

    old.rename(new)
    replace(new / "plugin.json", '"deploy"', '"my-deploy"')
    with pytest.raises(PluginError) as half:  # the folder and the id alone are not enough
        load(tmp_path, db)
    assert half.value.reason == "migration_refused"
    replace(new / "migrations" / "001_init.sql", "p_deploy_", "p_my_deploy_")
    replace(new / "plugin.py", "p_deploy_", "p_my_deploy_")
    registry = load(tmp_path, db)
    assert [i.manifest.id for i in registry.list()] == ["my-deploy"] and registry.left_out == ()
    ctx = registry.installed["my-deploy"].context
    table = sys.modules[loader_state.module_name("my-deploy")].TABLE
    assert ctx is not None and ctx.read.query(f"SELECT id FROM {table}") == []
    assert [r[0] for r in db.query("SELECT id FROM p_deploy_notes")] == ["kept"]


def test_our_feature_of_the_same_name_does_not_count_as_absent(
    tmp_path: Path, db: Database
) -> None:
    add(tmp_path, "deploy")
    state = state_for(tmp_path, db)
    setup_plugins(FastAPI(docs_url=None, redoc_url=None, openapi_url=None), state)
    graph = state.services[HOOKS_SERVICE_KEY].enablement_graph
    assert "deploy" in graph.versions and "deploy" not in graph.absent


def test_the_notice_never_stops_a_start_and_waits_for_the_last_refusal(
    tmp_path: Path, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[object] = []

    def fails(*args: object) -> None:
        told.append(args)
        raise RuntimeError("no notice today")

    monkeypatch.setattr(loader, "tell_admins_left_out", fails)
    add(tmp_path, "deploy")
    assert [p.id for p in load(tmp_path, db).left_out] == ["deploy"]
    assert len(told) == 1
    monkeypatch.setattr(security, "assert_route_kinds_known", fails)  # the last thing that can stop
    with pytest.raises(RuntimeError):
        load(tmp_path, db)
    assert len(told) == 2 and len(told[1]) == 1  # type: ignore[arg-type]  # the refusal, no notice


def test_every_admin_hears_it_once_per_plugin_and_version(tmp_path: Path, db: Database) -> None:
    with db.write() as w:
        for who, role in (("ada", "admin"), ("bob", "admin"), ("cy", "member")):
            w.execute(
                "INSERT INTO principals (id, kind, display_name, created_at)"
                " VALUES (?, 'user', ?, '2026-01-01T00:00:00Z')",
                (who, who),
            )
            w.execute(
                "INSERT INTO users (principal_id, role, updated_at)"
                " VALUES (?, ?, '2026-01-01T00:00:00Z')",
                (who, role),
            )

    def heard(who: str) -> list[tuple[str, str]]:
        flt = EventFilter(viewer_id=who, notify_for=who)
        rows, _ = fetch_events(db, after=0, limit=50, flt=flt)
        return [
            (e["payload"]["pluginId"], e["payload"]["version"])
            for e in rows
            if e.get("notify") == "plugin_left_out"
        ]

    add(tmp_path, "deploy")
    load(tmp_path, db)
    load(tmp_path, db)  # the next start says nothing new
    path = tmp_path / "deploy" / "plugin.json"
    path.write_text(path.read_text().replace("1.0.0", "1.1.0"))
    load(tmp_path, db)
    both = [("deploy", "1.0.0"), ("deploy", "1.1.0")]
    assert (heard("ada"), heard("bob"), heard("cy")) == (both, both, [])
    update_prefs(db, "bob", types={"plugin_left_out": False})
    assert heard("bob") == []


def test_no_hook_open_to_other_plugins_can_refuse() -> None:
    """A left-out plugin's hooks do not run, so a refusal it made would silently be gone. Today it can make none. If this fails, a
    refusing hook was opened to plugins of somebody else: first let `plugin.json` declare it and refuse an undeclared one at
    `register`, so it can be read before the code runs, and say on the plugin's card and in the log that its refusals are off."""
    opened = {s.name: s.kind for s in SPECS if s.name not in DECISION_HOOKS}
    assert opened.pop("on_unload") is Kind.COLLECT  # at shutdown; what it returns is ignored
    assert set(opened.values()) <= {Kind.ISOLATE, Kind.DEFERRED}


@pytest.mark.parametrize("name", sorted(fit.NOT_OURS_IS_LEFT_OUT))
@pytest.mark.parametrize(("needed", "ours"), [(False, True), (True, True), (True, False)])
def test_a_folder_in_our_name_is_told_with_what_does_not_run(
    tmp_path: Path,
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    name: str,
    needed: bool,
    ours: bool,
) -> None:
    if ours:  # else a server with a plugins folder of its own
        monkeypatch.setattr(loader.bundled, "program_plugins_dir", lambda: tmp_path)
    add(tmp_path, name)
    state = state_for(tmp_path, db)
    setting, value, stops = loader._NEEDED_BY[name]
    if needed:
        setattr(state.settings, setting, value)
        if name in bundled.LIFECYCLES:  # these decide only once an earlier start handed them over
            hand_over_row(db)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    setup_plugins(app, state)
    (said,) = [r.getMessage() for r in caplog.records if str(tmp_path / name) in r.getMessage()]
    if not ours and name in loader._OPTIONAL_ELSEWHERE:
        needed = False
    assert said.endswith(f"needs it: {stops}" if needed else "so nothing else stops")


_PUT_BACK = "put back the folder of this version"
_OURS = "came with crewhub and holds what does not belong there: 'plugins/deploy/notes.txt'"


@pytest.mark.parametrize(
    ("wrong", "strange"),
    [
        ("a strange file", ("notes.txt",)),
        ("a changed file", ()),
        ("a missing file", ()),
        ("another version", ()),
        ("a strange and a changed file", ()),
        ("a plugins folder elsewhere", ()),
    ],
)
def test_each_thing_that_is_wrong_with_a_folder_in_our_name_has_one_sentence(
    tmp_path: Path,
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    wrong: str,
    strange: tuple[str, ...],
) -> None:
    """The page and the log agree: take out what is named, or put back the folder. Never both."""
    program = tmp_path / "program"
    monkeypatch.setattr(loader.bundled, "program_plugins_dir", lambda: program)
    add(program, "deploy")
    package = program / "deploy"
    entry = {
        "id": "deploy",
        "version": "1.0.0",
        "sdk": 2,
        "package_sha256": bundled.package_sha256(package),
        "files": ["migrations/001_init.sql", "plugin.json", "plugin.py"],
    }
    (program / "bundled.json").write_text(json.dumps({"format": 1, "plugins": [entry]}))
    assert loader.discover_plugins(program).genuine == {"deploy"}  # nothing is wrong yet
    directory = program
    if "strange" in wrong:
        (package / "notes.txt").write_text("mine")
    if "changed" in wrong:
        (package / "plugin.py").write_text("# mine")
    if "missing" in wrong:
        (package / "migrations" / "001_init.sql").unlink()
    if "version" in wrong:
        manifest = json.loads((package / "plugin.json").read_text())
        (package / "plugin.json").write_text(json.dumps({**manifest, "version": "0.9.0"}))
    if "elsewhere" in wrong:
        directory = tmp_path / "own"
        add(directory, "deploy")
        (directory / "deploy" / "notes.txt").write_text("mine")

    (left,) = load(directory, db).left_out
    (line,) = [r.getMessage() for r in caplog.records if str(directory) in r.getMessage()]
    assert left.strange == strange  # the page shows its own sentence for these names
    assert [_OURS in said for said in (left.message, line)] == [bool(strange)] * 2
    assert (_PUT_BACK in left.message) != bool(strange)
    assert ("is not crewhub's own, unchanged package" in line) != bool(strange)


def test_a_damaged_row_without_a_plugin_id_does_not_stop_the_server(
    db: Database, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    keep(db, "notes")
    with db.write() as w:
        w.execute("INSERT INTO plugin_schema (plugin_id, version, checksum) VALUES (NULL, 7, 'x')")
    add(tmp_path, "notes-v2")
    assert [p.id for p in load(tmp_path, db).left_out] == ["notes-v2"]  # the good row still counts
    assert "row 2 of plugin_schema has no plugin id (schema version 7)" in caplog.text
    assert db.query_one("SELECT version FROM plugin_schema WHERE plugin_id IS NULL")["version"] == 7  # type: ignore[index]
    with db.write() as w:
        assert check.read_kept(w)[1] == ["notes"]  # the check before an update says the same
