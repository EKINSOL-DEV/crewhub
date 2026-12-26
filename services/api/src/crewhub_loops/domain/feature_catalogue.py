"""CL-846: a read-only catalogue over the four switch systems. CL-851 (6c): every project switch's
value, revision, actor and time come from `feature_states.FeatureStateStore` (one read, no caller
learns which side answered); a number or an option (a `setting`) is still read through `features`.
This module holds no SQL and writes nothing.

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
from dataclasses import dataclass

from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.feature_catalogue import (
    CatalogueEntryOut,
    CatalogueKind,
    CatalogueReason,
    CatalogueScope,
    CatalogueSystem,
    FeatureCompatibility,
    FeatureMeta,
    FeatureRemovedOut,
)
from crewhub_loops.contracts.plugins import HOOK_API_VERSION, SUPPORTED_SDKS, PluginManifest
from crewhub_loops.domain import features, lifecycle, plugin_answers
from crewhub_loops.domain.agent_access import is_human_admin
from crewhub_loops.domain.builtin_plugins import builtins
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_inventory import (
    AUTOMATIONS_ID,
    BRAKE_ID,
    BUILT_IN,
    SCHEDULED_TASKS_ID,
    available_versions,
    built_in_meta,
    default_of,
    evaluate,
    feature_id,
)
from crewhub_loops.domain.feature_states import FeatureState, FeatureStateStore
from crewhub_loops.domain.plugin_permissions import asks_to_listen, may_listen
from crewhub_loops.domain.plugins import gone_but_on, state_of
from crewhub_loops.domain.projects import project_is_archived
from crewhub_loops.domain.tx import dispatch_is_open
from crewhub_loops.plugins.bundled import BUNDLED_BUILT_INS
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from crewhub_loops.semver import normalise, satisfies

# the templates as the routers mount them: where each system's own write lives (information). The
# Features screen now writes through the one route, `PUT /api/projects/{slug}/features/{feature_id}`
# (CL-851 6d), which calls these services; the field still names the system's own road.
_PROJECT_FEATURE_ROUTE = "PUT /api/projects/{slug}/features"
_GLOBAL_FEATURE_ROUTE = "PUT /api/features/global/{key}"
_PLUGIN_ROUTE = "PUT /api/projects/{slug}/plugins/{plugin_id}"
_AUTOMATIONS_ROUTE = "PUT /api/projects/{slug}/automations/settings"
_SCHEDULED_ROUTE = "PUT /api/projects/{slug}/scheduled-tasks-settings"

# one entry type: the contract's. Its validator holds the shape, so an adapter that builds a wrong
# entry fails here, not at the router.
CatalogueEntry = CatalogueEntryOut


@dataclass(frozen=True)
class ProjectView:
    """Who is looking, and the one server setting the catalogue needs (CL-849). `principal` None =
    `can_change` is not told."""

    principal: Principal | None
    watchdog_mode: str  # `settings.watchdog_mode`: off, observe or nudge
    # the built-ins whose plugin decides and is not there: nothing new runs
    undecided: frozenset[str] = frozenset()
    # plugins that are gone and whose required check refuses changes (`plugin_vetoes`)
    refusing: frozenset[str] = frozenset()


# ---- who may switch: one predicate per source, the rule of that source's own write -------------
# Each is the rule its write applies, in the same terms, plus "the project is not archived" (every
# one of the four writes ends in `require_active_project`, which asks `project_is_archived`). The
# route still decides; these only let the screen say it first. A change to a write's rule is made
# in the write AND in its predicate here (the one write of 6d calls the same services, so it does
# not change this: a later step moves the rule to data).


def manifest_meta(manifest: PluginManifest, available: Mapping[str, str]) -> FeatureMeta:
    """Compute SDK 2 hook compatibility and dependencies against the installed versions."""
    hooks = manifest.requires.hooks
    compatible = (
        manifest.sdk in SUPPORTED_SDKS and hooks is not None and satisfies(HOOK_API_VERSION, hooks)
    )
    return FeatureMeta(
        version=normalise(manifest.version),  # the plugin list keeps the manifest's own string
        channel=manifest.channel,
        compatibility=FeatureCompatibility(sdk=manifest.sdk, hooks=hooks, compatible=compatible),
        dependencies=evaluate(manifest.requires.features, available),
    )


def _archived(reader: Reader, project_id: str) -> bool:
    """A project that does not exist reads as it always did (the defaults): not archived."""
    row = reader.query_one("SELECT archived_at FROM projects WHERE id = ?", (project_id,))
    return row is not None and project_is_archived(row)


def _active(reader: Reader, project_id: str) -> bool:
    return not _archived(reader, project_id)


def _may_switch_feature(reader: Reader, view: ProjectView, project_id: str) -> bool | None:
    """`features.set_feature`: `require_human_admin` (domain/features.py:271), then the
    active-project guard. (A lead's delegated write is an agent's: an agent does not reach this
    catalogue.)"""
    if view.principal is None:
        return None
    return is_human_admin(reader, view.principal.id) and _active(reader, project_id)


def _may_switch_plugin(reader: Reader, view: ProjectView, project_id: str) -> bool | None:
    """`plugins.set_enabled`: `require_human_admin` (domain/plugins.py:53), then the active-project
    guard (:56)."""
    if view.principal is None:
        return None
    return is_human_admin(reader, view.principal.id) and _active(reader, project_id)


def _may_switch_automations(reader: Reader, view: ProjectView, project_id: str) -> bool | None:
    """`automations.put_settings`: `_require_admin(principal)` (domain/automations.py:988), then
    the active-project guard."""
    if view.principal is None:
        return None
    return view.principal.is_admin and _active(reader, project_id)


def _may_switch_scheduled(reader: Reader, view: ProjectView, project_id: str) -> bool | None:
    """`scheduled_tasks.put_settings`: `_require_admin(principal)` (domain/scheduled_tasks.py:531),
    then the active-project guard (:761)."""
    if view.principal is None:
        return None
    return view.principal.is_admin and _active(reader, project_id)


def _plugins(registry: PluginRegistry) -> list[Installed]:
    """The installed plugins that are PLUGINS: CL-859 R1a, the bundled built-ins are the
    existing built-in entries (one switch, one card), never a second entry of the plugin list."""
    return [i for i in registry.list() if i.manifest.id not in BUNDLED_BUILT_INS]


def _sdks(registry: PluginRegistry) -> dict[str, int]:
    """CL-859 R1a: the SDK of each bundled built-in that is loaded: its built-in entry says `sdk: 2`
    and nothing else about it changes."""
    return {
        i.manifest.id: i.manifest.sdk for i in registry.list() if i.manifest.id in BUNDLED_BUILT_INS
    }


def _available(registry: PluginRegistry) -> Mapping[str, str]:
    return available_versions(
        {i.manifest.id: normalise(i.manifest.version) for i in registry.list()},
        # The host still runs automations if the comparison package fails, and a lifecycle whose
        # package does not decide.
        # Mirror the hook graph while keeping deliberate removals absent.
        registry.missing_lifecycles
        | {
            b.id
            for b in registry.builtins
            if b.state != "ok"
            and not (
                b.state == "unavailable"
                and (
                    b.id == AUTOMATIONS_ID
                    or b.id in frozenset(lifecycle.FEATURES) - registry.deciding_lifecycles
                )
            )
        },
    )


def _feature_entry(
    state: features.FeatureState,
    scope: CatalogueScope,
    route: str,
    available: Mapping[str, str],
    can_change: bool | None = None,
    sdks: Mapping[str, int] | None = None,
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
        meta=(
            built_in_meta(entry_id, available, (sdks or {}).get(entry_id)) if is_switch else None
        ),
        write_route=route,
        can_change=can_change if is_switch else None,
    )


# ---- the adapters of the project scope --------------------------------------------------------


def _project_switches(
    reader: Reader,
    registry: PluginRegistry,
    project_id: str,
    view: ProjectView,
    store: FeatureStateStore,
) -> list[CatalogueEntry]:
    """Every on/off switch of a project: the built-in features, automations, scheduled tasks and
    the installed plugins. What each says (value, revision, actor, time) comes from the ONE store
    read; label, default, meta, route and who may switch come from the inventory, the registry and
    the predicates. A switch with no state was never set: its default, revision 0, no actor."""
    states = store.read(reader, project_id, {i.manifest.id for i in _plugins(registry)})
    available = _available(registry)
    sdks = _sdks(registry)
    out: list[CatalogueEntry] = []
    may = _may_switch_feature(reader, view, project_id)
    for feature in features.REGISTRY.values():
        if feature.type != "bool":
            continue
        s = states.get(feature_id(feature.key))
        shown = features.FeatureState(
            feature,
            default_of(feature_id(feature.key)) if s is None else s.enabled,
            0 if s is None else s.revision,
            None if s is None else s.updated_at,
            None if s is None else s.updated_by,
        )
        out.append(_feature_entry(shown, "project", _PROJECT_FEATURE_ROUTE, available, may, sdks))
    for entry_id, system, label, route, may_switch in (
        (
            AUTOMATIONS_ID,
            "automations",
            "Automations",
            _AUTOMATIONS_ROUTE,
            _may_switch_automations,
        ),
        (
            SCHEDULED_TASKS_ID,
            "scheduledTasks",
            "Scheduled tasks",
            _SCHEDULED_ROUTE,
            _may_switch_scheduled,
        ),
    ):
        out.append(
            _settings_entry(
                entry_id,
                system,  # type: ignore[arg-type]
                label,
                states.get(entry_id),
                route,
                available,
                may_switch(reader, view, project_id),
                sdks.get(entry_id),
            )
        )
    may_plugin = _may_switch_plugin(reader, view, project_id)
    for item in _plugins(registry):
        s = states.get(item.manifest.id)
        out.append(
            CatalogueEntry(
                id=item.manifest.id,
                system="plugins",
                key=item.manifest.id,
                label=item.manifest.title,
                scope="project",
                kind="switch",
                value=False if s is None else s.enabled,
                default=False,
                revision=0 if s is None else s.revision,
                meta=manifest_meta(item.manifest, available),
                write_route=_PLUGIN_ROUTE,
                can_change=may_plugin,
                asks_to_listen=asks_to_listen(item),
                listens=may_listen(item, reader, project_id),
            )
        )
    titles = {p.id: p.title for p in registry.left_out}
    for plugin_id in gone_but_on(reader, project_id, {i.manifest.id for i in registry.list()}):
        enabled, revision = state_of(reader, project_id, plugin_id)
        out.append(gone_entry(plugin_id, titles.get(plugin_id), enabled, revision, may_plugin))
    return out


def gone_entry(
    plugin_id: str, title: str | None, enabled: bool, revision: int, can_change: bool | None
) -> CatalogueEntry:
    """The switch of a plugin that is not here (`plugins.gone_but_on`)."""
    return CatalogueEntry(
        id=plugin_id,
        system="plugins",
        key=plugin_id,
        label=title or plugin_id,
        scope="project",
        kind="switch",
        value=enabled,
        default=False,
        revision=revision,
        write_route=_PLUGIN_ROUTE,
        can_change=can_change,
    )


def _project_settings(
    reader: Reader,
    registry: PluginRegistry,
    project_id: str,
    view: ProjectView,
    store: FeatureStateStore,
) -> list[CatalogueEntry]:
    """The numbers and options of a project's features: a `setting` is not in the store."""
    available = _available(registry)
    return [
        _feature_entry(state, "project", _PROJECT_FEATURE_ROUTE, available)
        for state in features.list_features(reader, project_id)
        if state.feature.type != "bool"
    ]


