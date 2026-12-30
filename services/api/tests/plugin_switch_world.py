"""Existing plugin switches in a project database fixture, without any permission request."""

from pathlib import Path

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from crewhub_loops.settings import Settings


def switch_app(db: Database) -> AppState:
    items = {
        name: Installed(PluginManifest(id=name, title=name, version="1.0.0", sdk=2), Path())
        for name in ("hello", "other")
    }
    app = AppState(Settings.model_construct(owner_user_id="ada"), db, Bus())
    app.services["plugins"] = PluginRegistry(items)
    return app
