"""CL-846: a read-only catalogue over the four switch systems. Every value comes from the source's
own reader (`features`, `plugins`, `automations.settings`, `scheduled_tasks.settings`); this module
holds no SQL and writes nothing.

CL-848: one adapter per source. Each adapter reads its source and returns typed `CatalogueEntry`
rows; a source's mapping, default and write route sit next to the reader it wraps. The two public
functions only concatenate the adapters of a scope.

An entry is identified by its feature `id` (the target ID of the CL-844 plan; `system` and `key`
say where the value is read from). Its `kind` is:
- `switch`: on or off, with a default and a revision of its own;
- `setting`: a number or an option (a limit, a mode), kept in its own store;
- `fact`: read, not switched (an installed plugin, the effective scheduled-tasks brake): no default
  and no revision, both null."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from crewhub_loops.contracts.feature_catalogue import (
    CatalogueKind,
    CatalogueScope,
    CatalogueSystem,
    FeatureCompatibility,
    FeatureMeta,
)
from crewhub_loops.contracts.plugins import Channel
from crewhub_loops.domain import automations, features, scheduled_tasks
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.domain.common import Reader
from crewhub_loops.plugins import sdk1_adapter
from crewhub_loops.plugins.loader import PluginRegistry
from crewhub_loops.semver import normalise

# the templates as the routers mount them (information for the settings table of a later step)
_PROJECT_FEATURE_ROUTE = "PUT /api/projects/{slug}/features"
_GLOBAL_FEATURE_ROUTE = "PUT /api/features/global/{key}"
_PLUGIN_ROUTE = "PUT /api/projects/{slug}/plugins/{plugin_id}"
_AUTOMATIONS_ROUTE = "PUT /api/projects/{slug}/automations/settings"
_SCHEDULED_ROUTE = "PUT /api/projects/{slug}/scheduled-tasks-settings"

# the feature IDs of the plan (CL-844 analysis 4.4), written once here. A project feature that is
# not listed keeps its key, with `_` as `-`.
FEATURE_IDS = {
    features.RELEASE_REPORT: "release-report",
    features.WATCHDOG_NUDGE: "watchdog-nudge",
}
AUTOMATIONS_ID = "automations"
SCHEDULED_TASKS_ID = "scheduled-tasks"
BRAKE_ID = "scheduled-tasks-brake"


def feature_id(key: str) -> str:
    return FEATURE_IDS.get(key, key.replace("_", "-"))


# CL-848: the built-in features are reviewed with the release, so their version and channel are
# declared here, once: all at 1.0.0 and stable (CL-844 decision: they are in the release and in use
# today). A new on/off feature has to be added, or the catalogue refuses to build.
BUILT_IN: dict[str, tuple[str, Channel]] = {
    feature_id(features.RELEASES): ("1.0.0", "stable"),
    feature_id(features.MILESTONES): ("1.0.0", "stable"),
    feature_id(features.RELEASE_REPORT): ("1.0.0", "stable"),
    feature_id(features.WATCHDOG_NUDGE): ("1.0.0", "stable"),
    feature_id(features.DEPLOY): ("1.0.0", "stable"),
    feature_id(features.BUBBLES): ("1.0.0", "stable"),
    feature_id(features.SCHEDULED_TASKS_PAUSED): ("1.0.0", "stable"),
    AUTOMATIONS_ID: ("1.0.0", "stable"),
    SCHEDULED_TASKS_ID: ("1.0.0", "stable"),
}


def _built_in_meta(entry_id: str) -> FeatureMeta:
    version, channel = BUILT_IN[entry_id]
    return FeatureMeta(
        version=version,
        channel=channel,
        compatibility=FeatureCompatibility(sdk=None, hooks=None, compatible=True),
        dependencies=[],
    )


def available_versions(registry: PluginRegistry) -> Mapping[str, str]:
    """Every feature ID this installation has, with its version: the built-ins and the plugins."""
    out = {entry_id: version for entry_id, (version, _) in BUILT_IN.items()}
    out.update({item.manifest.id: normalise(item.manifest.version) for item in registry.list()})
    return out


@dataclass(frozen=True)
class CatalogueEntry:
    id: str
    system: CatalogueSystem
    key: str
    label: str
    scope: CatalogueScope
    kind: CatalogueKind
    value: bool | int | str | None
    default: bool | int | str | None
    revision: int | None
    updated_at: str | None = None
    updated_by: str | None = None
    meta: FeatureMeta | None = None  # a switch or an installed plugin; not a setting or the brake
    write_route: str | None = None


def _feature_entry(
    state: features.FeatureState, scope: CatalogueScope, route: str
) -> CatalogueEntry:
    is_switch = state.feature.type == "bool"
    kind: CatalogueKind = "switch" if is_switch else "setting"
    entry_id = feature_id(state.feature.key)
    return CatalogueEntry(
        id=entry_id,
        system="features",
        key=state.feature.key,
        label=state.feature.label,
        scope=scope,
        kind=kind,
        value=state.value,
        default=state.feature.default,
        revision=state.revision,
        updated_at=state.updated_at,
        updated_by=state.updated_by,
        meta=_built_in_meta(entry_id) if is_switch else None,
        write_route=route,
    )


# ---- the adapters of the project scope --------------------------------------------------------


def _project_features(
    reader: Reader, registry: PluginRegistry, project_id: str
) -> list[CatalogueEntry]:
    return [
        _feature_entry(state, "project", _PROJECT_FEATURE_ROUTE)
        for state in features.list_features(reader, project_id)
    ]


def _project_plugins(
    reader: Reader, registry: PluginRegistry, project_id: str
) -> list[CatalogueEntry]:
    out = []
    available = available_versions(registry)
    for item in registry.list():
        enabled, revision = plugin_service.state_of(reader, project_id, item.manifest.id)
        out.append(
            CatalogueEntry(
                id=item.manifest.id,
                system="plugins",
                key=item.manifest.id,
                label=item.manifest.title,
                scope="project",
                kind="switch",
                value=enabled,
                default=False,
                revision=revision,
                meta=sdk1_adapter.adapt(item.manifest, available),
                write_route=_PLUGIN_ROUTE,
            )
        )
    return out


def _settings_entry(
    entry_id: str,
    system: CatalogueSystem,
    label: str,
    row: dict[str, Any],
    route: str,
) -> CatalogueEntry:
    return CatalogueEntry(
        id=entry_id,
        system=system,
        key="enabled",
        label=label,
        scope="project",
        kind="switch",
        value=bool(row["enabled"]),
        default=False,
        revision=row["version"],
        updated_at=row["updatedAt"],
        updated_by=row["updatedBy"],
        meta=_built_in_meta(entry_id),
        write_route=route,
    )


def _project_automations(
    reader: Reader, registry: PluginRegistry, project_id: str
) -> list[CatalogueEntry]:
    row = automations.settings(reader, project_id)
    return [_settings_entry(AUTOMATIONS_ID, "automations", "Automations", row, _AUTOMATIONS_ROUTE)]


def _project_scheduled_tasks(
    reader: Reader, registry: PluginRegistry, project_id: str
) -> list[CatalogueEntry]:
    row = scheduled_tasks.settings(reader, project_id)
    return [
        _settings_entry(
            SCHEDULED_TASKS_ID, "scheduledTasks", "Scheduled tasks", row, _SCHEDULED_ROUTE
        )
    ]


_PROJECT_ADAPTERS: tuple[Callable[[Reader, PluginRegistry, str], list[CatalogueEntry]], ...] = (
    _project_features,
    _project_plugins,
    _project_automations,
    _project_scheduled_tasks,
)

# ---- the adapters of the installation scope ---------------------------------------------------


def _installation_flags(reader: Reader, registry: PluginRegistry) -> list[CatalogueEntry]:
    """The installation's flags and, from the SAME read of the stored pause, the effective brake
    (the operator's variable OR the stored flag; `features.scheduled_tasks_paused` would read it a
    second time)."""
    states = {key: features.get_global_feature(reader, key) for key in features.GLOBAL_REGISTRY}
    out = [_feature_entry(s, "installation", _GLOBAL_FEATURE_ROUTE) for s in states.values()]
    stored = states[features.SCHEDULED_TASKS_PAUSED].value is True
    out.append(
        CatalogueEntry(
            id=BRAKE_ID,
            system="scheduledTasks",
            key="brake",
            label="Scheduled tasks stopped (operator brake or owner's pause)",
            scope="installation",
            kind="fact",
            value=features.scheduled_tasks_forced_off() or stored,
            default=None,
            revision=None,
        )
    )
    return out


def _installation_plugins(reader: Reader, registry: PluginRegistry) -> list[CatalogueEntry]:
    available = available_versions(registry)
    return [
        CatalogueEntry(
            id=item.manifest.id,
            system="plugins",
            key=item.manifest.id,
            label=item.manifest.title,
            scope="installation",
            kind="fact",
            value=True,  # installed: the folder is in the release
            default=None,
            revision=None,
            meta=sdk1_adapter.adapt(item.manifest, available),
        )
        for item in registry.list()
    ]


_INSTALLATION_ADAPTERS: tuple[Callable[[Reader, PluginRegistry], list[CatalogueEntry]], ...] = (
    _installation_flags,
    _installation_plugins,
)


def installation_catalogue(reader: Reader, registry: PluginRegistry) -> list[CatalogueEntry]:
    """The installation's flags, the effective brake and the installed plugins."""
    return [e for adapter in _INSTALLATION_ADAPTERS for e in adapter(reader, registry)]


def project_catalogue(
    reader: Reader, registry: PluginRegistry, project_id: str
) -> list[CatalogueEntry]:
    """One project's features, plugin switches, automations switch and scheduled-tasks switch."""
    return [e for adapter in _PROJECT_ADAPTERS for e in adapter(reader, registry, project_id)]
