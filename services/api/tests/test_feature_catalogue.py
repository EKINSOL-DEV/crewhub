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


def _by_key(
    rows: list[catalogue.CatalogueEntry],
) -> dict[tuple[str, str], catalogue.CatalogueEntry]:
    got: dict[tuple[str, str], catalogue.CatalogueEntry] = {(r.system, r.key): r for r in rows}
    assert len(got) == len(rows)
    assert len({r.id for r in rows}) == len(rows)  # an ID is unique within a scope
    return got


def _same(
    row: catalogue.CatalogueEntry,
    value: Any,
    default: Any,
    revision: Any,
    updated_at: Any,
    updated_by: Any,
) -> None:
    assert (row.value, row.default, row.revision, row.updated_at, row.updated_by) == (
        value,
        default,
        revision,
        updated_at,
        updated_by,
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
        entry = got[("features", state.feature.key)]
        _same(
            entry,
            state.value,
            state.feature.default,
            state.revision,
            state.updated_at,
            state.updated_by,
        )
        assert entry.kind == ("switch" if state.feature.type == "bool" else "setting")
    assert got[("features", "releases")].value is True
    assert got[("features", "milestones")].revision == 0  # never set: the default
    assert got[("features", "release_report")].id == "release-report"
    assert got[("features", "agent_limit")].kind == "setting"
    for project in ("pr_1", "no_such_project"):
        enabled, revision = plugin_service.state_of(project_db, project, "hello")
        hello = _by_key(catalogue.project_catalogue(project_db, registry, project))[
            ("plugins", "hello")
        ]
        assert (hello.id, hello.kind, hello.default) == ("hello", "switch", False)
        assert (hello.value, hello.revision) == (enabled, revision)
    assert got[("plugins", "hello")].value is True
    for system, entry_id, read, enabled, version in (
        ("automations", "automations", automations.settings, False, 2),
        ("scheduledTasks", "scheduled-tasks", scheduled_tasks.settings, True, 1),
    ):
        source = read(project_db, "pr_1")
        assert (source["enabled"], source["version"]) == (enabled, version)
        entry = got[(system, "enabled")]
        assert entry.id == entry_id
        _same(entry, enabled, False, version, source["updatedAt"], source["updatedBy"])

    # a project that was never switched: the defaults at revision 0
    unset = _by_key(catalogue.project_catalogue(project_db, registry, "no_such_project"))
    for system in ("automations", "scheduledTasks"):
        _same(unset[(system, "enabled")], False, False, 0, None, None)

    # the installation: the stored pause is a switch with its own revision, the brake a fact
    calm = _by_key(catalogue.installation_catalogue(project_db, registry))
    assert calm[("scheduledTasks", "brake")].value is False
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
            state.updated_by,
        )
    assert paused[("features", features.GATE_SLOTS)].kind == "setting"
    flag = paused[("features", features.SCHEDULED_TASKS_PAUSED)]
    assert flag.revision is not None
    assert (flag.value, flag.kind, flag.revision > 0) == (True, "switch", True)
    brake = paused[("scheduledTasks", "brake")]
    assert (brake.value, brake.kind, brake.default, brake.revision) == (True, "fact", None, None)
    plugin = paused[("plugins", "hello")]
    assert (plugin.kind, plugin.default, plugin.revision) == ("fact", None, None)
    # an SDK 1 plugin that names no channel: stable, compatible, needs nothing (CL-848)
    assert plugin.meta is not None
    assert (plugin.meta.version, plugin.meta.channel) == ("0.1.0", "stable")
    assert plugin.meta.compatibility.model_dump() == {"sdk": 1, "hooks": None, "compatible": True}
    assert plugin.meta.dependencies == []
    # metadata is on every switch and no setting or brake has it
    for entry in [*paused.values(), *got.values()]:
        assert (entry.meta is not None) == (entry.kind == "switch" or entry.system == "plugins")
    assert got[("features", "releases")].meta is not None
    assert got[("features", "releases")].meta.version == "1.0.0"
    # the operator's brake alone stops it too
    features.set_global_feature(
        project_db,
        None,
        features.SCHEDULED_TASKS_PAUSED,
        False,
        revision=flag.revision,
        actor_id="ada",
        owner_user_id="ada",
    )
    monkeypatch.setenv("CHL_SCHEDULED_TASKS_FORCE_OFF", "1")
    forced = _by_key(catalogue.installation_catalogue(project_db, registry))
    assert forced[("features", features.SCHEDULED_TASKS_PAUSED)].value is False
    assert forced[("scheduledTasks", "brake")].value is True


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
