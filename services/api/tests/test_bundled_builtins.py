"""CL-859 R1a: the removal record of a bundled built-in, the one rule for an absent package, and the isolation of a bundled built-in whose own register(ctx) fails. In memory."""

import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.auth.deps import current_principal
from crewhub_loops.plugins import bundled
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.loader import discover_plugins, leave_out
from test_bundled_exemption import inventory, make
from test_hooks_loading import app_for
from test_plugins import ADMIN

MIGRATION = Path(bundled.__file__).parents[1] / "db" / "migrations" / "118_bundled_removals.sql"


class FakeDb:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()


class BrokenDb:
    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[Any]:
        raise sqlite3.OperationalError("no such table: bundled_removals")


def removal(
    conn: sqlite3.Connection, record_id: str, plugin_id: str, revision: int, **more: Any
) -> None:
    row = {
        "id": record_id,
        "plugin_id": plugin_id,
        "removed_by": "u1",
        "removed_at": "t",
        "reason": "why",
        "revision": revision,
        **more,
    }
    conn.execute(
        f"INSERT INTO bundled_removals ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
        tuple(row.values()),
    )


def test_a_removal_is_a_recorded_state_that_cannot_be_replaced_and_absence_is_fatal_without_it():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(MIGRATION.read_text())
    removal(conn, "r1", "release-report", 1)
    assert set(bundled.read_removals(FakeDb(conn)) or ()) == {"release-report"}  # type: ignore[arg-type]
    for (
        sql
    ) in (  # a REPLACE on the id, the revision or the LIVE key would silently restore the built-in
        "INSERT OR REPLACE INTO bundled_removals (id, plugin_id, removed_by, removed_at, reason, revision) VALUES ('r1', 'release-report', 'u2', 't', 'x', 9)",
        "INSERT OR REPLACE INTO bundled_removals (id, plugin_id, removed_by, removed_at, reason, revision) VALUES ('r2', 'release-report', 'u2', 't', 'x', 2)",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
    assert (
        conn.execute("SELECT id, revision, restored_at FROM bundled_removals").fetchall()[0][
            "restored_at"
        ]
        is None
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM bundled_removals")
    conn.execute(
        "UPDATE bundled_removals SET restored_by = 'u3', restored_at = 't2' WHERE id = 'r1'"
    )  # a restore, once
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE bundled_removals SET reason = 'again' WHERE id = 'r1'")
    assert bundled.read_removals(FakeDb(conn)) == {}  # type: ignore[arg-type]
    assert bundled.read_removals(BrokenDb()) is None  # type: ignore[arg-type]  # an unreadable table removes nothing
    with pytest.raises(PluginError) as caught:  # L5: enforced and absent, no record
        bundled.require_present(["hello"], [], {"release-report"})
    assert caught.value.reason == "bundled_missing"
    bundled.require_present(
        ["hello"], ["release-report"], {"release-report"}
    )  # a record: a clean start
    bundled.require_present(["hello"], [], set())  # nothing enforced yet


def test_a_removed_package_is_not_read_and_a_bundled_plugin_failing_in_register_is_unavailable(
    tmp_path, monkeypatch
):
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    broken = program / "release-report"
    broken.mkdir(parents=True)
    (broken / "plugin.json").write_text("{not json")
    assert (
        discover_plugins(program, {"release-report"}) == []
    )  # removed on purpose: its folder is not read
    with pytest.raises(PluginError):
        discover_plugins(program)  # present and broken, no record: stops the start
    shutil.rmtree(broken)
    make(program, "release-report")
    (program / "release-report" / "plugin.py").write_text(
        "def register(ctx):\n    raise ValueError('own failure')\n"
    )
    inventory(program, {"release-report": str(bundled.package_sha256(program / "release-report"))})
    app = app_for(tmp_path, program)
    with TestClient(app):
        registry = app.state.chl.services["plugins"]
        assert [(b.id, b.state, b.reason) for b in registry.builtins] == [
            ("release-report", "unavailable", "register_failed")
        ]
        assert (
            registry.get("release-report") is None
        )  # discarded whole: it is not installed, mounted or ranked


def test_a_discarded_bundled_builtin_is_never_silent(tmp_path, monkeypatch, caplog):
    """The log says it (an ERROR line with the id and the loader's fixed word, nothing the plugin
    wrote) and GET /api/plugins lists it as unavailable with that word."""
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    make(program, "release-report")
    (program / "release-report" / "plugin.py").write_text(
        "def register(ctx):\n    raise ValueError('SECRET-PLUGIN-TEXT')\n"
    )
    inventory(program, {"release-report": str(bundled.package_sha256(program / "release-report"))})
    app = app_for(tmp_path, program)
    with caplog.at_level("ERROR"), TestClient(app, base_url="http://localhost") as client:
        app.dependency_overrides[current_principal] = lambda: ADMIN
        response = client.get("/api/plugins")
        listed = response.json()
    errors = [
        r.getMessage()
        for r in caplog.records
        if r.levelname == "ERROR" and r.name == "crewhub_loops.plugins.hook_load"
    ]  # (this fake program folder lacks the shipped watchdog-nudge: its own `missing` line is pinned elsewhere)
    assert errors == ["plugins: bundled built-in release-report discarded: register_failed"]
    assert response.status_code == 200, listed
    assert listed["builtins"] == [
        {
            "id": "release-report",
            "state": "unavailable",
            "reason": "register_failed",
            "removedBy": "",
            "removedAt": "",
            "removable": True,
            "revision": 0,
            "pending": None,
            "waits": False,
        }
    ]
    assert "SECRET-PLUGIN-TEXT" not in str(listed)


bundled._allowed_top_level()  # the installed-distribution list is read once, at import


def _forget_package() -> None:
    for name in [n for n in sys.modules if n.startswith("crewhub_builtin_")]:
        sys.modules.pop(name, None)


def _bundled_with_helper(tmp_path, monkeypatch, name: str, top: str, body: str):
    """A genuine bundled package whose plugin.py reaches a sibling `<name>.py` only by a relative
    import (its folder is never on `sys.path`)."""
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    make(program, "release-report")
    folder = program / "release-report"
    (folder / f"{name}.py").write_text("VALUE = 'new'\n")
    (folder / "plugin.py").write_text(f"{top}def register(ctx):\n    {body}\n")
    inventory(program, {"release-report": str(bundled.package_sha256(folder))})
    return app_for(tmp_path, program)


def _start_with(tmp_path, monkeypatch, source: str, id_: str = "release-report"):
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    make(program, id_)
    (program / id_ / "plugin.py").write_text(source)
    inventory(program, {id_: str(bundled.package_sha256(program / id_))})
    return app_for(tmp_path, program)


def test_a_core_refusal_swallowed_by_the_builtins_own_code_still_stops_the_start(
    tmp_path, monkeypatch
):
    """The timer minimum is core's refusal. The plugin catches it and goes on: the start stops
    (the wrapped case is the worker-thread test below: one app start each, to stay fast)."""
    source = (
        "def register(ctx):\n    try:\n        ctx.every(1, lambda: None)\n"
        "    except Exception:\n        pass\n"
    )
    app = _start_with(tmp_path, monkeypatch, source)
    with pytest.raises(PluginError, match="ctx.every"), TestClient(app):
        pass


def test_a_bad_route_is_not_masked_by_the_builtins_own_failure(tmp_path, monkeypatch):
    """A route without a project in its path stops the start, even when the same register(ctx)
    goes on to fail by itself afterwards (the discard checks what it registered first)."""
    source = (
        "def register(ctx):\n    @ctx.router.get('/nothing')\n    def nothing():\n"
        "        return {}\n    raise ValueError('own failure')\n"
    )
    app = _start_with(tmp_path, monkeypatch, source)
    with pytest.raises(PluginError, match="names no project"), TestClient(app):
        pass


def test_a_discarded_builtin_is_released_and_is_not_available_to_the_graph(tmp_path, monkeypatch):
    app = _start_with(
        tmp_path, monkeypatch, "def register(ctx):\n    raise ValueError('own failure')\n"
    )
    with TestClient(app):
        assert "crewhub_plugin_release_report" not in sys.modules
        graph = app.state.chl.services["plugins"]
        assert graph.get("release-report") is None
    from crewhub_loops.domain.feature_inventory import available_versions

    assert "release-report" in available_versions({})
    assert "release-report" not in available_versions({}, {"release-report"})


def test_a_refusal_made_in_a_worker_thread_and_wrapped_still_stops_the_start(tmp_path, monkeypatch):
    """The refusal is noted on the context's own window, not on the registering thread: a worker
    that hits it, wrapped by the plugin in its own error, cannot make it an isolated failure."""
    source = (
        "from concurrent.futures import ThreadPoolExecutor\n"
        "def register(ctx):\n"
        "    with ThreadPoolExecutor(1) as pool:\n"
        "        future = pool.submit(ctx.every, 1, lambda: None)\n"
        "        try:\n            future.result()\n        except Exception:\n"
        "            raise RuntimeError('wrapped')\n"
    )
    app = _start_with(tmp_path, monkeypatch, source)
    with pytest.raises(PluginError, match="ctx.every"), TestClient(app):
        pass


def test_only_a_refusal_core_recorded_is_fatal_a_builtins_own_plugin_error_is_its_own_failure(
    tmp_path, monkeypatch
):
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    make(program, "release-report")
    folder = program / "release-report"
    (folder / "helper.py").write_text(
        "from crewhub_loops.plugins.errors import PluginError\n"
        "def fail():\n    raise PluginError('its own initialisation failed')\n"
    )  # not plugin.py: only that file is scanned, so the test can build the plugin's own error
    (folder / "plugin.py").write_text(
        "from . import helper\ndef register(ctx):\n    helper.fail()\n"
    )
    inventory(program, {"release-report": str(bundled.package_sha256(folder))})
    app = app_for(tmp_path, program)
    with TestClient(app):
        registry = app.state.chl.services["plugins"]
        assert [(b.id, b.state) for b in registry.builtins] == [("release-report", "unavailable")]
    _forget_package()


def test_a_package_holding_a_cache_file_is_not_genuine(tmp_path, monkeypatch):
    """The reviewed hash is made from a clean tree and covers every file, `.pyc` included: a package
    with a cached file in it (which could be stale) gets no exemption, so no stale bytecode can run."""
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    make(program, "release-report")
    folder = program / "release-report"
    inventory(program, {"release-report": str(bundled.package_sha256(folder))})
    assert [m.id for _, m in discover_plugins(program)] == ["release-report"]
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "plugin.cpython-313.pyc").write_bytes(b"stale")
    found = discover_plugins(program)  # not genuine: left out, as any plugin with a reserved id
    assert [(p.id, p.reason) for p in leave_out(found, ())] == [("release-report", "reserved_id")]
    assert not found


def test_a_sibling_module_runs_from_source_and_writes_no_bytecode(tmp_path, monkeypatch):
    app = _bundled_with_helper(tmp_path, monkeypatch, "helper", "from . import helper\n", "pass")
    try:
        with TestClient(app):
            assert sys.modules["crewhub_builtin_release_report.helper"].VALUE == "new"
            assert not (tmp_path / "program" / "release-report" / "__pycache__").exists()
    finally:
        _forget_package()


def test_an_absent_builtin_gives_no_depth_to_what_requires_it():
    from crewhub_loops.contracts.plugins import PluginManifest
    from crewhub_loops.domain.feature_enablement import Graph

    needy = PluginManifest.model_validate(
        {
            "id": "needy",
            "version": "0.1.0",
            "title": "N",
            "sdk": 2,
            "requires": {
                "hooks": ">=2.1.0 <3.0.0",
                "features": {"release-report": ">=0.0.0"},
            },
        }
    )
    assert Graph({"needy": needy}).ranks["needy"] > 0
    gone = Graph({"needy": needy}, absent={"release-report"})
    assert gone.ranks["needy"] == 0
    assert "release-report" not in gone.ranks and "release-report" not in gone.requires


def test_a_module_imported_inside_register_runs_from_source_and_writes_no_bytecode(
    tmp_path, monkeypatch
):
    app = _bundled_with_helper(tmp_path, monkeypatch, "late", "", "from . import late")
    try:
        with TestClient(app):
            assert sys.modules["crewhub_builtin_release_report.late"].VALUE == "new"
            assert not (tmp_path / "program" / "release-report" / "__pycache__").exists()
    finally:
        _forget_package()


def test_the_hook_collectors_refusal_after_close_stops_the_start(tmp_path, monkeypatch):
    source = (
        "def register(ctx):\n    ctx.hooks.close()\n    try:\n"
        "        ctx.hooks.register(lambda: None)\n    except Exception:\n        pass\n"
    )
    app = _start_with(tmp_path, monkeypatch, source)
    with pytest.raises(PluginError, match="hooks are registered inside"), TestClient(app):
        pass


def test_a_window_notes_refusals_only_while_register_runs():
    from crewhub_loops.plugins.window import WindowControl

    control = WindowControl()
    control.record(RuntimeError("before"))
    with control.register():
        control.record(RuntimeError("during"))
    control.record(RuntimeError("after"))  # a runtime refusal (a route, a timer) after the start
    assert [str(r) for r in control.refusals] == ["during"]


def test_the_source_only_finder_sits_between_the_builtin_finders_and_the_path_finder():
    import importlib.machinery

    from crewhub_loops.plugins import loader

    loader._serve_bundled_from_source(loader.Found())
    meta = sys.meta_path
    at = meta.index(loader._FINDER)
    assert meta.index(importlib.machinery.PathFinder) == at + 1  # right before the path finder
    assert at > meta.index(importlib.machinery.BuiltinImporter)  # never shadows a builtin
    assert at > meta.index(importlib.machinery.FrozenImporter)


def test_a_helper_imported_lazily_after_the_start_runs_from_source(tmp_path, monkeypatch):
    app = _bundled_with_helper(tmp_path, monkeypatch, "lazyhelp", "", "pass")
    try:
        with TestClient(app, base_url="http://localhost"):
            assert (
                "crewhub_builtin_release_report.lazyhelp" not in sys.modules
            )  # not imported at the start
            import importlib

            assert importlib.import_module("crewhub_builtin_release_report.lazyhelp").VALUE == "new"
            assert not (tmp_path / "program" / "release-report" / "__pycache__").exists()
    finally:
        _forget_package()


def test_a_discarded_builtin_releases_every_module_of_its_package(tmp_path, monkeypatch):
    from crewhub_loops.plugins.hook_load import release_modules

    one, two = tmp_path / "one", tmp_path / "two"
    for folder in (one, two):
        folder.mkdir()
        (folder / "helper.py").write_text(f"WHO = {folder.name!r}\n")
    monkeypatch.syspath_prepend(str(one))
    import helper

    assert helper.WHO == "one" and "helper" in sys.modules
    release_modules(one)
    assert "helper" not in sys.modules  # the discarded package's helper is gone
    monkeypatch.syspath_prepend(str(two))
    import helper as second

    assert second.WHO == "two"  # the next package gets its own
    release_modules(two)


def test_a_discard_also_drops_the_child_from_a_namespace_parent(tmp_path, monkeypatch):
    """Two packages use `from helpers import report` with no `__init__.py` (a namespace package):
    the first is released, and the second gets its own `report`, not the first's kept attribute."""
    from crewhub_loops.plugins.hook_load import release_modules

    one, two = tmp_path / "one", tmp_path / "two"
    for folder in (one, two):
        (folder / "helpers").mkdir(parents=True)
        (folder / "helpers" / "report.py").write_text(f"WHO = {folder.name!r}\n")
    monkeypatch.syspath_prepend(str(one))
    from helpers import report

    assert report.WHO == "one"
    release_modules(one)
    assert "helpers.report" not in sys.modules
    monkeypatch.syspath_prepend(str(two))
    from helpers import report as second

    assert second.WHO == "two"
    release_modules(two)
    sys.modules.pop("helpers", None)


def test_a_builtin_gets_its_own_helper_not_another_plugins_and_leaves_sys_path_alone(
    tmp_path, monkeypatch
):
    other = tmp_path / "other"
    other.mkdir()
    (other / "helper.py").write_text("VALUE = 'ordinary plugin'\n")
    monkeypatch.syspath_prepend(str(other))
    import helper as ordinary  # an ordinary plugin's top-level helper, imported first

    assert ordinary.VALUE == "ordinary plugin"
    before = list(sys.path)
    app = _bundled_with_helper(tmp_path, monkeypatch, "helper", "from . import helper\n", "pass")
    try:
        with TestClient(app):
            assert sys.modules["crewhub_builtin_release_report.helper"].VALUE == "new"
            assert sys.modules["helper"] is ordinary  # untouched
            assert sys.path == before  # the built-in's folder was never put on sys.path
    finally:
        _forget_package()
        sys.modules.pop("helper", None)


def test_after_a_discard_the_package_prefix_is_gone_and_sys_path_is_unchanged(
    tmp_path, monkeypatch
):
    before = list(sys.path)
    app = _bundled_with_helper(
        tmp_path, monkeypatch, "helper", "from . import helper\n", "raise ValueError('own')"
    )
    with TestClient(app):
        assert not [n for n in sys.modules if n.startswith("crewhub_builtin_release_report")]
        assert sys.path == before
        assert [b.state for b in app.state.chl.services["plugins"].builtins] == ["unavailable"]


def test_an_absolute_import_of_a_sibling_makes_the_package_not_genuine(tmp_path, monkeypatch):
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    make(program, "release-report")
    folder = program / "release-report"
    (folder / "helper.py").write_text("X = 1\n")
    for source, genuine in (
        ("from . import helper\nimport json\nfrom fastapi import Depends\n", True),
        ("import helper\n", False),
        ("from helper import X\n", False),
        ("import json, helper\n", False),
        ("def f(:\n", False),
        ("import importlib\nimportlib.import_module('helper')\n", False),
        ("from importlib import import_module\nimport_module('helper')\n", False),
        ("__import__('helper')\n", False),
        ("import importlib\nimportlib.import_module(name)\n", False),  # not a literal
        ("__import__(name)\n", False),
        ("import importlib\nimportlib.import_module('json')\n", True),
        ("import importlib\nimportlib.import_module('.helper', __package__)\n", True),
        ("import importlib\nimportlib.import_module('.helper')\n", False),  # no package
        ("__import__('helper', globals(), None, (), 1)\n", True),
    ):
        (folder / "plugin.py").write_text(source)
        assert bundled.absolute_imports_known(folder) is genuine, source


def test_a_changed_list_of_allowed_modules_gets_no_answer_kept_from_before(
    tmp_path, monkeypatch
) -> None:
    """conftest.py keeps the answers per content of the package and per list."""
    (tmp_path / "plugin.py").write_text("import json\n")
    assert bundled.absolute_imports_known(tmp_path) is True
    monkeypatch.setattr(bundled, "_allowed_top_level", lambda: frozenset({"os"}))
    assert bundled.absolute_imports_known(tmp_path) is False


@pytest.mark.parametrize("body", ["pass", "raise ValueError('own')"])
def test_a_builtin_that_changes_sys_path_leaves_it_unchanged_after_load_and_after_discard(
    tmp_path, monkeypatch, body
):
    before = list(sys.path)
    source = (
        "import sys\nsys.path.insert(0, '/nowhere-at-all')\n"
        f"def register(ctx):\n    sys.path.insert(0, '/nowhere-either')\n    {body}\n"
    )
    app = _start_with(tmp_path, monkeypatch, source)
    with TestClient(app):
        assert sys.path == before
    _forget_package()


def test_a_builtin_that_replaces_sys_path_by_a_tuple_is_its_own_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))  # whatever happens, the test ends with a list
    before = list(sys.path)
    app = _start_with(
        tmp_path, monkeypatch, "import sys\ndef register(ctx):\n    sys.path = tuple(sys.path)\n"
    )
    with TestClient(app):
        assert isinstance(sys.path, list) and sys.path == before
        assert [b.state for b in app.state.chl.services["plugins"].builtins] == ["unavailable"]
    _forget_package()


