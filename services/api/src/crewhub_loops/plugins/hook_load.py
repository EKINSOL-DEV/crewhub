"""CL-852 (S2): the SDK 2 half of the plugin loader, behind one call: `load`. The loader
(`loader.py`) has already loaded every SDK 1 plugin exactly as before; `load` then
(1) declares what each of them contributes, for observation;
(2) imports every SDK 2 plugin and runs its `register(ctx)`: no database, nothing migrated yet;
(3) builds and validates the WHOLE registry, once, and publishes exactly that table;
(4) only then runs the SDK 2 migrations, in dependency order.
A refusal in (2) or (3) stops the start before any SDK 2 migration, with one sentence naming the
plugin and the reason word `hooks_invalid`. The dispatcher it returns has every hook in `observe`
mode; nothing in a request path calls it."""

import asyncio
import inspect
import logging
from collections.abc import Callable, Collection, Iterable, Mapping, MutableMapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import feature_graph
from crewhub_loops.domain.feature_enablement import Graph, effective_ids
from crewhub_loops.domain.feature_inventory import AUTOMATIONS_ID
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.hook_commands import TxContext
from crewhub_loops.domain.hook_events import event_declarations
from crewhub_loops.domain.tx import Tx
from crewhub_loops.hooks.dispatch import Dispatcher
from crewhub_loops.hooks.errors import HookRegistrationError
from crewhub_loops.hooks.events import EventDecl
from crewhub_loops.hooks.jobs import check_job
from crewhub_loops.hooks.registry import (
    Registration,
    Registry,
    check_capabilities,
    check_pending,
    check_routes,
)
from crewhub_loops.hooks.spec import hookimpl
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins.contributions import registration
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.hook_context import HookContext
from crewhub_loops.plugins.sdk1_adapter import undo_declarations

if TYPE_CHECKING:
    from crewhub_loops.plugins.context import PluginContext

log = logging.getLogger(__name__)
HOOKS_SERVICE_KEY = "hooks"  # where the loader keeps the dispatcher in `state.services`


def dependency_ranks(
    requires: Mapping[str, Iterable[str]], refuse_for: Collection[str] | None = None
) -> dict[str, int]:
    """`feature_graph.dependency_ranks`, a cycle as a `PluginError` that stops the start."""
    cycle: feature_graph.FeatureCycleError | None = None
    try:
        return feature_graph.dependency_ranks(requires, refuse_for)
    except feature_graph.FeatureCycleError as exc:
        cycle = exc  # the sentence is ours (names of plugins); built below, outside the handler
    raise _cycle_refused(cycle)


def _cycle_refused(cycle: feature_graph.FeatureCycleError) -> PluginError:
    return PluginError(
        f"plugins require each other in a cycle: {cycle.cycle_text}",
        reason="hooks_invalid",
        plugin=cycle.feature_id,
    )


def _graph(manifests: Sequence[PluginManifest], sdk2_ids: Collection[str]) -> Graph:
    """The ONE graph of plugins and built-ins (hook ranks here, enablement in the observer), a
    cycle of an SDK 2 plugin as a `PluginError` that stops the start."""
    cycle: feature_graph.FeatureCycleError | None = None
    try:
        return Graph({m.id: m for m in manifests}, refuse_for=sdk2_ids)
    except feature_graph.FeatureCycleError as exc:
        cycle = exc
    raise _cycle_refused(cycle)


def refuse_bad_capabilities(manifest: PluginManifest) -> None:
    """CL-858: an SDK 2 manifest's commands and host tasks held to the registry's own rule
    (`check_capabilities`: the one place it is written, which step 9 will change), at the moment the
    manifest is read: a refusal is `invalid_manifest`, naming the plugin."""
    refused: HookRegistrationError | None = None
    try:
        check_capabilities(manifest.id, tuple(manifest.commands), tuple(manifest.host_tasks))
    except HookRegistrationError as exc:
        refused = exc  # the sentence is ours; built outside the handler
    if refused is not None:
        raise PluginError(
            f"plugin {manifest.id}: {refused}", reason="invalid_manifest", plugin=manifest.id
        )


