"""CL-852 (S2): the `ctx` of an SDK 2 plugin. It has an id and a way to register hooks, and nothing
else: no database, no router, no connection. Registration happens in `register(ctx)`, which the
loader runs before any SDK 2 migration; what it collects is validated together with every other
plugin's before anything is published."""

from collections.abc import Callable

from crewhub_loops.plugins.errors import PluginError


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


class HookContext:
    def __init__(self, plugin_id: str) -> None:
        self.id = plugin_id
        self.hooks = HookCollector(plugin_id)
