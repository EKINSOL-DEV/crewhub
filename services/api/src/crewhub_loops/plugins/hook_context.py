"""The SDK 2 context adds hook registration to the guarded router, database gate and timers.

The plugin registers BEFORE its migrations ran, so the database is shut (the base context's gate)
until the loader has validated the whole registry and migrated the plugin. What the plugin may ask
the core for (commands and host tasks) is taken from its manifest into an immutable snapshot BEFORE
its code runs: `ctx.comment` needs `comment.create` and `ctx.host_task` needs `host_task.ask` and
the task in the snapshot, whatever the manifest object says later."""

import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING

import httpx
from fastapi import APIRouter

from crewhub_loops.api.bus import Bus
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.plugins import loader_state
from crewhub_loops.plugins.briefs import Briefs
from crewhub_loops.plugins.context import ContextBase, core_refusal
from crewhub_loops.plugins.errors import PluginError

if TYPE_CHECKING:
    from crewhub_loops.domain.plugin_permissions import Change, Checks


class HookCollector:
    """`ctx.hooks`: collects the marked functions (`@hookimpl`) of one plugin. Closed when
    `register(ctx)` returns; a later call (from a request or a timer) is refused."""

    def __init__(
        self,
        plugin_id: str,
        refuse: Callable[[str], PluginError] = lambda m: PluginError(m),
        guards: frozenset[str] = frozenset(),
    ) -> None:
        self._plugin_id = plugin_id
        self._refuse = refuse  # core's refusal, noted on the context's window (CL-859 R1a)
        self._impls: list[Callable[..., object]] = []
        self._open = True
        self._declared = guards
        self._checks: dict[tuple[str, str], Callable[[Change], bool]] = {}

    def guard(self, name: str, check: Callable[["Change"], bool]) -> None:
        """Register one declared decision during the same window as the other hooks."""
        key = (self._plugin_id, name)
        if (
            not self._open
            or name not in self._declared
            or key in self._checks
            or not callable(check)
            or inspect.iscoroutinefunction(check)
            or inspect.isgeneratorfunction(check)
            or inspect.isasyncgenfunction(check)
        ):
            raise self._refuse(f"plugin {self._plugin_id}: invalid permission guard registration")
        self._checks[key] = check

    def checks(self) -> "Checks":
        if self._open:
            raise self._refuse(f"plugin {self._plugin_id}: registration is still open")
        return dict(self._checks)

    def register(self, *impls: Callable[..., object]) -> None:
        if not self._open:
            raise self._refuse(
                f"plugin {self._plugin_id}: hooks are registered inside register(ctx), not later"
            )
        self._impls.extend(impls)

    def close(self) -> tuple[Callable[..., object], ...]:
        self._open = False
        return tuple(self._impls)


# The closed list of the names an SDK 2 plugin can use on `ctx` (a test holds it equal to the
# public names of the class, and `describe_api` lists it): adding a name to the base context is a
# deliberate change of the hook API, not an accident of inheritance.
SDK2_CTX_NAMES: tuple[str, ...] = (
    "active_project",
    "briefs",
    "comment",
    "enabled_by",
    "enabled_projects",
    "every",
    "first_repo",
    "hooks",
    "host_task",
    "host_task_result",
    "http",
    "id",
    "manifest",
    "now",
    "person",
    "project",
    "read",
    "router",
    "secret",
    "settings",
    "ticket",
    "this_machine",
    "timers",
    "twg_installed",
    "user",
    "write",
)


class Sdk2Context(ContextBase):
    """What the plugin sees as `ctx.manifest` is its own deep copy: a change to it changes nothing
    anything decides with. Every decision reads the loader's table (`loader_state`): the frozen
    reviewed manifest, the router the loader built, the window. `ctx.comment` and `ctx.host_task`
    check the frozen copy in the base class."""

    def __init__(
        self,
        manifest: PluginManifest,
        db: Database,
        bus: Bus,
        router: APIRouter,
        secret: Callable[[str], str | None],
        transport: httpx.BaseTransport | None = None,
        feature_states: FeatureStateStore | None = None,
        may_use: Callable[[str], bool] = lambda _: False,
        timer_tasks: frozenset[str] = frozenset(),
    ) -> None:
        super().__init__(
            manifest.model_copy(deep=True),
            db,
            bus,
            router,
            secret,
            transport,
            feature_states,
            may_use,
            timer_tasks,
        )
        access = loader_state.of(self).reviewed.access
        self.briefs = Briefs(db, manifest.id, manifest.channel, may_use)
        self.hooks = HookCollector(
            manifest.id,
            lambda message: core_refusal(loader_state.of(self), message, "hooks_invalid"),
            access.guards if access is not None else frozenset(),
        )