def collect(manifest: PluginManifest, module: ModuleType, rank: int) -> Registration:
    """Run `register(ctx)` of one SDK 2 plugin (no database, no router) and return what it
    registered. `register` is a plain function that returns nothing: an `async def` or a
    generator would return an object and run no code, which would look like "registered
    nothing"."""
    ctx = HookContext(manifest.id)
    try:
        returned = module.register(ctx)
    except PluginError as exc:
        exc.plugin = manifest.id  # whatever the plugin wrote, the folder being loaded is named
        raise
    except Exception as exc:  # noqa: BLE001
        raise PluginError(
            f"plugin {manifest.id}: register(ctx) failed ({type(exc).__name__}: {exc})",
            reason="register_failed",
            plugin=manifest.id,
        ) from None
    finally:
        impls = ctx.hooks.close()  # also when it raised: a kept `ctx` cannot register later
    if returned is not None:
        if inspect.iscoroutine(returned) or inspect.isgenerator(returned):
            returned.close()  # nothing of the plugin ran: do not leave it un-awaited
        raise PluginError(
            f"plugin {manifest.id}: register(ctx) is a plain function that returns nothing"
            " (not async, not a generator)",
            reason="hooks_invalid",
            plugin=manifest.id,
        )
    # CL-858: the lists the plugin was reviewed with are the lists it can reach, as TUPLES (what
    # the registry checks), taken whole from the manifest
    return Registration(
        manifest.id,
        impls,
        rank=rank,
        commands=tuple(manifest.commands),
        host_tasks=tuple(manifest.host_tasks),
    )


_LOST: set[str] = set()  # the observation lines already logged in this process


def observation_lost(what: str) -> None:
    """A step of observation failed where a start must go on: ONE log line per process for each
    kind, and the log call itself can never leave (a faulty handler stops nothing)."""
    if what not in _LOST:
        _LOST.add(what)
        try:
            log.warning("plugins: %s", what)
        except BaseException:  # noqa: BLE001, S110 - not even the log call may leave
            pass


def _declared(manifest: PluginManifest, ctx: "PluginContext", rank: int) -> Registration:
    """What an SDK 1 plugin contributes, for observation only: a failure to read it never stops a
    start that worked before (the plugin is then registered with no declarations). The registry's
    own checks of its routes and jobs are made HERE, inside this fallback, so a malformed route (a
    method that is an empty string) can never stop a start that worked; they are strict at
    publication only for an SDK 2 plugin."""
    plugin_id = manifest.id
    try:
        reg = registration(ctx, manifest, rank, declared=undo_declarations(ctx))
        check_routes(plugin_id, reg.routes)
        for job in reg.jobs:
            check_job(plugin_id, job, core=False)
        return reg
    except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001
        failure = type(exc).__name__  # the sentence is built outside the handler's text
        observation_lost(f"plugin {plugin_id}: its contributions were not recorded ({failure})")
        return Registration(plugin_id, rank=rank)


# The OLD path's answer for a feature whose hard-wired code looks at an event: is it ON in the
# project, by the old table (the raw switch). One query, made only for an event the old path
# looked at.
_OLD_SWITCH = {
    AUTOMATIONS_ID: "SELECT enabled FROM automation_settings WHERE project_id = ?",
}


@hookimpl("on_event")
def _automations_observed(event_type: str) -> None:
    """The core's automations as a subscriber of every event, in observation only (nothing is
    ever executed): so a normal start compares the hard-wired automation candidates with the
    dispatcher's view (`Observation.mismatches`) before step 14 lets the dispatcher decide."""


def report_observer(services: Mapping[str, object]) -> Callable[[], None]:
    """What the loader calls ONCE when the server stops: the observation as one INFO line. In
    memory only (no table, no route); never raises, the log call included."""
    dispatcher = services.get(HOOKS_SERVICE_KEY)

    def report() -> None:
        if not isinstance(dispatcher, Dispatcher):
            return
        try:
            line = dispatcher.report_line()
        except Exception:  # noqa: BLE001 - a bug in the report leaves ONE trace, never a stop
            observation_lost("the observation report could not be built")
            return
        try:
            log.info("%s", line)
        except BaseException:  # noqa: BLE001, S110 - not even the log call may leave
            pass

    return report


def start_observer(services: Mapping[str, object]) -> Callable[[Iterable[tuple[str, int]]], None]:
    """What the loader calls with the timers it started (feature, seconds): the registry's job list
    is compared with them, in observation. Nothing when the registry is not there."""
    dispatcher = services.get(HOOKS_SERVICE_KEY)
    if isinstance(dispatcher, Dispatcher):
        return dispatcher.observe_start_list
    return lambda started: None


