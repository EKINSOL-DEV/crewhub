"""Read the registered hooks, routes, jobs and reviewed capabilities of a plugin.

A timer is named in ONE place, `timer_jobs` (`every 60s`, then `every 60s #2`), and `routes` is
the inventory of what a plugin mounts (routes are not hooks: `hooks.registry.NOT_HOOKS`)."""

from collections.abc import Callable
from typing import Protocol

from fastapi import APIRouter

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.hooks.jobs import Job
from crewhub_loops.hooks.registry import Registration, Route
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
        seconds = int(raw)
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
) -> Registration:
    """Commands and host tasks come from the reviewed manifest, routes and jobs from ctx."""
    return Registration(
        manifest.id,
        impls,
        rank=rank,
        routes=route_declarations(ctx),
        commands=tuple(manifest.commands),
        host_tasks=tuple(manifest.host_tasks),
        jobs=timer_jobs(ctx),
    )
