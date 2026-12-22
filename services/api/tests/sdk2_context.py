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


def seed_secret_owner(state: Any, plugin_id: str = "vault", name: str = "token") -> None:
    """Retained secret inventory for core API tests. No plugin code is loaded or granted access."""
    from pathlib import Path

    from crewhub_loops.plugins.loader import Installed

    manifest = PluginManifest(id=plugin_id, version="0.1.0", title=plugin_id, sdk=2, secrets=[name])
    reader = state.services["plugin_secrets"].reader_for(plugin_id, [name])
    context = opened_sdk2_context(manifest, state.db, state.bus, reader)
    state.services["plugins"].installed[plugin_id] = Installed(manifest, Path("."), context=context)
