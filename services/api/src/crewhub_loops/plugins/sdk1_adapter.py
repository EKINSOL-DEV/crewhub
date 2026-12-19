"""CL-852: the SDK 1 adapter, and ONLY what step 13 deletes with it: it writes down the one thing a
loaded SDK 1 plugin contributes that an SDK 2 plugin has another way to say: its `ctx.on_unload`
undos, for observation. It only READS the context the loader built; nothing a plugin does changes,
and nothing here is ever called by the registry. (The routes and the timers of every plugin are
read by `plugins/contributions.py`, for both SDKs. The catalogue metadata of a manifest, which
lives on, is `domain/feature_catalogue.manifest_meta`.)"""

from typing import TYPE_CHECKING

from crewhub_loops.hooks.registry import Declaration

if TYPE_CHECKING:  # the context pulls in the whole write path; the adapter only reads attributes
    from crewhub_loops.plugins.context import PluginContext


def undo_declarations(ctx: "PluginContext") -> tuple[Declaration, ...]:
    """The `ctx.on_unload` undos the plugin registered, as `undo 1`, `undo 2`..."""
    return tuple(Declaration("on_unload", f"undo {n}") for n, _ in enumerate(ctx.undo, 1))
