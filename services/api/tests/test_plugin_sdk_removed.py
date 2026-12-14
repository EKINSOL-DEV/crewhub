"""CL-768 slice 4: what a plugin made for the older SDK meets when it calls a name that was removed (crewhub runs on one computer). In memory, a plugin
folder built here (`test_plugins.make_plugin`) on the real app: in a route, each removed call is a 409 `conflict` with the sentence and the removed name,
never a 500, and ONE warning names the plugin and the call (rows 6a-6e); in `register(ctx)` the start stops with `sdk_removed` and the plugin named (6f).
`ctx.this_machine()` is None for the folders-only local key and for no local host, and the hand-enrolled local computer otherwise (6g)."""

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.bus import Bus
from crewhub_loops.auth.deps import current_principal
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain.hosts import FOLDERS_ONLY_LABEL
from crewhub_loops.plugins.context import REMOVED_SENTENCE, PluginContext, ThisMachine
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.settings import Settings
from test_plugins import ADMIN, A, app_for, make_plugin, switch

TABLE = "CREATE TABLE p_old_choice (host_id TEXT);"

# a plugin written against the older SDK: each route calls ONE name that was removed
OLD_PLUGIN = """
def register(ctx):
    calls = {
        "usable_machine": lambda: ctx.usable_machine("hs_000000000000"),
        "usable_machines": lambda: ctx.usable_machines(),
        "usable_machine_from": lambda: ctx.usable_machine_from("p_old_choice", "host_id"),
        "machine_label": lambda: ctx.machine_label("hs_000000000000"),
        "folders_host_id": lambda: [p.folders_host_id for p in ctx.enabled_projects(5)],
    }

    @ctx.router.get("/projects/{slug}/old/{name}")
    def old(slug: str, name: str):
        return {"value": calls[name]()}
"""

REMOVED = {
    "usable_machine": "ctx.usable_machine",  # 6a
    "usable_machines": "ctx.usable_machines",  # 6b
    "usable_machine_from": "ctx.usable_machine_from",  # 6c
    "machine_label": "ctx.machine_label",  # 6d
    "folders_host_id": "EnabledProject.folders_host_id",  # 6e
}


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    tmp_path = tmp_path_factory.mktemp("sdk-removed")
    plugins = tmp_path / "plugins"
    make_plugin(plugins, "old", TABLE, OLD_PLUGIN)
    app = app_for(tmp_path, plugins)
    with (
        record_in_memory_for_module_app(),
        TestClient(
            app, base_url="http://localhost", headers={"origin": Settings().public_url}
        ) as c,
    ):
        app.dependency_overrides[current_principal] = lambda: ADMIN
        switch(c, A, "old", True)  # on for the project, so `enabled_projects` has a row to read
        yield c


@pytest.mark.parametrize("call", list(REMOVED))
def test_a_removed_call_in_a_route_is_a_409_with_the_sentence_and_one_warning(
    client: TestClient, call: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.plugins.context"):
        got = client.get(f"/api/plugins/old/projects/{A}/old/{call}")
        again = client.get(f"/api/plugins/old/projects/{A}/old/{call}")
    assert got.status_code == again.status_code == 409, got.text
    assert got.json()["error"] == {
        "code": "conflict",
        "message": REMOVED_SENTENCE,
        "detail": {"plugin": "old", "removed": REMOVED[call]},
    }
    warned = [r.getMessage() for r in caplog.records if r.name == "crewhub_loops.plugins.context"]
    assert warned == [
        f"plugin old: {REMOVED[call]} was removed in CL-768 (crewhub runs on one computer):"
        " use ctx.this_machine()"
    ], "one warning per plugin and name, not one per call"


def test_a_removed_call_in_register_stops_the_start_with_sdk_removed_naming_the_plugin(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    plugins = tmp_path / "plugins"
    make_plugin(
        plugins, "old", TABLE, "def register(ctx):\n    ctx.machine_label('hs_000000000000')\n"
    )
    with caplog.at_level(logging.ERROR, logger="crewhub_loops.plugins.loader"):
        with pytest.raises(PluginError, match=REMOVED_SENTENCE) as stopped:
            with TestClient(app_for(tmp_path, plugins)):
                pass
    assert (stopped.value.reason, stopped.value.plugin) == ("sdk_removed", "old")
    assert "plugin old: sdk_removed (PluginError)" in [r.getMessage() for r in caplog.records]


def test_this_machine_is_never_the_folders_only_key_and_none_without_a_local_host() -> None:
    db = Database(":memory:")
    migrate(db.conn)
    manifest = PluginManifest.model_validate(
        {"id": "old", "version": "0.1.0", "title": "Old", "sdk": 1}
    )
    ctx = PluginContext(manifest, db, Bus(), APIRouter(), lambda _name: None)
    keys = HostKeys(db)
    assert ctx.this_machine() is None, "no computer enrolled yet"
    folders, _, _ = keys.enroll(FOLDERS_ONLY_LABEL, host_key_digest("chh_" + "F" * 43), local=True)
    assert ctx.this_machine() is None, "the container road's local key only reports folders"
    with db.write() as conn:  # the flip: the hand-enrolled computer becomes the local host
        conn.execute("UPDATE hosts SET is_local = 0 WHERE id = ?", (folders,))
    mac, _, _ = keys.enroll("mac", host_key_digest("chh_" + "M" * 43), local=True)
    assert ctx.this_machine() == ThisMachine(id=mac, twg_installed=None)
