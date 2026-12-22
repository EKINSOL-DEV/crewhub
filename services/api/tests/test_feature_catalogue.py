"""CL-846: each value of the read-only feature catalogue equals what its source reader says, for a project with every switch set
through its own writer and for one with none, and with the scheduled-tasks brake active. The two routes refuse every key. In memory."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops import semver
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automations, feature_inventory, features, scheduled_tasks
from crewhub_loops.domain import feature_catalogue as catalogue
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.loader import Installed, PluginRegistry, discover_plugins
from crewhub_loops.settings import Settings

ADA = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")


def _registry() -> PluginRegistry:
    manifest = PluginManifest.model_validate(
        {
            "id": "hello",
            "version": "0.1.0",
            "title": "Hello",
            "sdk": 2,
            "requires": {"hooks": ">=2.0.0"},
        }
    )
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
    assert (flag.value, flag.kind, flag.revision > 0) == (True, "setting", True)  # a control
    brake = paused[("scheduledTasks", "brake")]
    assert (brake.value, brake.kind, brake.default, brake.revision) == (True, "fact", None, None)
    plugin = paused[("plugins", "hello")]
    assert (plugin.kind, plugin.default, plugin.revision) == ("fact", None, None)
    # An SDK 2 plugin that names no channel defaults to stable.
    assert plugin.meta is not None
    assert (plugin.meta.version, plugin.meta.channel) == ("0.1.0", "stable")
    assert plugin.meta.compatibility.model_dump() == {
        "sdk": 2,
        "hooks": ">=2.0.0",
        "compatible": True,
    }
    assert plugin.meta.dependencies == []
    # metadata is on every switch and no setting or brake has it
    for entry in [*paused.values(), *got.values()]:
        assert (entry.meta is not None) == (entry.kind == "switch" or entry.system == "plugins")
    releases = got[("features", "releases")].meta
    assert releases is not None
    assert (releases.version, releases.channel, releases.dependencies) == ("1.0.0", "stable", [])
    # Release Report needs Releases (`domain/reports.py`), met by the real built-in version
    report = got[("features", "release_report")].meta
    assert report is not None
    assert [(d.id, d.range, d.satisfied) for d in report.dependencies] == [
        ("releases", ">=1.0.0 <2.0.0", True)
    ]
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


def test_versions_and_ranges() -> None:
    assert semver.compare("1.0.0-alpha", "1.0.0-alpha.1") < 0  # a shorter list is lower
    assert semver.compare("1.0.0-alpha.9", "1.0.0-alpha.10") < 0  # numbers compare as numbers
    assert semver.compare("1.0.0-9", "1.0.0-alpha") < 0  # numeric below text
    assert semver.compare("1.0.0-rc.1", "1.0.0") < 0  # a prerelease is below its release
    assert semver.compare("1.0.0+a", "1.0.0+b") == 0  # build metadata is ignored
    assert semver.compare("9" * 5000 + ".0.0", "1.0.0") > 0  # no number is converted
    assert semver.normalise("01.2.3") == "1.2.3"  # a legacy manifest version
    assert semver.normalise("1.2.3+b.7") == "1.2.3+b.7"
    for bad in ("1.0", "01.0.0", "1.0.0-01", "1.0.0-", "1.2.3-1\u0662", "v1.0.0"):
        with pytest.raises(ValueError):
            semver.parse(bad)
    one = ">=1.0.0 <2.0.0"
    assert semver.satisfies("1.4.2", one) and not semver.satisfies("2.0.0", one)
    assert not semver.satisfies("2.0.0-beta.1", one)  # the upper bound excludes its prerelease
    assert not semver.satisfies("1.5.0-beta.1", one)  # a prerelease only where the range names it
    assert semver.satisfies("1.3.0-beta.2", ">=1.3.0-beta.1 <2.0.0")
    with pytest.raises(ValueError):
        PluginManifest(id="abc", version="1.0.0", title="x", sdk=2, requires={"hooks": "nope"})  # type: ignore[arg-type]


def test_dependencies_meet_the_real_versions(project_db: Database) -> None:
    legacy = PluginManifest(
        id="needy",
        version="01.2.3",
        title="Needy",
        sdk=2,
        channel="beta",
        requires={  # type: ignore[arg-type]
            "features": {"releases": ">=1.0.0 <2.0.0", "gone": ">=1.0.0", "hello": ">=2.0.0"},
            "hooks": ">=3.0.0",
        },
    )
    hello = PluginManifest.model_validate(
        {
            "id": "hello",
            "version": "0.1.0",
            "title": "Hello",
            "sdk": 2,
            "requires": {"hooks": ">=2.0.0"},
        }
    )
    registry = PluginRegistry(
        installed={"needy": Installed(legacy, Path(".")), "hello": Installed(hello, Path("."))}
    )
    for rows in (
        catalogue.project_catalogue(project_db, registry, "pr_1"),
        catalogue.installation_catalogue(project_db, registry),
    ):
        needy = _by_key(rows)[("plugins", "needy")].meta
        assert needy is not None
        assert (needy.version, needy.channel) == ("1.2.3", "beta")  # normalised for comparison
        assert needy.compatibility.model_dump() == {
            "sdk": 2,
            "hooks": ">=3.0.0",
            "compatible": False,
        }
        # matching, missing and out of range, in ID order
        assert [(d.id, d.satisfied) for d in needy.dependencies] == [
            ("gone", False),
            ("hello", False),
            ("releases", True),
        ]
    assert legacy.version == "01.2.3"  # the plugin list keeps the string as written


def test_a_taken_id_stops_the_start(tmp_path: Path) -> None:
    for plugin_id in ("releases", "agent-limit", "scheduled-tasks-brake"):
        folder = tmp_path / plugin_id
        folder.mkdir()
        (folder / "plugin.json").write_text(
            f'{{"id": "{plugin_id}", "version": "0.1.0", "title": "X", "sdk": 2, "requires": {{"hooks": ">=2.0.0"}}}}'
        )
        (folder / "plugin.py").write_text("")
        with pytest.raises(PluginError) as caught:
            discover_plugins(tmp_path)
        assert caught.value.reason == "reserved_id"
        assert plugin_id in str(caught.value)
        (folder / "plugin.json").unlink()
        (folder / "plugin.py").unlink()
        folder.rmdir()
    # a feature without an inventory row, and a row without a feature, are refused too
    rows = dict(feature_inventory.BUILT_IN)
    del rows["deploy"]
    with pytest.raises(RuntimeError, match="deploy"):
        feature_inventory.check_inventory(rows)
    rows = {**feature_inventory.BUILT_IN, "ghost": feature_inventory.BuiltIn("1.0.0", "stable")}
    with pytest.raises(RuntimeError, match="ghost"):
        feature_inventory.check_inventory(rows)
