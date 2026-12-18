"""CL-852 (S2): the SDK 2 half of the plugin loader: the dependency ranks, collecting one plugin's
hook registrations, and publishing the whole registry. The loader (`loader.py`) decides the order:
every SDK 1 plugin loads exactly as before; then, for SDK 2, `register(ctx)` of ALL plugins runs
and the whole set is validated BEFORE any SDK 2 migration; then the migrations; then the publish.

Everything here is observation: the dispatcher built at the end starts in `observe` mode and no
request path calls it."""

from collections.abc import Iterable, Mapping
from types import ModuleType

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.hooks.dispatch import Dispatcher
from crewhub_loops.hooks.errors import HookRegistrationError
from crewhub_loops.hooks.registry import Registration, Registry
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.hook_context import HookContext


def dependency_ranks(requires: Mapping[str, Iterable[str]]) -> dict[str, int]:
    """Depth of each plugin in the `requires.features` graph: 0 when it needs no other plugin of
    `requires`, else one more than the deepest it needs (an ID that is not a key is not a node).
    The one walker of the plugin graph; a cycle stops the start, naming the plugins."""
    ranks: dict[str, int] = {}
    visiting: list[str] = []

    def depth(plugin_id: str) -> int:
        if plugin_id in ranks:
            return ranks[plugin_id]
        if plugin_id in visiting:
            cycle = " -> ".join([*visiting[visiting.index(plugin_id) :], plugin_id])
            raise PluginError(
                f"plugins require each other in a cycle: {cycle}",
                reason="hooks_invalid",
                plugin=plugin_id,
            )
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
    registered."""
    ctx = HookContext(manifest.id)
    try:
        module.register(ctx)
    except PluginError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PluginError(
            f"plugin {manifest.id}: register(ctx) failed ({type(exc).__name__}: {exc})",
            reason="register_failed",
            plugin=manifest.id,
        ) from None
    return Registration(manifest.id, ctx.hooks.close(), rank=rank)


def validate(reg: Registration) -> None:
    """One feature's registration against the hook specs, on a registry of its own: a refusal
    names the plugin."""
    try:
        Registry(SPECS).publish([reg])
    except HookRegistrationError as exc:
        raise PluginError(
            f"plugin {reg.feature_id}: its hooks are not valid ({exc})",
            reason="hooks_invalid",
            plugin=reg.feature_id,
        ) from None


def publish(registrations: Iterable[Registration]) -> Dispatcher:
    """The live registry of the server: every feature's registration, validated whole and
    published at once. The dispatcher around it is in `observe` mode for every hook."""
    registry = Registry(SPECS)
    try:
        registry.publish(registrations)
    except HookRegistrationError as exc:
        raise PluginError(
            f"the plugins' hooks are not valid together ({exc})", reason="hooks_invalid"
        ) from None
    return Dispatcher(registry)
