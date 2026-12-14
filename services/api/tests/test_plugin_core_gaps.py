"""CL-273, in memory: `ctx.on_unload` undos run when the app stops, a plugin route without a project in its path stops the start with one sentence unless
plugin.json declares it installation-wide, and the two bundled plugins (hello, bitbucket) still load."""

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.plugins.errors import PluginError
from test_plugins import ROOT, app_for, make_plugin

SQL = "CREATE TABLE p_demo_notes (project_id TEXT NOT NULL, text TEXT NOT NULL);"


def code(marker: Path, route: str) -> str:
    return f"""
def register(ctx):
    ctx.on_unload(lambda: open({str(marker)!r}, "w").write("undone"))

    @ctx.router.get({route!r})
    def read():
        return {{"ok": True}}
"""


def test_undo_runs_at_stop_a_projectless_route_stops_the_start_unless_declared_and_the_bundled_plugins_load(
    tmp_path: Path,
) -> None:
    marker, plugins = tmp_path / "unloaded", tmp_path / "plugins"
    make_plugin(plugins, "demo", SQL, code(marker, "/projects/{slug}/ok"))
    shutil.copytree(ROOT / "plugins" / "hello", plugins / "hello")
    shutil.copytree(ROOT / "plugins" / "bitbucket", plugins / "bitbucket")
    with TestClient(app_for(tmp_path, plugins)) as client:
        assert (
            client.app.state.chl.services["plugins"].get("bitbucket") is not None
        )  # the bundled ones load
        assert not marker.exists()
    assert marker.read_text() == "undone"  # the app stopped: the undo ran
    open_route = tmp_path / "open"
    make_plugin(open_route / "plugins", "demo", SQL, code(marker, "/status"))
    with (
        pytest.raises(
            PluginError, match=r"plugin demo: the route /status names no project .*installationWide"
        ),
        TestClient(app_for(open_route, open_route / "plugins")),
    ):
        pass
    manifest = open_route / "plugins" / "demo" / "plugin.json"
    manifest.write_text(
        json.dumps({**json.loads(manifest.read_text()), "installationWide": ["/status"]})
    )
    with TestClient(app_for(open_route, open_route / "plugins")) as client:
        assert (
            client.app.state.chl.services["plugins"].get("demo") is not None
        )  # declared: it loads
