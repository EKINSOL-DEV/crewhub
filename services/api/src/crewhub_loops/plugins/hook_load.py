"""CL-852 (S2), CL-858 (S3): the SDK 2 half of the plugin loader, in two calls the loader owns the
sequence of. The loader (`loader.py`) has already loaded every SDK 1 plugin exactly as before.
`prepare` (1) declares what each SDK 1 plugin contributes, for observation; (2) builds every SDK 2
context, imports each plugin and runs its `register(ctx)` (database shut, nothing migrated);
(3) runs every route check; (4) builds and validates the WHOLE registry, once, and publishes
exactly that table. It writes nothing. The loader then migrates every SDK 2 plugin in dependency
order, opens and mounts them, and calls `activate`, which puts the dispatcher (every hook in
`observe` mode; nothing in a request path calls it) in the services. A refusal in `prepare` stops
the start before any SDK 2 migration, with one sentence naming the plugin."""

import asyncio
import inspect
import logging
import os
import sys
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    MutableMapping,
    Sequence,
)
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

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
from crewhub_loops.hooks.dispatch import UnloadProgress as UnloadProgress
from crewhub_loops.hooks.errors import HookRegistrationError, classify
from crewhub_loops.hooks.events import EventDecl
from crewhub_loops.hooks.jobs import check_job
from crewhub_loops.hooks.nudge_views import DECISION_HOOKS, DECISION_OWNERS, owns_decision
from crewhub_loops.hooks.registry import (
    Registration,
    Registry,
    check_capabilities,
    check_pending,
    check_routes,
)
from crewhub_loops.hooks.spec import MARK, ImplMark, Mode, hookimpl, spec_key
from crewhub_loops.hooks.specs import ON_UNLOAD, SPECS
from crewhub_loops.plugins import loader_state
from crewhub_loops.plugins.contributions import registration
from crewhub_loops.plugins.errors import CoreRefusal, PluginError, PluginOwnFailure
from crewhub_loops.plugins.hook_context import SDK2_CTX_NAMES, Sdk2Context
from crewhub_loops.plugins.reviewed import ReviewedManifest
from crewhub_loops.plugins.sdk1_adapter import undo_declarations
from crewhub_loops.plugins.window import WindowControl

if TYPE_CHECKING:
    from crewhub_loops.plugins.context import PluginContext

log = logging.getLogger(__name__)
HOOKS_SERVICE_KEY = "hooks"  # where the loader keeps the dispatcher in `state.services`


def guard_refused(error: Exception) -> bool:
    """Only the loader translates the hook API's explicit refusal into a core decision."""
    return classify(error) == "refusal"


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


def _graph(
    manifests: Sequence[PluginManifest],
    sdk2_ids: Collection[str],
    absent: Collection[str] = (),
) -> Graph:
    """The ONE graph of plugins and built-ins (hook ranks here, enablement in the observer), a
    cycle of an SDK 2 plugin as a `PluginError` that stops the start."""
    cycle: feature_graph.FeatureCycleError | None = None
    try:
        return Graph({m.id: m for m in manifests}, refuse_for=sdk2_ids, absent=absent)
    except feature_graph.FeatureCycleError as exc:
        cycle = exc
    raise _cycle_refused(cycle)


def refuse_cycle(
    manifests: Sequence[PluginManifest], sdk2_ids: Collection[str], absent: Collection[str]
) -> None:
    """The refusal of `prepare` for plugins that need each other in a cycle, without loading one
    (the check before an update, CL-915)."""
    _graph(manifests, sdk2_ids, absent)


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


