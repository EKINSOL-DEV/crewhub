"""CL-852 (S2): the SDK 2 half of the plugin loader, behind one call: `load`. The loader
(`loader.py`) has already loaded every SDK 1 plugin exactly as before; `load` then
(1) declares what each of them contributes, for observation;
(2) imports every SDK 2 plugin and runs its `register(ctx)`: no database, nothing migrated yet;
(3) builds and validates the WHOLE registry, once, and publishes exactly that table;
(4) only then runs the SDK 2 migrations, in dependency order.
A refusal in (2) or (3) stops the start before any SDK 2 migration, with one sentence naming the
plugin and the reason word `hooks_invalid`. The dispatcher it returns has every hook in `observe`
mode; nothing in a request path calls it."""

import inspect
import logging
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.hooks.dispatch import Dispatcher
from crewhub_loops.hooks.errors import HookRegistrationError
from crewhub_loops.hooks.registry import Registration, Registry
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.hook_context import HookContext
from crewhub_loops.plugins.sdk1_adapter import declarations

if TYPE_CHECKING:
    from crewhub_loops.plugins.context import PluginContext

log = logging.getLogger(__name__)
HOOKS_SERVICE_KEY = "hooks"  # where the loader keeps the dispatcher in `state.services`


def dependency_ranks(
    requires: Mapping[str, Iterable[str]], refuse_for: Collection[str] | None = None
) -> dict[str, int]:
    """Depth of each plugin in the `requires.features` graph: 0 when it needs no other plugin of
    `requires`, else one more than the deepest it needs (an ID that is not a key is not a node).
    The one walker of the plugin graph. A cycle stops the start, naming the plugins, when it
    touches an ID of `refuse_for` (None: any cycle); a cycle among other IDs only is left as it
    always was (an SDK 1 plugin's `requires` is information), its members counted from 0."""
    ranks: dict[str, int] = {}
    visiting: list[str] = []

    def depth(plugin_id: str) -> int:
        if plugin_id in ranks:
            return ranks[plugin_id]
        if plugin_id in visiting:
            cycle = [*visiting[visiting.index(plugin_id) :], plugin_id]
            if refuse_for is None or any(p in refuse_for for p in cycle):
                raise PluginError(
                    f"plugins require each other in a cycle: {' -> '.join(cycle)}",
                    reason="hooks_invalid",
                    plugin=next(p for p in cycle if refuse_for is None or p in refuse_for),
                )
            return 0
        visiting.append(plugin_id)
        deeper = [depth(r) for r in requires[plugin_id] if r in requires]
        visiting.pop()
        ranks[plugin_id] = 1 + max(deeper) if deeper else 0
        return ranks[plugin_id]

    for plugin_id in sorted(requires):
        depth(plugin_id)
    return ranks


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
    return Registration(manifest.id, impls, rank=rank)


def _declared(plugin_id: str, ctx: "PluginContext", rank: int) -> Registration:
    """What an SDK 1 plugin contributes, for observation only: a failure to read it never stops a
    start that worked before (the plugin is then registered with no declarations)."""
    try:
        return Registration(plugin_id, declared=declarations(ctx), rank=rank)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "plugin %s: its contributions were not recorded (%s)", plugin_id, type(exc).__name__
        )
        return Registration(plugin_id, rank=rank)


def load(
    *,
    manifests: Sequence[PluginManifest],
    sdk1_contexts: Mapping[str, "PluginContext"],
    sdk2: Sequence[tuple[Path, PluginManifest]],
    load_module: Callable[[PluginManifest, Path], ModuleType],
    migrate: Callable[[PluginManifest, Path], None],
) -> Dispatcher:
    """The order is in the module docstring. `manifests` are ALL plugins (the ranks come from the
    whole dependency graph, a path through an SDK 1 plugin included); `sdk1_contexts` the contexts
    of the loaded SDK 1 plugins by ID; `migrate` applies one plugin's own migrations."""
    sdk2_ids = {m.id for _, m in sdk2}
    ids = {m.id for m in manifests}
    ranks = dependency_ranks(
        {m.id: [r for r in m.requires.features if r in ids] for m in manifests}, sdk2_ids
    )
    regs = [_declared(pid, ctx, ranks[pid]) for pid, ctx in sorted(sdk1_contexts.items())]
    ordered = sorted(sdk2, key=lambda fm: (ranks[fm[1].id], fm[1].id))
    for folder, manifest in ordered:
        regs.append(collect(manifest, load_module(manifest, folder), ranks[manifest.id]))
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
    return Dispatcher(registry)
