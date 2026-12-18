"""CL-846: a read-only catalogue over the four switch systems. Every value comes from the source's
own reader (`features`, `plugins`, `automations.settings`, `scheduled_tasks.settings`); this module
holds no SQL and writes nothing."""

from typing import Any

from crewhub_loops.domain import automations, features, scheduled_tasks
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.domain.common import Reader
from crewhub_loops.plugins.loader import PluginRegistry

_PROJECT_FEATURE_ROUTE = "PUT /api/projects/{slug}/features"
_PLUGIN_ROUTE = "PUT /api/projects/{slug}/plugins/{id}"
_AUTOMATIONS_ROUTE = "PUT /api/projects/{slug}/automations/settings"
_SCHEDULED_ROUTE = "PUT /api/projects/{slug}/scheduled-tasks-settings"


def _feature_entry(state: features.FeatureState, scope: str, route: str | None) -> dict[str, Any]:
    return {
        "system": "features",
        "key": state.feature.key,
        "label": state.feature.label,
        "scope": scope,
        "value": state.value,
        "default": state.feature.default,
        "revision": state.revision,
        "updated_at": state.updated_at,
        "updated_by": state.updated_by,
        "write_route": route,
    }


def installation_catalogue(reader: Reader, registry: PluginRegistry) -> list[dict[str, Any]]:
    """The installation's flags, the installed plugins and the scheduled-tasks brake."""
    out = [
        _feature_entry(features.get_global_feature(reader, key), "installation", None)
        for key in features.GLOBAL_REGISTRY
    ]
    out.extend(
        {
            "system": "plugins",
            "key": item.manifest.id,
            "label": item.manifest.title,
            "scope": "installation",
            "value": True,  # installed: the folder is in the release
            "default": True,
            "revision": 0,
            "version": item.manifest.version,
        }
        for item in registry.list()
    )
    out.append(
        {
            "system": "scheduledTasks",
            "key": "brake",
            "label": "Scheduled tasks paused (switch or operator brake)",
            "scope": "installation",
            "value": features.scheduled_tasks_paused(reader),
            "default": False,
            "revision": 0,
        }
    )
    return out


def project_catalogue(
    reader: Reader, registry: PluginRegistry, project_id: str
) -> list[dict[str, Any]]:
    """One project's features, plugin switches, automations switch and scheduled-tasks switch."""
    out = [
        _feature_entry(state, "project", _PROJECT_FEATURE_ROUTE)
        for state in features.list_features(reader, project_id)
    ]
    for item in registry.list():
        enabled, revision = plugin_service.state_of(reader, project_id, item.manifest.id)
        out.append(
            {
                "system": "plugins",
                "key": item.manifest.id,
                "label": item.manifest.title,
                "scope": "project",
                "value": enabled,
                "default": False,
                "revision": revision,
                "version": item.manifest.version,
                "write_route": _PLUGIN_ROUTE,
            }
        )
    for system, label, read, route in (
        ("automations", "Automations", automations.settings, _AUTOMATIONS_ROUTE),
        ("scheduledTasks", "Scheduled tasks", scheduled_tasks.settings, _SCHEDULED_ROUTE),
    ):
        row = read(reader, project_id)
        out.append(
            {
                "system": system,
                "key": "enabled",
                "label": label,
                "scope": "project",
                "value": row["enabled"],
                "default": False,
                "revision": row["version"],
                "updated_at": row["updatedAt"],
                "updated_by": row["updatedBy"],
                "write_route": route,
            }
        )
    return out