def unloader(services: Mapping[str, object]) -> Callable[[], int]:
    """What the loader calls when the server stops, after the SDK 1 undos: every `on_unload` of the
    registry, one failing never stopping the others. Returns how many failed."""
    dispatcher = services.get(HOOKS_SERVICE_KEY)
    if isinstance(dispatcher, Dispatcher):
        return dispatcher.unload
    return lambda: 0


def _observe_events(
    dispatcher: Dispatcher, db: Database, states: FeatureStateStore, graph: Graph
) -> None:
    """CL-852 (S5): tell the dispatcher of every event a write emits, in observation only. Set on
    EVERY load: with no subscriber `db.event_observer` is None (an emit costs one attribute test),
    and a previous load's observer never stays. The graph is the loader's, built once; the unit of
    work of an event is the emitting transaction itself (`TxContext`), one session per
    transaction (enablement is read once per project and write, dropped when a feature switch
    event or a rolled-back savepoint says it may have changed)."""
    if not dispatcher.has_event_subscribers:
        db.event_observer = None
        return

    def observe(
        tx: Tx, event_type: str, project_id: str | None, hardwired: Mapping[str, bool]
    ) -> None:
        session = tx.observer_state
        if session is None or event_type == "feature.updated":
            ctx = TxContext(tx, lambda p: effective_ids(tx, states, p, graph), lambda: None)
            session = tx.observer_state = dispatcher.observing(ctx)
        did: dict[str, bool] = {}
        if project_id is not None:
            for feature_id in hardwired:
                query = _OLD_SWITCH.get(feature_id)
                if query is not None:
                    row = tx.query_one(query, (project_id,))
                    did[feature_id] = row is not None and bool(row["enabled"])
        dispatcher.observe_event(session, event_type, project_id, did)

    db.event_observer = observe


def load(
    *,
    manifests: Sequence[PluginManifest],
    sdk1_contexts: Mapping[str, "PluginContext"],
    sdk2: Sequence[tuple[Path, PluginManifest]],
    load_module: Callable[[PluginManifest, Path], ModuleType],
    migrate: Callable[[PluginManifest, Path], None],
    services: MutableMapping[str, object],
    db: Database | None = None,
    states: FeatureStateStore | None = None,
) -> None:
    """The order is in the module docstring. `manifests` are ALL plugins (the ranks come from the
    whole dependency graph, a path through an SDK 1 plugin included); `sdk1_contexts` the contexts
    of the loaded SDK 1 plugins by ID; `migrate` applies one plugin's own migrations. The
    dispatcher is put in `services` (this module is the only one that names the key), after the
    migrations."""
    pending = check_pending(SPECS)  # the boot check: no hook declared and forgotten
    if pending:
        raise PluginError(
            f"hooks {', '.join(pending)}: each names exactly one of a call site and declared_only",
            reason="hooks_invalid",
        )
    sdk2_ids = {m.id for _, m in sdk2}
    graph = _graph(manifests, sdk2_ids)  # the ONE ranking
    ranks = graph.ranks
    by_id = {m.id: m for m in manifests}
    regs = [_declared(by_id[pid], ctx, ranks[pid]) for pid, ctx in sorted(sdk1_contexts.items())]
    ordered = sorted(sdk2, key=lambda fm: (ranks[fm[1].id], fm[1].id))
    for folder, manifest in ordered:
        regs.append(collect(manifest, load_module(manifest, folder), ranks[manifest.id]))
    regs.append(Registration(AUTOMATIONS_ID, (_automations_observed,), graph.ranks[AUTOMATIONS_ID]))
    registry = Registry(SPECS)
    refused: HookRegistrationError | None = None
    try:
        registry.publish(regs)  # the whole set, once; the table the server will use
    except HookRegistrationError as exc:
        refused = exc  # the sentence is ours (the log line never carries it, only the reason word)
    if refused is not None:
        who = refused.feature_id
        raise PluginError(
            f"plugin {who}: its hooks are not valid ({refused})"
            if who
            else f"the plugins' hooks are not valid together ({refused})",
            reason="hooks_invalid",
            plugin=who or "",
        )
    for folder, manifest in ordered:  # only now does an SDK 2 plugin touch the database
        migrate(manifest, folder)
    dispatcher = Dispatcher(
        registry, events=[EventDecl(*declared) for declared in event_declarations()]
    )
    services[HOOKS_SERVICE_KEY] = dispatcher
    if db is not None and states is not None:
        _observe_events(dispatcher, db, states, graph)
