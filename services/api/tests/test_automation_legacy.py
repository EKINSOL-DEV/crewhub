"""The comparison package can never inherit a standalone Automations plugin."""

import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.state import AppState
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins import bundled, hook_load, loader
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.secrets import SecretStore
from crewhub_loops.settings import Settings
from test_automation_candidate import stored_event
from test_hook_events import switch_automations

ROOT = bundled.program_plugins_dir()


def start(db, monkeypatch, *, external=False):
    """Reuse the shipped packages. A standalone folder has no readable manifest."""
    directory = ROOT.parent / "offline-plugins" if external else ROOT
    folder = directory / "automations"
    is_dir, iterdir = Path.is_dir, Path.iterdir
    monkeypatch.setattr(Path, "is_dir", lambda p: p in (directory, folder) or is_dir(p))
    monkeypatch.setattr(
        Path, "iterdir", lambda p: iter((folder, ROOT / "hello")) if p == directory else iterdir(p)
    )
    monkeypatch.setattr(SecretStore, "reader_for", lambda *_: lambda _: None)
    if external:
        with pytest.raises(PluginError):
            loader.discover_plugins(directory)  # Only startup may isolate it.
    state = AppState(Settings.model_construct(plugins_dir=directory), db, Bus())
    registry = loader.setup_plugins(FastAPI(docs_url=None, redoc_url=None, openapi_url=None), state)
    assert registry.get("hello") is not None
    return registry, state.services[hook_load.HOOKS_SERVICE_KEY]


@pytest.mark.parametrize("old", ["folder", "record", "mirror", "table", "switch", "enabled"])
def test_conflicting_plugin_is_isolated_before_loading_or_migrating(
    project_db, monkeypatch, caplog, old
):
    db = project_db
    with db.write() as conn:
        if old == "record":
            conn.execute("INSERT INTO plugin_schema VALUES ('automations',1,'previous')")
        if old == "mirror":
            conn.execute(
                "INSERT INTO project_feature_state VALUES ('pr_1','automations',1,7,'t','ada')"
            )
        if old == "table":
            conn.execute("CREATE TABLE P_AUTOMATIONS_NOTES (note TEXT)")
            conn.execute("INSERT INTO P_AUTOMATIONS_NOTES VALUES ('previous')")
        if old in {"switch", "enabled"}:
            conn.execute(
                "INSERT INTO project_plugins VALUES ('pr_1','automations',?,7,'t','ada')",
                (old == "enabled",),
            )

    def snapshot():
        return [
            tuple(row)
            for sql in (
                "SELECT * FROM plugin_schema WHERE plugin_id='automations'",
                "SELECT * FROM project_plugins WHERE plugin_id='automations'",
                "SELECT * FROM project_feature_state WHERE feature_id='automations'",
                "SELECT * FROM automation_settings",
            )
            for row in db.query(sql)
        ]

    before = snapshot()
    registry, dispatcher = start(db, monkeypatch, external=old == "folder")
    assert registry.get("automations") is None
    assert (
        bundled.BuiltinState("automations", "unavailable", "legacy_conflict") in registry.builtins
    )
    assert "Automations" in caplog.text and "back up" in caplog.text.lower()
    assert snapshot() == before
    if old == "table":
        assert [r["note"] for r in db.query("SELECT note FROM P_AUTOMATIONS_NOTES")] == ["previous"]
    if old == "switch":
        event = stored_event(db)
        assert dispatcher.observation.snapshot()["calls"][("on_event", "automations", "pr_1")] >= 1
        with write_tx(db) as tx:
            tx.automation_candidates.append(event)
        assert [r["outcome"] for r in db.query("SELECT outcome FROM automation_runs")] == ["ok"]
        assert [
            tuple(r)
            for r in db.query(
                "SELECT enabled, revision FROM project_plugins WHERE plugin_id='automations'"
            )
        ] == [(0, 7)]


def test_host_mirror_and_recorded_neighbours_tables_remain_compatible(project_db, monkeypatch):
    switch_automations(project_db, True, 0)
    with project_db.write() as conn:
        conn.execute("INSERT INTO plugin_schema VALUES ('automations-extra',1,'previous')")
        conn.execute("CREATE TABLE p_automations_extra_notes (note TEXT)")
    registry, _ = start(project_db, monkeypatch)
    assert registry.get("automations") is not None
    assert bundled.BuiltinState("automations", "ok") in registry.builtins


def test_external_folder_still_conflicts_with_kept_prefix(project_db, monkeypatch):
    with project_db.write() as conn:
        conn.execute("INSERT INTO plugin_schema VALUES ('automations-extra',1,'previous')")
    with pytest.raises(PluginError) as refused:
        start(project_db, monkeypatch, external=True)
    assert refused.value.reason == "prefix_overlap"
    assert not project_db.query("SELECT 1 FROM plugin_schema WHERE plugin_id='hello'")


def test_an_unreadable_ownership_check_does_not_load_the_package(project_db, monkeypatch, caplog):
    read = project_db.query_one

    def unreadable(sql, params=()):
        if "project_plugins" in sql and "automation_settings" in sql:
            raise sqlite3.OperationalError("private diagnostic")
        return read(sql, params)

    monkeypatch.setattr(project_db, "query_one", unreadable)
    registry, _ = start(project_db, monkeypatch)
    assert registry.get("automations") is None
    assert (
        bundled.BuiltinState("automations", "unavailable", "legacy_unreadable") in registry.builtins
    )
    assert "private diagnostic" not in caplog.text
