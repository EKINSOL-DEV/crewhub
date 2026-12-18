"""CL-846: a read-only catalogue over the four switch systems. Every value comes from the source's
own reader (`features`, `plugins`, `automations.settings`, `scheduled_tasks.settings`); this module
holds no SQL and writes nothing.

CL-848: one adapter per source. Each adapter reads its source and returns `CatalogueEntryOut` rows
(the contract's one entry type; its validator holds the shape); a source's mapping, default and
write route sit next to the reader it wraps. The two public functions only concatenate the
adapters of a scope.

An entry is identified by its feature `id` (the target ID of the CL-844 plan; `system` and `key`
say where the value is read from). Its `kind` is:
- `switch`: a project's on/off choice for a feature (the built-in features of
  `domain/feature_inventory.py` and the plugins), with a default and a revision of its own, and
  the feature's `meta`;
- `setting`: a number or an option, and every installation control, kept in its own store; no
  `meta`;
- `fact`: read, not switched (an installed plugin, the effective scheduled-tasks brake): no default
  and no revision, both null."""

from collections.abc import Callable, Mapping
from typing import Any

from crewhub_loops.contracts.feature_catalogue import (
    CatalogueEntryOut,
    CatalogueKind,
    CatalogueScope,
    CatalogueSystem,
)
from crewhub_loops.domain import automations, features, scheduled_tasks
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_inventory import (
    AUTOMATIONS_ID,
    BRAKE_ID,
    SCHEDULED_TASKS_ID,
    available_versions,
    built_in_meta,
    feature_id,
)
from crewhub_loops.plugins import sdk1_adapter
from crewhub_loops.plugins.loader import PluginRegistry
from crewhub_loops.semver import normalise

# the templates as the routers mount them (information for the settings table of a later step)
_PROJECT_FEATURE_ROUTE = "PUT /api/projects/{slug}/features"
_GLOBAL_FEATURE_ROUTE = "PUT /api/features/global/{key}"
_PLUGIN_ROUTE = "PUT /api/projects/{slug}/plugins/{plugin_id}"
_AUTOMATIONS_ROUTE = "PUT /api/projects/{slug}/automations/settings"
_SCHEDULED_ROUTE = "PUT /api/projects/{slug}/scheduled-tasks-settings"

# one entry type: the contract's. Its validator holds the shape, so an adapter that builds a wrong
# entry fails here, not at the router.
CatalogueEntry = CatalogueEntryOut


def _available(registry: PluginRegistry) -> Mapping[str, str]:
    return available_versions(
        {i.manifest.id: normalise(i.manifest.version) for i in registry.list()}
    )


def _feature_entry(
    state: features.FeatureState, scope: CatalogueScope, route: str, available: Mapping[str, str]
) -> CatalogueEntry:
    """A project on/off feature is a switch of a built-in feature; every other entry of the
    features system (a number or an option, and every installation control) is a setting."""
    is_switch = scope == "project" and state.feature.type == "bool"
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
        meta=built_in_meta(entry_id, available) if is_switch else None,
        write_route=route,
    )


# ---- the adapters of the project scope --------------------------------------------------------


def _project_features(
    reader: Reader, registry: PluginRegistry, project_id: str
) -> list[CatalogueEntry]:
    available = _available(registry)
    return [
        _feature_entry(state, "project", _PROJECT_FEATURE_ROUTE, available)
        for state in features.list_features(reader, project_id)
    ]


def _project_plugins(
    reader: Reader, registry: PluginRegistry, project_id: str
) -> list[CatalogueEntry]:
    out = []
    available = _available(registry)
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
    available: Mapping[str, str],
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
        meta=built_in_meta(entry_id, available),
        write_route=route,
    )


def _project_automations(
    reader: Reader, registry: PluginRegistry, project_id: str
) -> list[CatalogueEntry]:
    row = automations.settings(reader, project_id)
    return [
        _settings_entry(
            AUTOMATIONS_ID,
            "automations",
            "Automations",
            row,
            _AUTOMATIONS_ROUTE,
            _available(registry),
        )
    ]


def _project_scheduled_tasks(
    reader: Reader, registry: PluginRegistry, project_id: str
) -> list[CatalogueEntry]:
    row = scheduled_tasks.settings(reader, project_id)
    return [
        _settings_entry(
            SCHEDULED_TASKS_ID,
            "scheduledTasks",
            "Scheduled tasks",
            row,
            _SCHEDULED_ROUTE,
            _available(registry),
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
    out = [_feature_entry(s, "installation", _GLOBAL_FEATURE_ROUTE, {}) for s in states.values()]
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
    available = _available(registry)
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
    rows = [e for adapter in _PROJECT_ADAPTERS for e in adapter(reader, registry, project_id)]
    return _with_reasons(rows)


def _with_reasons(rows: list[CatalogueEntry]) -> list[CatalogueEntry]:
    """An ON switch whose dependency is a switch of this project that is OFF reports
    `dependency_off` (analysis 2.5). The decision stays stored; only the reason is added."""
    on = {e.id: e.value is True for e in rows if e.kind == "switch"}
    out = []
    for e in rows:
        blocked = (
            e.kind == "switch"
            and e.value is True
            and e.meta is not None
            and any(on.get(d.id) is False for d in e.meta.dependencies)
        )
        out.append(e.model_copy(update={"reason": "dependency_off"}) if blocked else e)
    return out
