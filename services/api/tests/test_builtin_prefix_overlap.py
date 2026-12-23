"""A plugin whose name was free may not stop the server because a later version ships a built-in with an overlapping
name (`release` and the built-in `release-report`). A genuine built-in WITHOUT tables is spared; every other overlap is
refused, or leaves out a plugin of somebody else that overlaps kept tables. In memory: the real built-in packages, copied next to a plugin made here."""

import ast
import json
import shutil
from pathlib import Path

import pytest
from fastapi import FastAPI

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.state import AppState
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.tx import Tx
from crewhub_loops.plugins import bundled, context, loader
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.settings import Settings
from world_db import migrated

SHIPPED = Path(__file__).resolve().parents[3] / "plugins"
BUILT_INS = (
    "automations",
    "deploy",
    "milestones",
    "release-report",
    "releases",
    "scheduled-tasks",
    "watchdog-nudge",
)
NEIGHBOURS = [  # a plugin's id, and the built-in it overlaps
    ("release", "release-report"),
    ("release-report-x", "release-report"),
    ("watchdog", "watchdog-nudge"),
    ("watchdog-nudge-x", "watchdog-nudge"),
    ("automations-extra", "automations"),
    ("milestones-extra", "milestones"),
    ("releases-extra", "releases"),
    ("deploy-extra", "deploy"),
]


@pytest.fixture(scope="module", autouse=True)
def _distributions_read_once() -> None:
    bundled._allowed_top_level()  # cached for the process: not on the first test's clock


@pytest.fixture
def program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The program's own plugins folder, with the real built-ins and their real inventory."""
    folder = tmp_path / "program"
    for name in BUILT_INS:
        shutil.copytree(SHIPPED / name, folder / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(SHIPPED / "bundled.json", folder / "bundled.json")
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: folder)
    return folder


@pytest.fixture
def db() -> Database:
    made = Database(":memory:")
    migrated(made)
    return made


def table_of(plugin_id: str) -> str:
    return f"p_{plugin_id.replace('-', '_')}_notes"


def add(directory: Path, plugin_id: str, tables: bool) -> None:
    folder = directory / plugin_id
    folder.mkdir(parents=True)
    manifest = {"id": plugin_id, "version": "0.1.0", "title": plugin_id, "sdk": 2}
    manifest["requires"] = {"hooks": ">=2.0.0 <3.0.0"}
    (folder / "plugin.json").write_text(json.dumps(manifest))
    (folder / "plugin.py").write_text("def register(ctx):\n    pass\n")
    if tables:
        add_migration(folder, plugin_id)


def add_migration(folder: Path, plugin_id: str) -> None:
    (folder / "migrations").mkdir()
    (folder / "migrations" / "001_init.sql").write_text(
        f"CREATE TABLE {table_of(plugin_id)} (id TEXT);"
    )


def keep(db: Database, plugin_id: str) -> None:
    """What a removed plugin leaves behind: its table and its row."""
    with db.write() as w:
        w.execute(f"CREATE TABLE {table_of(plugin_id)} (id TEXT)")
        w.execute(
            "INSERT INTO plugin_schema (plugin_id, version, checksum) VALUES (?, 1, ?)",
            (plugin_id, "0" * 64),
        )


def approve(program: Path, plugin_id: str) -> None:
    """The changed package is the reviewed one: its new hash goes into the inventory."""
    path = program / "bundled.json"
    data = json.loads(path.read_text())
    for entry in data["plugins"]:
        if entry["id"] == plugin_id:
            entry["package_sha256"] = bundled.package_sha256(program / plugin_id)
    path.write_text(json.dumps(data))


def load(tmp_path: Path, program: Path, db: Database) -> loader.PluginRegistry:
    settings = Settings(
        state_dir=tmp_path, db_path=Path(":memory:"), plugins_dir=program, watchdog_mode="off"
    )
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    return loader.setup_plugins(app, AppState(settings=settings, db=db, bus=Bus()))


def refused(tmp_path: Path, program: Path, db: Database) -> str:
    """The start is refused, and no plugin table was made: the reason word."""

    def tables() -> set[str]:
        return {r[0] for r in db.query("SELECT name FROM sqlite_master WHERE name GLOB 'p_*'")}

    before = tables()
    with pytest.raises(PluginError) as caught:
        load(tmp_path, program, db)
    assert tables() == before
    return caught.value.reason


