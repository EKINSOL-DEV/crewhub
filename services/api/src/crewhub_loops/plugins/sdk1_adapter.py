"""CL-852: the SDK 1 adapter, and ONLY what step 13 deletes with it: it writes down what a loaded
SDK 1 plugin already contributes (its routes, its `ctx.every` timers as jobs, its `ctx.on_unload`
undos) for observation. It only READS the context the loader built; nothing a plugin does
changes, and nothing here is ever called by the registry. (The catalogue metadata of a manifest,
which lives on, is `domain/feature_catalogue.manifest_meta`.)

A timer is named in ONE place, `timer_jobs` (`every 60s`, then `every 60s #2`): `declarations`
does not repeat it, and `describe_installed()` lists timers from the registry's job table."""

from typing import TYPE_CHECKING

from crewhub_loops.hooks.jobs import Job
from crewhub_loops.hooks.registry import Declaration

if TYPE_CHECKING:  # the context pulls in the whole write path; the adapter only reads attributes
    from crewhub_loops.plugins.context import PluginContext


def timer_jobs(ctx: "PluginContext") -> tuple[Job, ...]:
    """The `ctx.every` timers as jobs, for the start-list comparison only (the handler is the
    plugin's own function and is never called through the registry). The ONE place a timer is
    named: `every 60s`, then `every 60s #2`."""
    seen: dict[int, int] = {}
    out: list[Job] = []
    for raw, fn in ctx.timers:
        seconds = int(raw)  # SDK 1 accepted an int subclass (an IntEnum): a plain int here
        seen[seconds] = seen.get(seconds, 0) + 1
        name = f"every {seconds}s" if seen[seconds] == 1 else f"every {seconds}s #{seen[seconds]}"
        out.append(Job(name, seconds, fn))
    return tuple(out)


def declarations(ctx: "PluginContext") -> tuple[Declaration, ...]:
    """The routes (by method and path inside the plugin) and the `ctx.on_unload` undos the
    plugin registered (the timers are `timer_jobs`). A name that repeats gets a counter, so a plugin
    that registers one twice (it works today) is never refused."""
    prefix = ctx.router.prefix
    names: list[tuple[str, str]] = []
    for route in ctx.router.routes:
        path = str(getattr(route, "path", ""))
        local = path[len(prefix) :] if path.startswith(prefix) else path
        for method in sorted(getattr(route, "methods", None) or ()):
            names.append(("route", f"{method} {local or '/'}"))
    names.extend(("on_unload", f"undo {n}") for n, _ in enumerate(ctx.undo, 1))
    seen: dict[tuple[str, str], int] = {}
    out: list[Declaration] = []
    for kind, name in names:
        seen[(kind, name)] = seen.get((kind, name), 0) + 1
        count = seen[(kind, name)]
        out.append(Declaration(kind, name if count == 1 else f"{name} #{count}"))
    return tuple(out)