def collect(
    manifest: PluginManifest,
    module: ModuleType,
    ctx: Sdk2Context,
    rank: int,
    *,
    decision_owner: bool = False,
) -> Registration:
    """Run `register(ctx)` of one SDK 2 plugin, inside the context's registration window (the
    database is shut, nothing is migrated yet), and return what it contributed: its hook
    functions, the routes on its router, its timers, and the commands and host tasks of its
    manifest (`contributions.registration`). `register` is a plain function that returns nothing:
    an `async def` or a generator would return an object and run no code, which would look like
    "registered nothing"."""
    control = loader_state.of(ctx).control
    try:
        with control.register():  # the loader's window
            returned = module.register(ctx)
    except CoreRefusal as exc:
        exc.plugin = manifest.id  # core's own refusal of the registration: never isolated (CL-859)
        raise
    except Exception as exc:  # noqa: BLE001
        hidden = _recorded_refusal(control, manifest)
        if hidden is not None:  # core refused something and the plugin's code hid it
            raise hidden from None
        if isinstance(exc, PluginError):
            # the plugin's own `PluginError` (its own code made it; core's are `CoreRefusal`): the
            # same sentence, reason and plugin as before, of a class that says where it happened
            raise PluginOwnFailure(str(exc), reason=exc.reason, plugin=manifest.id) from exc
        raise PluginOwnFailure(
            f"plugin {manifest.id}: register(ctx) failed ({type(exc).__name__}: {exc})",
            reason="register_failed",
            plugin=manifest.id,
        ) from None
    finally:
        impls = ctx.hooks.close()  # also when it raised: a kept `ctx` cannot register later
    swallowed = _recorded_refusal(control, manifest)
    if swallowed is not None:  # caught and ignored by the plugin: the refusal still stops the start
        raise swallowed
    if returned is not None:
        if inspect.iscoroutine(returned) or inspect.isgenerator(returned):
            returned.close()  # nothing of the plugin ran: do not leave it un-awaited
        raise PluginError(
            f"plugin {manifest.id}: register(ctx) is a plain function that returns nothing"
            " (not async, not a generator)",
            reason="hooks_invalid",
            plugin=manifest.id,
        )
    reviewed = loader_state.of(ctx).reviewed
    refuse_decision_hooks(reviewed, ctx, impls, decision_owner)
    return registration(ctx, reviewed, rank, impls=impls)


def _decision_key(fn: object) -> str | None:
    """The decision hook a function is marked for (the name as the registry reads it), or None."""
    mark = getattr(fn, MARK, None)
    if isinstance(mark, ImplMark) and (key := spec_key(mark)) in DECISION_HOOKS:
        return str.__str__(key)  # the plain text, also of a `str`-enum member
    return None


def refuse_decision_hooks(
    manifest: ReviewedManifest, ctx: Sdk2Context, impls: Sequence[object], decision_owner: bool
) -> None:
    """A genuine built-in may register at most one function for each decision it owns.
    Check every mark, including contributions discarded after a failed registration.
    A marked function may never double as a timer or route outside `run_targeted`.
    """
    marked = [k for fn in impls if (k := _decision_key(fn)) is not None]
    for hook in sorted(marked):
        if not decision_owner or not owns_decision(hook, manifest.id):
            raise PluginError(
                f"plugin {manifest.id}: the hook {hook} is not open to plugins yet",
                reason="hooks_invalid",
                plugin=manifest.id,
            )
    if len(marked) != len(set(marked)):
        raise PluginError(
            f"plugin {manifest.id}: one implementation of each decision hook, not several",
            reason="hooks_invalid",
            plugin=manifest.id,
        )
    callbacks = [fn for _, fn in ctx.timers] + [
        getattr(route, "endpoint", None) for route in ctx.router.routes
    ]
    if any(_decision_key(fn) is not None for fn in callbacks):
        raise PluginError(
            f"plugin {manifest.id}: a decision hook function is not a timer or a route handler",
            reason="hooks_invalid",
            plugin=manifest.id,
        )


def _recorded_refusal(control: WindowControl, manifest: PluginManifest) -> CoreRefusal | None:
    """The first refusal core noted on this plugin's window (any thread), or None."""
    for refusal in control.refusals:
        if isinstance(refusal, CoreRefusal):
            refusal.plugin = manifest.id
            return refusal
    return None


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