@pytest.mark.parametrize("state", ["present", "present with tables", "removed, row kept"])
@pytest.mark.parametrize(("plugin_id", "_built_in"), NEIGHBOURS)
def test_a_plugin_next_to_a_built_in_without_tables_starts(
    tmp_path: Path, program: Path, db: Database, plugin_id: str, _built_in: str, state: str
) -> None:
    expected = set(BUILT_INS)
    if state == "removed, row kept":
        keep(db, plugin_id)
    else:
        add(program, plugin_id, tables=state == "present with tables")
        expected.add(plugin_id)
    assert set(load(tmp_path, program, db).installed) == expected
    if plugin_id == "automations-extra":
        rows = db.query(
            "SELECT plugin_id FROM plugin_schema WHERE plugin_id IN ('automations', 'automations-extra')"
        )
        assert [row["plugin_id"] for row in rows] == ([] if state == "present" else [plugin_id])
        if state != "present":
            assert db.query("SELECT * FROM p_automations_extra_notes") == []


@pytest.mark.parametrize("left", ["present", "removed, row kept"])
@pytest.mark.parametrize(("plugin_id", "built_in"), NEIGHBOURS)
def test_a_built_in_that_gets_its_first_migration_is_refused_before_any_table(
    tmp_path: Path, program: Path, db: Database, plugin_id: str, built_in: str, left: str
) -> None:
    if left == "present":
        add(program, plugin_id, tables=True)
    else:
        keep(db, plugin_id)
    add_migration(program / built_in, built_in)
    approve(program, built_in)
    assert refused(tmp_path, program, db) == "prefix_overlap"


@pytest.mark.parametrize(("plugin_id", "built_in"), [NEIGHBOURS[0], NEIGHBOURS[2]])
def test_tables_that_already_carry_the_built_ins_prefix_stay_the_other_plugins(
    tmp_path: Path,
    program: Path,
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    plugin_id: str,
    built_in: str,
) -> None:
    """`release` may have named a table `p_release_report_notes` long before the built-in came."""
    table = table_of(built_in)
    add(program, plugin_id, tables=False)
    (program / plugin_id / "migrations").mkdir()
    (program / plugin_id / "migrations" / "001_init.sql").write_text(
        f"CREATE TABLE {table} (id TEXT); INSERT INTO {table} VALUES ('theirs');"
    )
    writers: list[str] = []
    real = context.OwnTables.__init__

    def noted(self: context.OwnTables, tx: Tx, owner: str, database: Database) -> None:
        writers.append(owner)
        real(self, tx, owner, database)

    monkeypatch.setattr(context.OwnTables, "__init__", noted)
    for _ in range(2):  # the first start makes the table, the next one finds it there
        registry = load(tmp_path, program, db)
        assert set(registry.installed) == {*BUILT_INS, plugin_id}
        assert [r[0] for r in db.query(f"SELECT id FROM {table}")] == ["theirs"]
    assert writers == []  # nobody opened a plugin write while the plugins loaded
    theirs = registry.installed[plugin_id].context
    assert theirs is not None
    with theirs.write() as own:
        own.execute(f"INSERT INTO {table} VALUES ('later')")
    assert writers == [plugin_id]
    assert [r[0] for r in db.query(f"SELECT id FROM {table}")] == ["theirs", "later"]


@pytest.mark.parametrize("built_in", BUILT_INS)
def test_a_spared_built_in_uses_nothing_of_its_context_but_the_hooks(built_in: str) -> None:
    """Its prefix would let it write a neighbour's `p_<built-in>_...` table. It has no way to: its context is only ever
    read for `hooks`, never handed on, so it opens no write."""
    uses: list[str] = []
    for path in (SHIPPED / built_in).rglob("*.py"):
        tree = ast.parse(path.read_text())
        named = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "ctx"]
        read = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name)
            and n.value.id == "ctx"
        ]
        assert len(named) == len(read)
        uses += [n.attr for n in read]
    assert uses and set(uses) == {"hooks"}


