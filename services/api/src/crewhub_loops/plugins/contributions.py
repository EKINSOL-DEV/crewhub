"""CL-858 (S2): what a plugin contributes to the registry, read in ONE place for both SDKs.

`registration(ctx, ...)` turns a finished context (the plugin's `register(ctx)` has returned) into
the `Registration` the hook registry publishes: the routes it mounted (`ctx.router`), the timers it
asked for (`ctx.every`, as jobs), and whatever the caller adds (the hook functions and the commands
and host tasks of an SDK 2 plugin; the `ctx.on_unload` undos of an SDK 1 plugin). It only READS the
context; nothing a plugin does changes, and nothing here is ever called by the registry.

A timer is named in ONE place, `timer_jobs` (`every 60s`, then `every 60s #2`), and `routes` is
the inventory of what a plugin mounts (routes are not hooks: `hooks.registry.NOT_HOOKS`)."""

from collections.abc import Callable
from typing import Protocol

from fastapi import APIRouter

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.hooks.jobs import Job
from crewhub_loops.hooks.registry import Declaration, Registration, Route
from crewhub_loops.plugins.reviewed import ReviewedManifest


class Contributor(Protocol):
    """What a context shows after `register(ctx)`: the plugin's router and its timers."""

    @property
    def router(self) -> APIRouter: ...

    timers: list[tuple[int, Callable[[], None]]]


def timer_jobs(ctx: Contributor) -> tuple[Job, ...]:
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


def route_declarations(ctx: Contributor) -> tuple[Route, ...]:
    """The routes the plugin registered, by method and path INSIDE the plugin."""
    prefix = ctx.router.prefix
    out: list[Route] = []
    for route in ctx.router.routes:
        path = str(getattr(route, "path", ""))
        local = path[len(prefix) :] if path.startswith(prefix) else path
        out.extend(
            Route(method, local or "/") for method in sorted(getattr(route, "methods", None) or ())
        )
    return tuple(out)


def registration(
    ctx: Contributor,
    manifest: PluginManifest | ReviewedManifest,
    rank: int,
    *,
    impls: tuple[Callable[..., object], ...] = (),
    declared: tuple[Declaration, ...] = (),
) -> Registration:
    """The one assembly of a plugin's registration, for both SDKs. The feature ID, the commands
    and the host tasks come from the MANIFEST, whole and as tuples, so the lists a plugin was
    reviewed with are exactly the lists it can reach (an SDK 1 plugin declares no capabilities
    to the registry: its host tasks are checked by its own context); routes and jobs are read from
    the context; the hook functions and the SDK 1 undos come from the caller."""
    sdk2 = manifest.sdk != 1
    return Registration(
        manifest.id,
        impls,
        rank=rank,
        declared=declared,
        routes=route_declarations(ctx),
        commands=tuple(manifest.commands) if sdk2 else (),
        host_tasks=tuple(manifest.host_tasks) if sdk2 else (),
        jobs=timer_jobs(ctx),
    )