def _with_automation_observer(
    regs: list[Registration], rank: int | None, genuine: bool
) -> list[Registration]:
    """The existing observer and the built-in decision use a single feature switch.

    Keep the observer alone if the package is missing or discarded. An explicit
    removal still takes precedence. Never attach a third-party registration.
    """
    if rank is None:
        return regs
    if genuine:
        for index, reg in enumerate(regs):
            if reg.feature_id == AUTOMATIONS_ID:
                regs[index] = replace(reg, impls=(*reg.impls, _automations_observed))
                return regs
    regs.append(Registration(AUTOMATIONS_ID, (_automations_observed,), rank))
    return regs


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


def execute_unloads(services: Mapping[str, object]) -> None:
    """CL-858 S8, called by the lifecycle port when the app starts: `on_unload` is the one hook
    switched from observe to execute. Every other hook stays in observe. Nothing when the
    dispatcher is not there."""
    dispatcher = services.get(HOOKS_SERVICE_KEY)
    if isinstance(dispatcher, Dispatcher):
        dispatcher.set_mode(ON_UNLOAD.name, Mode.EXECUTE)


def unloader(services: Mapping[str, object], progress: UnloadProgress) -> Callable[[], int]:
    """What the loader calls when the server stops, after the SDK 1 undos: every `on_unload` of the
    registry, one failing never stopping the others. Returns how many failed."""
    dispatcher = services.get(HOOKS_SERVICE_KEY)
    if isinstance(dispatcher, Dispatcher):
        progress.total = len(dispatcher.registry.table.impls.get(ON_UNLOAD.name, ()))
        return lambda: dispatcher.unload(progress)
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


@dataclass
class Prepared:
    """What `prepare` built, nothing of it applied: the published registry, the ranking, the SDK 2
    plugins in load order, and each one's context (its router is the one to mount)."""

    registry: Registry
    graph: Graph
    ordered: list[tuple[Path, PluginManifest]]
    contexts: dict[str, Sdk2Context]
    # CL-859 R1a: the bundled built-ins that failed in their own import or `register(ctx)` and were
    # DISCARDED whole (id -> the loader's fixed reason word); empty for every other start
    unavailable: dict[str, str] = field(default_factory=dict)