def _settings_entry(
    entry_id: str,
    system: CatalogueSystem,
    label: str,
    state: FeatureState | None,
    route: str,
    available: Mapping[str, str],
    can_change: bool | None,
    sdk: int | None,
) -> CatalogueEntry:
    return CatalogueEntry(
        id=entry_id,
        system=system,
        key="enabled",
        label=label,
        scope="project",
        kind="switch",
        value=False if state is None else state.enabled,
        default=False,
        revision=0 if state is None else state.revision,
        updated_at=None if state is None else state.updated_at,
        updated_by=None if state is None else state.updated_by,
        meta=built_in_meta(entry_id, available, sdk),
        write_route=route,
        can_change=can_change,
    )


_PROJECT_ADAPTERS: tuple[
    Callable[[Reader, PluginRegistry, str, ProjectView, FeatureStateStore], list[CatalogueEntry]],
    ...,
] = (
    _project_switches,
    _project_settings,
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
            meta=manifest_meta(item.manifest, available),
        )
        for item in _plugins(registry)
    ]


_INSTALLATION_ADAPTERS: tuple[Callable[[Reader, PluginRegistry], list[CatalogueEntry]], ...] = (
    _installation_flags,
    _installation_plugins,
)


def installation_catalogue(reader: Reader, registry: PluginRegistry) -> list[CatalogueEntry]:
    """The installation's flags, the effective brake and the installed plugins."""
    return [e for adapter in _INSTALLATION_ADAPTERS for e in adapter(reader, registry)]


