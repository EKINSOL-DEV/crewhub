"""CL-846: each value of the read-only feature catalogue equals what its source reader says, for a project with every switch set
through its own writer and for one with none, and with the scheduled-tasks brake active. The two routes refuse every key. In memory."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automations, features, scheduled_tasks
from crewhub_loops.domain import feature_catalogue as catalogue
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from crewhub_loops.settings import Settings

ADA = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")


def _registry() -> PluginRegistry:
    manifest = PluginManifest(id="hello", version="0.1.0", title="Hello", sdk=1)
    return PluginRegistry(installed={"hello": Installed(manifest, Path("."))})


def _by_key(rows: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(r["system"], r["key"]): r for r in rows}


def _same(row: dict[str, Any], value: Any, default: Any, revision: Any, updated_at: Any) -> None:
    assert (row["value"], row["default"], row["revision"], row["updated_at"]) == (
        value,
        default,
        revision,
        updated_at,
    )


def test_the_catalogue_values_equal_their_sources(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CHL_SCHEDULED_TASKS_FORCE_OFF", raising=False)
    features.set_feature(project_db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    plugin_service.set_enabled(project_db, None, "alpha", "hello", True, revision=0, actor_id="ada")
    # different values in the two settings: swapped readers would fail
    automations.put_settings(project_db, None, principal=ADA, slug="alpha", enabled=True, version=0)
    automations.put_settings(
        project_db, None, principal=ADA, slug="alpha", enabled=False, version=1
    )
    scheduled_tasks.put_settings(
        project_db, None, principal=ADA, slug="alpha", enabled=True, version=0
    )
    registry = _registry()
    got = _by_key(catalogue.project_catalogue(project_db, registry, "pr_1"))

    for state in features.list_features(project_db, "pr_1"):
        _same(
            got[("features", state.feature.key)],
            state.value,
            state.feature.default,
            state.revision,
            state.updated_at,
        )
    assert got[("features", "releases")]["value"] is True
    assert got[("features", "milestones")]["revision"] == 0  # never set: the default
    hello = got[("plugins", "hello")]
    assert (hello["value"], hello["revision"], hello["kind"]) == (True, 1, "switch")
    for system, read, enabled, version in (
        ("automations", automations.settings, False, 2),
        ("scheduledTasks", scheduled_tasks.settings, True, 1),
    ):
        source = read(project_db, "pr_1")
        assert (source["enabled"], source["version"]) == (enabled, version)
        _same(got[(system, "enabled")], enabled, False, version, source["updatedAt"])

    # a project that was never switched: the defaults at revision 0
    unset = _by_key(catalogue.project_catalogue(project_db, registry, "no_such_project"))
    assert unset[("plugins", "hello")]["value"] is False
    for system in ("automations", "scheduledTasks"):
        _same(unset[(system, "enabled")], False, False, 0, None)

    # the installation: the stored pause is a switch with its own revision, the brake a fact
    calm = _by_key(catalogue.installation_catalogue(project_db, registry))
    assert calm[("scheduledTasks", "brake")]["value"] is False
    features.set_global_feature(
        project_db,
        None,
        features.SCHEDULED_TASKS_PAUSED,
        True,
        revision=features.get_global_feature(project_db, features.SCHEDULED_TASKS_PAUSED).revision,
        actor_id="ada",
        owner_user_id="ada",
    )
    paused = _by_key(catalogue.installation_catalogue(project_db, registry))
    for key, feature in features.GLOBAL_REGISTRY.items():
        state = features.get_global_feature(project_db, key)
        _same(
            paused[("features", key)],
            state.value,
            feature.default,
            state.revision,
            state.updated_at,
        )
    flag = paused[("features", features.SCHEDULED_TASKS_PAUSED)]
    assert (flag["value"], flag["kind"], flag["revision"] > 0) == (True, "switch", True)
    brake = paused[("scheduledTasks", "brake")]
    assert (brake["value"], brake["kind"], brake["default"], brake["revision"]) == (
        True,
        "fact",
        None,
        None,
    )
    plugin = paused[("plugins", "hello")]
    assert (plugin["kind"], plugin["default"], plugin["revision"], plugin["version"]) == (
        "fact",
        None,
        None,
        "0.1.0",
    )
    # the operator's brake alone stops it too
    features.set_global_feature(
        project_db,
        None,
        features.SCHEDULED_TASKS_PAUSED,
        False,
        revision=flag["revision"],
        actor_id="ada",
        owner_user_id="ada",
    )
    monkeypatch.setenv("CHL_SCHEDULED_TASKS_FORCE_OFF", "1")
    forced = _by_key(catalogue.installation_catalogue(project_db, registry))
    assert forced[("features", features.SCHEDULED_TASKS_PAUSED)]["value"] is False
    assert forced[("scheduledTasks", "brake")]["value"] is True


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=Path(__file__).resolve().parents[3] / "config",
        watchdog_mode="off",
    )
    with TestClient(
        create_app(settings), base_url="http://localhost", headers={"origin": settings.public_url}
    ) as c:
        yield c


def test_a_person_reads_the_catalogue_and_no_key_does(client: TestClient) -> None:
    assert isinstance(client.app, FastAPI)
    paths = ("/api/feature-catalogue", "/api/projects/crewhub-loops/feature-states")
    agent = Principal(id="a", kind="agent", display_name="a", via="key", agent_role="lead")
    keys = {
        "agent key": agent,
        "admin-scope key": Principal(
            id="a", kind="agent", display_name="a", via="key", agent_role="lead", key_scope="admin"
        ),
    }
    client.app.dependency_overrides[current_principal] = lambda: ADA
    assert [client.get(p).status_code for p in paths] == [200, 200]
    for who, principal in keys.items():
        client.app.dependency_overrides[current_principal] = lambda p=principal: p
        assert [client.get(p).status_code for p in paths] == [403, 403], who
