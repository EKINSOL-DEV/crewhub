"""CL-846: each value of the read-only feature catalogue equals what its source reader says, for a project with some switches
set and one with none (the defaults at revision 0). In memory."""

from pathlib import Path
from typing import Any

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automations, features, scheduled_tasks
from crewhub_loops.domain import feature_catalogue as catalogue
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from crewhub_loops.timeutil import now_iso


def _registry() -> PluginRegistry:
    manifest = PluginManifest(id="hello", version="0.1.0", title="Hello", sdk=1)
    return PluginRegistry(installed={"hello": Installed(manifest, Path("."))})


def _by_key(rows: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(r["system"], r["key"]): r for r in rows}


def test_the_catalogue_values_equal_their_sources(project_db: Database) -> None:
    features.set_feature(project_db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    plugin_service.set_enabled(project_db, None, "alpha", "hello", True, revision=0, actor_id="ada")
    with project_db.write() as conn:
        for table in ("automation_settings", "scheduled_tasks_settings"):
            conn.execute(
                f"INSERT INTO {table} (project_id, enabled, version, updated_by, updated_at)"
                " VALUES ('pr_1', 1, 3, 'ada', ?)",
                (now_iso(),),
            )
    registry = _registry()
    got = _by_key(catalogue.project_catalogue(project_db, registry, "pr_1"))

    for state in features.list_features(project_db, "pr_1"):
        row = got[("features", state.feature.key)]
        assert (row["value"], row["revision"], row["updated_by"]) == (
            state.value,
            state.revision,
            state.updated_by,
        )
    assert got[("features", "releases")]["value"] is True
    assert got[("features", "milestones")]["revision"] == 0  # never set: the default
    assert (got[("plugins", "hello")]["value"], got[("plugins", "hello")]["revision"]) == (
        True,
        plugin_service.state_of(project_db, "pr_1", "hello")[1],
    )
    for system, read in (
        ("automations", automations.settings),
        ("scheduledTasks", scheduled_tasks.settings),
    ):
        source = read(project_db, "pr_1")
        row = got[(system, "enabled")]
        assert (row["value"], row["revision"], row["updated_by"]) == (
            source["enabled"],
            source["version"],
            source["updatedBy"],
        )

    unset = _by_key(catalogue.project_catalogue(project_db, registry, "no_such_project"))
    assert unset[("plugins", "hello")]["value"] is False
    assert (
        unset[("automations", "enabled")]["value"],
        unset[("automations", "enabled")]["revision"],
    ) == (False, 0)
    assert unset[("scheduledTasks", "enabled")]["value"] is False

    installation = _by_key(catalogue.installation_catalogue(project_db, registry))
    for key in features.GLOBAL_REGISTRY:
        assert (
            installation[("features", key)]["value"]
            == features.get_global_feature(project_db, key).value
        )
    assert installation[("plugins", "hello")]["version"] == "0.1.0"
    assert installation[("scheduledTasks", "brake")]["value"] == features.scheduled_tasks_paused(
        project_db
    )