def test_an_unreadable_distribution_list_is_a_named_refusal(monkeypatch):
    import importlib.metadata

    bundled._allowed_top_level.cache_clear()
    monkeypatch.setattr(
        importlib.metadata, "packages_distributions", lambda: (_ for _ in ()).throw(OSError("x"))
    )
    try:
        with pytest.raises(PluginError) as caught:
            bundled._allowed_top_level()
        assert caught.value.reason == "bundled_unreadable"
    finally:
        monkeypatch.undo()
        bundled._allowed_top_level.cache_clear()
        bundled._allowed_top_level()


def test_a_builtin_discarded_for_its_sys_path_never_reaches_publication(tmp_path, monkeypatch):
    """The tuple-path failure is raised after register(ctx) returned: what it registered is not
    published, so its `on_unload` does not run at the stop."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    marker = tmp_path / "unloaded"
    source = (
        "import sys\nfrom crewhub_loops.hooks import hookimpl\n"
        "def register(ctx):\n"
        "    @hookimpl('on_unload')\n"
        f"    def stopping():\n        open({str(marker)!r}, 'a').write('x')\n"
        "    ctx.hooks.register(stopping)\n"
        "    sys.path = tuple(sys.path)\n"
    )
    app = _start_with(tmp_path, monkeypatch, source)
    with TestClient(app):
        assert [b.state for b in app.state.chl.services["plugins"].builtins] == ["unavailable"]
    assert not marker.exists()  # the stop ran no unload hook of the discarded built-in
    _forget_package()


_FORMS = {
    "import_failed": ("raise ValueError('import')\n", ""),
    "register_raised": ("", "    raise ValueError('register')\n"),
    "own_plugin_error": ("from . import helper\n", "    helper.fail()\n"),
    "tuple_sys_path": ("import sys\n", "    sys.path = tuple(sys.path)\n"),
    "core_refusal": ("", "    ctx.every(1, lambda: None)\n"),
}


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_every_failure_form_of_a_builtin_rolls_back_everything(tmp_path, monkeypatch, form):
    """Import failed, register raised, its own PluginError, a tuple `sys.path`: the built-in is
    unavailable and NOTHING of it is left: not in the registry, no unload hook, no route, no module
    of its package, `sys.path` as it was. A core refusal stops the start instead."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    before = list(sys.path)
    top, tail = _FORMS[form]
    marker = tmp_path / "unloaded"
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    make(program, "release-report")
    folder = program / "release-report"
    (folder / "helper.py").write_text(
        "from crewhub_loops.plugins.errors import PluginError\n"
        "def fail():\n    raise PluginError('own')\n"
    )
    (folder / "plugin.py").write_text(
        f"from crewhub_loops.hooks import hookimpl\n{top}"
        "def register(ctx):\n"
        "    @ctx.router.get('/projects/{slug}/gone')\n    def gone(slug: str) -> dict:\n"
        "        return {}\n"
        "    @hookimpl('on_unload')\n"
        f"    def stopping():\n        open({str(marker)!r}, 'a').write('x')\n"
        f"    ctx.hooks.register(stopping)\n{tail}"
    )
    inventory(program, {"release-report": str(bundled.package_sha256(folder))})
    app = app_for(tmp_path, program)
    if form == "core_refusal":
        with pytest.raises(PluginError, match="ctx.every"), TestClient(app):
            pass
    else:
        with TestClient(app):
            plugins = app.state.chl.services["plugins"]
            assert [(b.id, b.state) for b in plugins.builtins] == [
                ("release-report", "unavailable")
            ]
            assert plugins.get("release-report") is None
            assert not [r for r in app.routes if "gone" in getattr(r, "path", "")]
        assert not marker.exists()  # no unload hook of it ran at the stop
    if form != "core_refusal":  # a stopped start ends the process: only a discard is rolled back
        assert not [n for n in sys.modules if n.startswith("crewhub_builtin_release_report")]
    _forget_package()
    assert sys.path == before