@pytest.mark.parametrize("neighbour", ["none", "present", "removed, row kept"])
@pytest.mark.parametrize(("plugin_id", "built_in"), [NEIGHBOURS[0], NEIGHBOURS[-1]])
def test_a_built_in_starts_beside_what_a_removed_plugin_of_its_own_name_left(
    tmp_path: Path, program: Path, db: Database, plugin_id: str, built_in: str, neighbour: str
) -> None:
    keep(db, built_in)
    with db.write() as w:
        w.execute(f"INSERT INTO {table_of(built_in)} VALUES ('theirs')")
    if neighbour == "present":
        add(program, plugin_id, tables=True)
    elif neighbour == "removed, row kept":
        keep(db, plugin_id)
    rows = [tuple(r) for r in db.query("SELECT * FROM plugin_schema ORDER BY plugin_id")]
    registry = load(tmp_path, program, db)
    assert set(registry.installed) == set(BUILT_INS)
    # a plugin of somebody else that overlaps the kept tables is still left out
    assert [p.id for p in registry.left_out] == ([plugin_id] if neighbour == "present" else [])
    assert [r[0] for r in db.query(f"SELECT id FROM {table_of(built_in)}")] == ["theirs"]
    assert [tuple(r) for r in db.query("SELECT * FROM plugin_schema ORDER BY plugin_id")] == rows


@pytest.mark.parametrize("fault", ["a copied id", "a hash that does not match"])
@pytest.mark.parametrize(("plugin_id", "built_in"), NEIGHBOURS)
def test_a_built_in_that_is_not_genuine_is_never_spared(
    tmp_path: Path, program: Path, db: Database, plugin_id: str, built_in: str, fault: str
) -> None:
    directory = program
    if fault == "a copied id":  # the same bytes, in a folder that is not the program's
        directory = tmp_path / "elsewhere"
        shutil.copytree(program, directory)
    else:
        with (program / built_in / "plugin.py").open("a") as code:
            code.write("# changed\n")
    add(directory, plugin_id, tables=False)
    assert refused(tmp_path, directory, db) == "prefix_overlap"


@pytest.mark.parametrize("state", ["present", "present with tables", "removed, row kept"])
@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("git", "git-x"),
        ("bitbucket", "bitbucket-x"),
        ("demo", "demo-other"),
        ("release", "release-report-x"),  # the spared `release-report` is read between these two
    ],
)
def test_every_other_overlap_is_refused_as_before(
    tmp_path: Path, program: Path, db: Database, first: str, second: str, state: str
) -> None:
    if first in ("demo", "release"):  # made here; the other two are shipped, with their tables
        add(program, first, tables=True)
    else:
        shutil.copytree(
            SHIPPED / first, program / first, ignore=shutil.ignore_patterns("__pycache__")
        )
    if state == "removed, row kept":
        keep(db, second)
    else:
        add(program, second, tables=state == "present with tables")
    if state == "removed, row kept" and first in ("demo", "release"):  # not ours: left out (CL-915)
        registry = load(tmp_path, program, db)
        assert [(p.id, p.reason) for p in registry.left_out] == [(first, "prefix_overlap")]
        assert first not in registry.installed
    else:
        assert refused(tmp_path, program, db) == "prefix_overlap"


def test_migrations_that_cannot_be_read_count_as_migrations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not loader._brings_migrations(tmp_path)
    (tmp_path / "migrations").mkdir()
    assert not loader._brings_migrations(tmp_path)

    def denied(path: Path) -> None:
        raise PermissionError(path)

    with monkeypatch.context() as patch:
        patch.setattr(loader.os, "scandir", denied)
        assert loader._brings_migrations(tmp_path)
    (tmp_path / "migrations" / "badly named").write_text("")
    assert loader._brings_migrations(tmp_path)
    shutil.rmtree(tmp_path / "migrations")
    (tmp_path / "migrations").write_text("a file")
    assert loader._brings_migrations(tmp_path)


def test_the_built_ins_that_are_spared_have_no_migrations() -> None:
    """A built-in that gets tables stops the start of every installation with an overlapping plugin, or its kept
    tables. If this fails, that is a choice to make on purpose, never a side effect."""
    found = loader.discover_plugins(SHIPPED)
    assert found.genuine == bundled.BUNDLED_BUILT_INS == set(BUILT_INS)
    assert found.without_migrations == found.genuine
