"""CL-848: the SDK 1 adapter. An existing plugin (`sdk: 1`) says its version, and may say a channel
and what it requires; this wraps that into the metadata every feature of the catalogue carries.
It only reads the manifest: nothing about loading, enablement or installation goes through it.

A plugin whose manifest names no channel is `stable`, and one that requires nothing has no
dependencies, so every plugin installed before CL-848 is `stable`, compatible, dependency-free.

CL-852 (S2): `declarations` writes down what a loaded SDK 1 plugin already contributes (its routes,
timers and undos) for observation. It only READS the context the loader built; nothing a plugin does
changes, and nothing here is ever called."""

from collections.abc import Mapping
from typing import TYPE_CHECKING

from crewhub_loops.contracts.feature_catalogue import FeatureCompatibility, FeatureMeta
from crewhub_loops.contracts.plugins import HOOK_API_VERSION, SDK_VERSION, PluginManifest
from crewhub_loops.domain.feature_inventory import evaluate
from crewhub_loops.hooks.jobs import Job
from crewhub_loops.hooks.registry import Declaration
from crewhub_loops.semver import normalise, satisfies

if TYPE_CHECKING:  # the context pulls in the whole write path; the adapter only reads attributes
    from crewhub_loops.plugins.context import PluginContext


def adapt(manifest: PluginManifest, available: Mapping[str, str]) -> FeatureMeta:
    """`available` maps each feature ID this installation has to its normalised version."""
    hooks = manifest.requires.hooks
    if manifest.sdk == SDK_VERSION:
        # an SDK 1 plugin does not use hooks: one that asks for a range of them cannot be met
        compatible = hooks is None
    else:  # SDK 2 names the range (the loader refuses one that does not); it must hold here
        compatible = hooks is not None and satisfies(HOOK_API_VERSION, hooks)
    return FeatureMeta(
        version=normalise(manifest.version),  # the plugin list keeps the manifest's own string
        channel=manifest.channel,
        compatibility=FeatureCompatibility(sdk=manifest.sdk, hooks=hooks, compatible=compatible),
        dependencies=evaluate(manifest.requires.features, available),
    )


def timer_jobs(ctx: "PluginContext") -> tuple[Job, ...]:
    """The `ctx.every` timers as jobs, for the start-list comparison only (the handler is the
    plugin's own function and is never called through the registry). Named as `declarations`
    names them: `every 60s`, then `every 60s #2`."""
    seen: dict[int, int] = {}
    out: list[Job] = []
    for raw, fn in ctx.timers:
        seconds = int(raw)  # SDK 1 accepted an int subclass (an IntEnum): a plain int here
        seen[seconds] = seen.get(seconds, 0) + 1
        name = f"every {seconds}s" if seen[seconds] == 1 else f"every {seconds}s #{seen[seconds]}"
        out.append(Job(name, seconds, fn))
    return tuple(out)


def declarations(ctx: "PluginContext") -> tuple[Declaration, ...]:
    """The routes (by method and path inside the plugin), the `ctx.every` timers and the
    `ctx.on_unload` undos the plugin registered. A name that repeats gets a counter, so a plugin
    that registers one twice (it works today) is never refused."""
    prefix = ctx.router.prefix
    names: list[tuple[str, str]] = []
    for route in ctx.router.routes:
        path = str(getattr(route, "path", ""))
        local = path[len(prefix) :] if path.startswith(prefix) else path
        for method in sorted(getattr(route, "methods", None) or ()):
            names.append(("route", f"{method} {local or '/'}"))
    names.extend(("job", f"every {seconds}s") for seconds, _ in ctx.timers)
    names.extend(("shutdown", f"undo {n}") for n, _ in enumerate(ctx.undo, 1))
    seen: dict[tuple[str, str], int] = {}
    out: list[Declaration] = []
    for kind, name in names:
        seen[(kind, name)] = seen.get((kind, name), 0) + 1
        count = seen[(kind, name)]
        out.append(Declaration(kind, name if count == 1 else f"{name} #{count}"))
    return tuple(out)
