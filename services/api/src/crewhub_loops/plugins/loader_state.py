"""CL-858 (S3): the ONE table of what the loader decides with, per plugin context.

Everything authoritative about a context lives here, keyed by the context object, and not on the
context: the window state and the control that moves it, the frozen reviewed manifest, the router
the loader built, the plugin id, the secret reader. The context decides nothing by itself: every
decision (the database gate, table ownership, `ctx.http` hosts, `ctx.comment`, `ctx.host_task`, the
published registry, the route check) asks this table. Replacing an attribute of a context
therefore changes no decision.

The limit, said plainly: a plugin runs in the server's process, so code that deliberately imports
this module can change anything. The model holds against honest mistakes; the review (and later the
signature) keeps hostile code out. A scan refuses `ctx._...` and an import of this module in
plugin code."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from weakref import WeakKeyDictionary

from fastapi import APIRouter

from crewhub_loops.plugins.reviewed import ReviewedManifest
from crewhub_loops.plugins.window import WindowControl


@dataclass(frozen=True)
class State:
    plugin_id: str
    reviewed: ReviewedManifest
    router: APIRouter
    secret: Callable[[str], str | None]
    control: WindowControl
    # is this plugin on in that project, now (CL-854)
    may_use: Callable[[str], bool] = lambda _: False
    # what its timer may ask this computer without a click: `bundled.timer_tasks`, else nothing
    timer_tasks: frozenset[str] = frozenset()


_TABLE: "WeakKeyDictionary[object, State]" = WeakKeyDictionary()


def register(ctx: object, state: State) -> None:
    """Once, from the context's own constructor."""
    if ctx in _TABLE:
        raise RuntimeError("a context is registered once")
    _TABLE[ctx] = state


def no_timer_tasks(ctx: object) -> None:
    """Its package changed during the start: its timer asks nothing. Only ever taken away."""
    _TABLE[ctx] = replace(_TABLE[ctx], timer_tasks=frozenset())


def forget(ctx: object) -> None:
    """Release a context the loader discarded: its entry (the router and the secret reader it holds
    would keep the whole context alive through a route handler that closes over it)."""
    _TABLE.pop(ctx, None)


def module_name(plugin_id: str) -> str:
    """The name a plugin's module is imported under (and removed from `sys.modules` by)."""
    return f"crewhub_plugin_{plugin_id.replace('-', '_')}"


def builtin_package(plugin_id: str) -> str:
    """The unique package name a genuine bundled built-in is imported as (CL-859 R1a): its folder is
    never on `sys.path`, so its siblings are reachable only as relative imports inside it."""
    return f"crewhub_builtin_{plugin_id.replace('-', '_')}"


def of(ctx: object) -> State:
    return _TABLE[ctx]