def project_catalogue(
    reader: Reader,
    registry: PluginRegistry,
    project_id: str,
    view: ProjectView | None = None,
    store: FeatureStateStore | None = None,
) -> list[CatalogueEntry]:
    """One project's features, plugin switches, automations switch and scheduled-tasks switch, in
    the inventory's order (the built-ins as `BUILT_IN` lists them, then the plugins by ID, then the
    settings), each switch with the reason it is not working, if it is not."""
    view = view or ProjectView(principal=None, watchdog_mode="nudge")
    store = store or FeatureStateStore()
    rows = [
        e
        for adapter in _PROJECT_ADAPTERS
        for e in adapter(reader, registry, project_id, view, store)
    ]
    archived = _archived(reader, project_id)
    known = builtins(reader, registry)
    gone = {
        b.id: FeatureRemovedOut(reason=b.reason, removed_by=b.removed_by, removed_at=b.removed_at)
        for b in known.values()
        if b.state == "removed" and b.removed_by
    }
    waiting = {  # its plugin decides, and is not there to be asked, or was too late too often
        i
        for i in plugin_answers.FEATURES
        if plugin_answers.decides(i)
        and (i not in known or known[i].state != "ok" or plugin_answers.shut(i))
    }
    stops = _Stops(
        archived=archived,
        refusing=view.refusing,
        removed=plugin_answers.FEATURES & gone.keys(),
        unavailable_packages=lifecycle.unavailable_features({"plugins": registry})
        | view.undecided
        | waiting,
        scheduled_paused=features.scheduled_tasks_paused(reader),
        dispatch_open=dispatch_is_open(reader),
        watchdog_mode=view.watchdog_mode,
    )
    left = {p.id: p.reason for p in registry.left_out}
    rows = [
        e.model_copy(update={"left_out": left.get(e.id), "removed": gone.get(e.id)})
        if e.kind == "switch" and e.system != "plugins" and (e.id in left or e.id in gone)
        else e
        for e in _with_reasons(rows, stops)
    ]
    rows = [  # it works, so it is not in `_with_reasons`: nothing that needs it stops
        e.model_copy(update={"reason": "package_slow"})
        if e.value is True and e.reason is None and plugin_answers.slow(e.id)
        else e
        for e in rows
    ]
    return sorted(rows, key=_position)


