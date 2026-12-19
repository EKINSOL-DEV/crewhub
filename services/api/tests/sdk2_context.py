"""A test helper: an SDK 2 context as the loader leaves it (CL-858). The one place a test plays the
loader's window sequence (built, registered with nothing registered, opened), so a test does not
copy it and a later state of the window changes one helper, like `hook_load` in the server."""

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.plugins import loader_state
from crewhub_loops.plugins.hook_context import Sdk2Context


def opened_sdk2_context(
    manifest: PluginManifest,
    db: Any,
    bus: Any,
    secret: Callable[[str], str | None] = lambda _name: None,
) -> Sdk2Context:
    ctx = Sdk2Context(manifest, db, bus, APIRouter(), secret)
    control = loader_state.of(ctx).control
    with control.register():
        pass
    control.open()
    return ctx
