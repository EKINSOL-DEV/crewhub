"""CL-858 (S3): the `ctx` of an SDK 2 plugin. It is the base context both SDKs share (a guarded
router, the database through the one gate, the helpers and the timers) plus `ctx.hooks`, where the
plugin registers its marked functions. What it does NOT have is SDK 1's: no `ctx.on_unload` (the
hook `on_unload` is the way) and none of the names CL-768 removed.

The plugin registers BEFORE its migrations ran, so the database is shut (the base context's gate)
until the loader has validated the whole registry and migrated the plugin. What the plugin may ask
the core for (commands and host tasks) is taken from its manifest into an immutable snapshot BEFORE
its code runs: `ctx.comment` needs `comment.create` and `ctx.host_task` needs `host_task.ask` and
the task in the snapshot, whatever the manifest object says later."""

import sqlite3
from collections.abc import Callable

import httpx
from fastapi import APIRouter

from crewhub_loops.api.bus import Bus
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.plugins.context import ContextBase
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.reviewed import ReviewedManifest
from crewhub_loops.plugins.window import Window


class HookCollector:
    """`ctx.hooks`: collects the marked functions (`@hookimpl`) of one plugin. Closed when
    `register(ctx)` returns; a later call (from a request or a timer) is refused."""

    def __init__(self, plugin_id: str) -> None:
        self._plugin_id = plugin_id
        self._impls: list[Callable[..., object]] = []
        self._open = True

    def register(self, *impls: Callable[..., object]) -> None:
        if not self._open:
            raise PluginError(
                f"plugin {self._plugin_id}: hooks are registered inside register(ctx), not later",
                reason="hooks_invalid",
                plugin=self._plugin_id,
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
    "ticket",
    "this_machine",
    "timers",
    "twg_installed",
    "user",
    "write",
)


class Sdk2Context(ContextBase):
    """What the plugin sees as `ctx.manifest` is its own deep copy: a change to it changes nothing
    the loader or the context decides with. Those decisions read ONE frozen `ReviewedManifest`,
    taken from the loader's manifest when the context is built, before any plugin code runs; the
    loader publishes and checks the routes from the same object. `ctx.router` is the loader's
    router: the loader refuses a start where it is not the router it built."""

    def __init__(
        self,
        manifest: PluginManifest,
        db: Database,
        bus: Bus,
        router: APIRouter,
        secret: Callable[[str], str | None],
        transport: httpx.BaseTransport | None = None,
        feature_states: FeatureStateStore | None = None,
        window: Callable[[], Window] | None = None,
    ) -> None:
        self._reviewed = ReviewedManifest.of(manifest)
        super().__init__(
            manifest.model_copy(deep=True),
            db,
            bus,
            router,
            secret,
            transport,
            feature_states,
            window,
        )
        self._plugin_id = self._reviewed.id  # decided from the frozen copy
        self.hooks = HookCollector(self._reviewed.id)

    def _set_router(self, router: APIRouter) -> None:
        self._router = router

    @property
    def router(self) -> APIRouter:  # type: ignore[override]
        return self._router

    def _allowed_hosts(self) -> list[str]:
        return list(self._reviewed.hosts)

    def _require(self, command: str) -> None:
        if command not in self._reviewed.commands:
            raise PluginError(
                f"plugin {self._plugin_id}: it does not declare the command {command}"
                " in plugin.json",
                plugin=self._plugin_id,
            )

    def _declared_host_tasks(self) -> tuple[str, ...]:
        return self._reviewed.host_tasks if "host_task.ask" in self._reviewed.commands else ()

    def comment(self, ref: str, *, actor_id: str, text: str) -> sqlite3.Row:
        self._require("comment.create")
        return super().comment(ref, actor_id=actor_id, text=text)