def prepare(
    *,
    manifests: Sequence[PluginManifest],
    sdk1_contexts: Mapping[str, "PluginContext"],
    sdk2: Sequence[tuple[Path, PluginManifest]],
    load_module: Callable[[PluginManifest, Path], ModuleType],
    make_context: Callable[[PluginManifest], Sdk2Context] = lambda m: _no_sdk2(),
    refuse_routes: Callable[[ReviewedManifest, Sdk2Context], None] = lambda reviewed, ctx: None,
    isolated: Collection[str] = (),
    absent: Collection[str] = (),
    decisions_open: bool = False,
) -> Prepared:
    """Everything that can refuse, and nothing that writes. `manifests` are ALL plugins (the ranks
    come from the whole dependency graph, a path through an SDK 1 plugin included);
    `sdk1_contexts` the contexts of the loaded SDK 1 plugins by ID. In this order, for every SDK 2
    plugin together: its context (the loader builds its prefixed, guarded router), its module and
    `register(ctx)` inside the window, then every route check, then ONE strict publication of the
    whole registry. No migration, no open database and no mounted route happen here: the loader
    does those after this returns, so a refusal leaves none of them behind.

    `isolated` (CL-859 R1a, §1.3): the ids of genuine bundled built-ins. ONLY for them, an exception
    of the plugin's OWN import or `register(ctx)` (a `PluginOwnFailure`, a class the loader makes at
    exactly those two places) does not stop the start: the whole attempt is discarded (its context,
    router, timers, jobs and hook implementations; it joins no registry, route inventory or graph)
    and the id is returned in `Prepared.unavailable` with the loader's own reason word. Every other
    failure
    (a core refusal from `ctx`, the manifest, the route checks, the publication) and every other
    plugin stops the start as ever."""
    pending = check_pending(SPECS)  # the boot check: no hook declared and forgotten
    if pending:
        raise PluginError(
            f"hooks {', '.join(pending)}: each names exactly one of a call site and declared_only",
            reason="hooks_invalid",
        )
    sdk2_ids = {m.id for _, m in sdk2}
    graph = _graph(manifests, sdk2_ids, absent)  # the ONE ranking
    ranks = graph.ranks
    by_id = {m.id: m for m in manifests}
    regs = [_declared(by_id[pid], ctx, ranks[pid]) for pid, ctx in sorted(sdk1_contexts.items())]
    ordered = sorted(sdk2, key=lambda fm: (ranks[fm[1].id], fm[1].id))
    contexts = {m.id: make_context(m) for _, m in ordered}  # every router first
    unavailable: dict[str, str] = {}

    def decision_owner(plugin_id: str) -> bool:
        """The ONE exemption: the owner, genuine, and only when the removals could be read."""
        return decisions_open and plugin_id in DECISION_OWNERS and plugin_id in isolated

    for folder, manifest in ordered:
        phase = "import_failed"  # the loader's word for the running step, never the plugin's
        try:
            with _sys_path_kept(manifest.id in isolated, manifest.id):
                module = load_module(manifest, folder)
                phase = "register_failed"
                registered = collect(
                    manifest,
                    module,
                    contexts[manifest.id],
                    ranks[manifest.id],
                    # The loader verifies provenance and readable removals. Each decision also
                    # needs the explicit hook and feature pair in refuse_decision_hooks.
                    decision_owner=decision_owner(manifest.id),
                )
            regs.append(registered)  # only after the `sys.path` check: a discard never publishes
        except PluginOwnFailure:
            if manifest.id not in isolated:
                raise
            unavailable[manifest.id] = phase
            # never silent: the id and the loader's fixed word, nothing the plugin wrote
            log.error("plugins: bundled built-in %s discarded: %s", manifest.id, phase)
            _discard(
                manifest,
                folder,
                contexts.pop(manifest.id),
                ranks[manifest.id],
                refuse_routes,
                decision_owner(manifest.id),
            )
    if unavailable:  # the discarded plugin joins nothing: not the load order, not the graph
        graph = _graph(
            [m for m in manifests if m.id not in unavailable],
            sdk2_ids - set(unavailable),
            # A failed decision package leaves the legacy automations observer in place.
            # Its own registration, context, manifest and routes are still discarded.
            set(absent) | (set(unavailable) - {AUTOMATIONS_ID}),
        )
        # what it required (or was required by) no longer gives depth: rank and order again
        ordered = sorted(
            ((f, m) for f, m in ordered if m.id not in unavailable),
            key=lambda fm: (graph.ranks[fm[1].id], fm[1].id),
        )
        regs = [replace(r, rank=graph.ranks.get(r.feature_id, r.rank)) for r in regs]
    for _, manifest in ordered:  # every route check, before anything is published or migrated
        ctx = contexts[manifest.id]
        refuse_routes(loader_state.of(ctx).reviewed, ctx)
    _with_automation_observer(regs, graph.ranks.get(AUTOMATIONS_ID), AUTOMATIONS_ID in isolated)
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
    return Prepared(registry, graph, ordered, contexts, unavailable)


@contextmanager
def _sys_path_kept(keep: bool, plugin_id: str = "") -> Iterator[None]:
    """For a genuine built-in: `sys.path` is what it was before its import and `register(ctx)`,
    after a success and after a failure alike (CL-859 R1a). Restored by ASSIGNMENT of a copy, so a
    plugin that replaced `sys.path` by another object (a tuple, say) is undone too, and that alone
    is the plugin's own failure."""
    saved = list(sys.path)
    replaced = False
    try:
        yield
    finally:
        if keep:
            replaced = not isinstance(sys.path, list)
            sys.path = list(saved)
    if replaced:
        raise PluginOwnFailure(
            f"plugin {plugin_id}: it replaced sys.path by something that is not a list",
            reason="register_failed",
            plugin=plugin_id,
        )


