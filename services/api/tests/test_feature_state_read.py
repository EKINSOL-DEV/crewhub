"""CL-851 (6c): the catalogue reads the feature state store, and a project whose table has drifted
from the old tables still shows what the old tables say. In memory."""

import logging
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.domain import automations, feature_states, features
from crewhub_loops.domain import feature_catalogue as catalogue
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from plugin_switch_world import switch_app

ADA = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")


def _world(db: Any) -> PluginRegistry:
    features.set_feature(db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    plugin_service.set_enabled(switch_app(db), "alpha", "hello", True, revision=0, principal=ADA)
    automations.put_settings(db, None, principal=ADA, slug="alpha", enabled=True, version=0)
    manifest = PluginManifest(id="hello", version="0.1.0", title="Hello", sdk=1)
    return PluginRegistry(installed={"hello": Installed(manifest, Path("."))})


def _shown(rows: list[catalogue.CatalogueEntry]) -> list[dict[str, Any]]:
    return [r.model_dump() for r in rows]


def test_a_drifted_table_never_reaches_the_screen(
    project_db: Any, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _world(project_db)
    store = FeatureStateStore()
    clean = _shown(catalogue.project_catalogue(project_db, registry, "pr_1", None, store))
    assert store.unclean() == []
    # the table says something else than the old tables (a writer the triggers missed)
    with project_db.write() as w:
        w.execute("UPDATE project_feature_state SET enabled = 0 WHERE feature_id = 'releases'")
    caplog.set_level(logging.ERROR)
    store = FeatureStateStore()
    drifted = _shown(catalogue.project_catalogue(project_db, registry, "pr_1", None, store))
    assert drifted == clean  # the screen shows the old tables
    assert store.unclean() == ["pr_1"]
    assert "releases:enabled" in caplog.text  # the loud line names the feature and the field
    # the lazy first read of a project checks the triggers too: one missing, the project is not clean
    with project_db.write() as w:
        w.execute("UPDATE project_feature_state SET enabled = 1 WHERE feature_id = 'releases'")
    with project_db.write() as w:
        w.execute("DROP TRIGGER project_feature_state_scheduled_move")
    lazy = FeatureStateStore()
    assert _shown(catalogue.project_catalogue(project_db, registry, "pr_1", None, lazy)) == clean
    assert lazy.unclean() == ["pr_1"]
    # an older trigger check that read "all there" before a newer one found one missing is dropped
    stale = FeatureStateStore()
    real = feature_states.missing_triggers
    calls: list[int] = []

    def fake(reader: Any) -> list[str]:
        calls.append(1)
        if len(calls) == 1:  # the older check is reading: a newer one runs and finds it missing
            stale._check_triggers(reader)
            return []
        return real(reader)

    monkeypatch.setattr(feature_states, "missing_triggers", fake)
    stale._check_triggers(project_db)
    assert stale._missing == ["project_feature_state_scheduled_move"]


def test_a_reserved_plugin_row_does_not_hide_a_stale_built_in_row(project_db: Any) -> None:
    """A legacy plugin row named `releases`, no built-in `releases` row, and a stale enabled
    `releases` row in the table: the screen shows the old tables (off), the project is not clean."""
    registry = _world(project_db)
    with project_db.write() as w:
        w.execute(
            "INSERT INTO project_plugins (project_id, plugin_id, enabled, revision, updated_at,"
            " updated_by) VALUES ('pr_1', 'releases', 1, 1, 't', 'ada')"
        )
    with project_db.write() as w:
        w.execute("DELETE FROM project_feature_state WHERE feature_id = 'releases'")
    with project_db.write() as w:
        w.execute("DELETE FROM project_features WHERE key = 'releases' AND project_id = 'pr_1'")
    with project_db.write() as w:
        w.execute(
            "INSERT INTO project_feature_state (project_id, feature_id, enabled, revision, updated_at,"
            " updated_by) VALUES ('pr_1', 'releases', 1, 1, 't', 'ada')"
        )
    store = FeatureStateStore()
    rows = {e.id: e for e in catalogue.project_catalogue(project_db, registry, "pr_1", None, store)}
    assert rows["releases"].value is False and rows["releases"].revision == 0
    assert store.unclean() == ["pr_1"]


def test_a_clean_project_reads_the_table_and_never_compares(
    project_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _world(project_db)
    store = FeatureStateStore()
    store.verify_all(project_db)
    assert store.unclean() == []

    def refuse(*_: Any, **__: Any) -> Any:
        raise AssertionError("a clean project's read compared or went to the old tables")

    monkeypatch.setattr(feature_states, "compare", refuse)
    monkeypatch.setattr(feature_states, "read_legacy", refuse)
    for _ in range(3):
        got = {
            e.id: e for e in catalogue.project_catalogue(project_db, registry, "pr_1", None, store)
        }
    assert (got["releases"].value, got["automations"].value, got["hello"].value) == (
        True,
        True,
        True,
    )