_BUILT_IN_ORDER = {entry_id: i for i, entry_id in enumerate(BUILT_IN)}


def _position(e: CatalogueEntry) -> tuple[int, int, str]:
    if e.kind == "switch" and e.id in _BUILT_IN_ORDER:
        return (0, _BUILT_IN_ORDER[e.id], "")
    return (1 if e.kind == "switch" else 2, 0, e.id)


_WATCHDOG_ID = feature_id(features.WATCHDOG_NUDGE)


@dataclass(frozen=True)
class _Stops:
    """The installation's and the project's conditions that stop a feature, each read from the place
    the feature's own code reads it."""

    archived: bool
    refusing: frozenset[str]  # `ProjectView.refusing`
    removed: frozenset[str]  # `builtin_plugins.set_removed`: it sends and writes nothing
    unavailable_packages: frozenset[str]  # `lifecycle.unavailable`: new work is refused
    scheduled_paused: bool  # `features.scheduled_tasks_paused`: the operator's brake or the owner's
    dispatch_open: bool  # `Tx.dispatch_open` (`dispatch_is_open`): scheduled runs and nudges
    watchdog_mode: str  # `settings.watchdog_mode`: `off` starts no watchdog thread (runner.py)


def _own_reason(e: CatalogueEntry, stops: _Stops) -> CatalogueReason | None:
    """What stops an ON switch whatever the other switches say; each is a condition the feature's
    own code already reads."""
    if stops.archived:
        return "project_archived"
    if e.id in stops.removed:
        return "plugin_removed"
    if e.system == "plugins" and e.meta is None:
        return "plugin_gone_required" if e.id in stops.refusing else "plugin_gone"
    if e.id == SCHEDULED_TASKS_ID:
        # `scheduled_tasks._skip_reason`: paused, then dispatch closed; with the watchdog off the
        # scheduling threads never start (`watchdog/runner.py`), `observe` still runs them
        if stops.scheduled_paused:
            return "installation_paused"
        if not stops.dispatch_open:
            return "dispatch_closed"
        if stops.watchdog_mode == "off":
            return "watchdog_off"
    if e.id == _WATCHDOG_ID:  # `watchdog.py`: only `nudge` sends, and only while dispatch is open
        if not stops.dispatch_open:
            return "dispatch_closed"
        if stops.watchdog_mode != "nudge":
            return "watchdog_not_nudging"
    if e.system != "plugins" and e.meta is not None and not e.meta.compatibility.compatible:
        return "incompatible"
    if e.id in stops.unavailable_packages:
        return "package_unavailable"
    return None


