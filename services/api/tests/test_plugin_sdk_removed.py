"""Single-machine discovery and the retired project host field on SDK 2."""

import logging
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.bus import Bus
from crewhub_loops.auth.deps import current_principal
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.hosts import FOLDERS_ONLY_LABEL
from crewhub_loops.plugins.context import REMOVED_SENTENCE, ThisMachine
from crewhub_loops.settings import Settings
from roles_stand import roles_off
from sdk2_context import opened_sdk2_context
from test_plugins import ADMIN, A, app_for, make_plugin, switch
from world_db import migrated

TABLE = "CREATE TABLE p_old_choice (host_id TEXT);"

# a plugin written against the older SDK: each route calls ONE name that was removed
OLD_PLUGIN = """
def register(ctx):
    @ctx.router.get("/projects/{slug}/old/{name}")
    def old(slug: str, name: str):
        return {"value": [p.folders_host_id for p in ctx.enabled_projects(5)]}
"""

REMOVED = {"folders_host_id": "EnabledProject.folders_host_id"}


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
        roles_off(app.state.chl.db)  # a plugin of somebody else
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


def test_removed_machine_methods_are_absent_from_sdk_two() -> None:
    from crewhub_loops.plugins.hook_context import Sdk2Context

    for name in ("machine_label", "usable_machine", "usable_machines", "usable_machine_from"):
        assert not hasattr(Sdk2Context, name)


def test_this_machine_is_never_the_folders_only_key_and_none_without_a_local_host() -> None:
    db = Database(":memory:")
    migrated(db)
    manifest = PluginManifest.model_validate(
        {"id": "old", "version": "0.1.0", "title": "Old", "sdk": 2}
    )
    ctx = opened_sdk2_context(manifest, db, Bus())
    keys = HostKeys(db)
    assert ctx.this_machine() is None, "no computer enrolled yet"
    folders, _, _ = keys.enroll(FOLDERS_ONLY_LABEL, host_key_digest("chh_" + "F" * 43), local=True)
    assert ctx.this_machine() is None, "the container road's local key only reports folders"
    with db.write() as conn:  # the flip: the hand-enrolled computer becomes the local host
        conn.execute("UPDATE hosts SET is_local = 0 WHERE id = ?", (folders,))
    mac, _, _ = keys.enroll("mac", host_key_digest("chh_" + "M" * 43), local=True)
    assert ctx.this_machine() == ThisMachine(id=mac, twg_installed=None)