def release_modules(folder: Path) -> None:
    """Remove EVERY module whose file lies inside this package folder from `sys.modules` (the entry,
    its helpers, its sub-packages), so nothing of a discarded built-in stays in the process and a
    helper of the same name in another package is imported on its own."""
    prefix = str(folder.resolve()) + os.sep  # a package holds no symlink: a prefix is exact
    purged = []
    for name, module in list(sys.modules.items()):
        origin = getattr(module, "__file__", None)
        if isinstance(origin, str) and origin.startswith(prefix):
            purged.append(name)
    for name in purged:
        sys.modules.pop(name, None)
    for name in purged:  # a parent that stays (a namespace package) must not keep the child
        parent, _, child = name.rpartition(".")
        if parent in sys.modules and hasattr(sys.modules[parent], child):
            delattr(sys.modules[parent], child)


def _discard(
    manifest: PluginManifest,
    folder: Path,
    ctx: Sdk2Context,
    rank: int,
    refuse_routes: Callable[[ReviewedManifest, Sdk2Context], None],
    decision_owner: bool,
) -> None:
    """Discard a bundled built-in that failed in its own import or `register(ctx)` (CL-859 R1a).

    First what it DID register is held to the rules a fatal failure would have stopped the start
    for: its routes (the route checks) and its hook contributions (a scratch publication). A fatal
    one is never masked by the plugin's own failure. Then everything the loader holds for it is
    released: the context's entry (and with it the router and its handlers), and the module."""
    reviewed = loader_state.of(ctx).reviewed
    refuse_routes(reviewed, ctx)
    impls = ctx.hooks.close()
    # what it registered before it failed is held to the same rule
    refuse_decision_hooks(reviewed, ctx, impls, decision_owner)
    scratch = Registry(SPECS)
    refused: HookRegistrationError | None = None
    try:
        scratch.publish(
            _with_automation_observer(
                [registration(ctx, reviewed, rank, impls=impls)],
                0,
                manifest.id == AUTOMATIONS_ID,
            )
        )
    except HookRegistrationError as exc:
        refused = exc
    if refused is not None:
        raise PluginError(
            f"plugin {manifest.id}: its hooks are not valid ({refused})",
            reason="hooks_invalid",
            plugin=manifest.id,
        )
    loader_state.forget(ctx)
    release_modules(folder)
    package = loader_state.builtin_package(manifest.id)
    for name in [n for n in sys.modules if n == package or n.startswith(package + ".")]:
        sys.modules.pop(name, None)  # by name too: nothing of the discarded package stays


def _no_sdk2() -> Sdk2Context:
    raise RuntimeError("an SDK 2 plugin needs the loader's make_context")


def activate(
    prepared: Prepared,
    *,
    services: MutableMapping[str, object],
    db: Database | None = None,
    states: FeatureStateStore | None = None,
) -> None:
    """After the loader migrated, opened and mounted: the dispatcher is put in `services` (this
    module is the only one that names the key) and the event observer is installed."""
    dispatcher = Dispatcher(
        prepared.registry,
        events=[EventDecl(*declared) for declared in event_declarations()],
        ctx_names=SDK2_CTX_NAMES,
    )
    dispatcher.enablement_graph = prepared.graph
    services[HOOKS_SERVICE_KEY] = dispatcher
    if db is not None and states is not None:
        _observe_events(dispatcher, db, states, prepared.graph)


def load(
    *,
    services: MutableMapping[str, object],
    db: Database | None = None,
    states: FeatureStateStore | None = None,
    **prepare_arguments: Any,
) -> None:
    """`prepare` then `activate`, for a start with nothing to migrate (no SDK 2 plugin): the
    loader runs its own migrations between the two when there is one."""
    activate(prepare(**prepare_arguments), services=services, db=db, states=states)