def _with_reasons(rows: list[CatalogueEntry], stops: _Stops) -> list[CatalogueEntry]:
    """An ON switch that does not work gets a `reason` (and `blocked_by`, for a dependency); the
    saved decision stays as it is (CL-844 analysis 2.5).

    A dependency counts only when it is EFFECTIVELY on: present, accepted at its version, on, and
    itself without a reason, so a chain A -> B -> C is settled by repeating until nothing changes
    (reasons only grow; a cycle of ON switches stays working).

    A PLUGIN's `requires.features` is declared, not enforced (no code reads it when the plugin
    runs): a plugin gets no dependency or compatibility reason, and the declaration stays visible
    in `meta.dependencies[].satisfied`. Only the stop every feature has (an archived project)
    applies."""
    switches = {e.id: e for e in rows if e.kind == "switch"}
    why: dict[str, tuple[CatalogueReason, list[str]]] = {}
    for e in switches.values():
        own = _own_reason(e, stops)
        if e.value is True and own is not None:
            why[e.id] = (own, [])

    def effective(entry_id: str) -> bool:
        e = switches.get(entry_id)
        return e is not None and e.value is True and entry_id not in why

    changed = True
    while changed:
        changed = False
        for e in switches.values():
            if e.value is not True or e.id in why or e.system == "plugins" or e.meta is None:
                continue
            gone = [d.id for d in e.meta.dependencies if d.id not in switches or not d.satisfied]
            off = [
                d.id
                for d in e.meta.dependencies
                if d.id in switches and d.satisfied and not effective(d.id)
            ]
            if gone or off:
                why[e.id] = ("dependency_off", off) if off else ("dependency_unavailable", gone)
                changed = True
    return [
        e.model_copy(update={"reason": why[e.id][0], "blocked_by": why[e.id][1]})
        if e.id in why and e.kind == "switch"
        else e
        for e in rows
    ]
