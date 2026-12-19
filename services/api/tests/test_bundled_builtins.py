"""CL-859 R1a: the removal record of a bundled built-in, the one rule for an absent package, and the isolation of a bundled built-in whose own register(ctx) fails. In memory."""

import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.auth.deps import current_principal
from crewhub_loops.plugins import bundled
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.loader import discover_plugins
from test_bundled_exemption import inventory, make
from test_hooks_loading import app_for
from test_plugins import ADMIN

MIGRATION = Path(bundled.__file__).parents[1] / "db" / "migrations" / "118_bundled_removals.sql"


class FakeDb:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()


class BrokenDb:
    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[Any]:
        raise sqlite3.OperationalError("no such table: bundled_removals")


def removal(
    conn: sqlite3.Connection, record_id: str, plugin_id: str, revision: int, **more: Any
) -> None:
    row = {
        "id": record_id,
        "plugin_id": plugin_id,
        "removed_by": "u1",
        "removed_at": "t",
        "reason": "why",
        "revision": revision,
        **more,
    }
    conn.execute(
        f"INSERT INTO bundled_removals ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
        tuple(row.values()),
    )


def test_a_removal_is_a_recorded_state_that_cannot_be_replaced_and_absence_is_fatal_without_it():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(MIGRATION.read_text())
    removal(conn, "r1", "release-report", 1)
    assert set(bundled.live_removals(FakeDb(conn))) == {"release-report"}  # type: ignore[arg-type]
    for (
        sql
    ) in (  # a REPLACE on the id, the revision or the LIVE key would silently restore the built-in
        "INSERT OR REPLACE INTO bundled_removals (id, plugin_id, removed_by, removed_at, reason, revision) VALUES ('r1', 'release-report', 'u2', 't', 'x', 9)",
        "INSERT OR REPLACE INTO bundled_removals (id, plugin_id, removed_by, removed_at, reason, revision) VALUES ('r2', 'release-report', 'u2', 't', 'x', 2)",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
    assert (
        conn.execute("SELECT id, revision, restored_at FROM bundled_removals").fetchall()[0][
            "restored_at"
        ]
        is None
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM bundled_removals")
    conn.execute(
        "UPDATE bundled_removals SET restored_by = 'u3', restored_at = 't2' WHERE id = 'r1'"
    )  # a restore, once
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE bundled_removals SET reason = 'again' WHERE id = 'r1'")
    assert bundled.live_removals(FakeDb(conn)) == {}  # type: ignore[arg-type]
    assert bundled.live_removals(BrokenDb()) == {}  # type: ignore[arg-type]  # an unreadable table removes nothing
    with pytest.raises(PluginError) as caught:  # L5: enforced and absent, no record
        bundled.require_present(["hello"], [], {"release-report"})
    assert caught.value.reason == "bundled_missing"
    bundled.require_present(
        ["hello"], ["release-report"], {"release-report"}
    )  # a record: a clean start
    bundled.require_present(["hello"], [], set())  # nothing enforced yet


def test_a_removed_package_is_not_read_and_a_bundled_plugin_failing_in_register_is_unavailable(
    tmp_path, monkeypatch
):
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    broken = program / "release-report"
    broken.mkdir(parents=True)
    (broken / "plugin.json").write_text("{not json")
    assert (
        discover_plugins(program, {"release-report"}) == []
    )  # removed on purpose: its folder is not read
    with pytest.raises(PluginError):
        discover_plugins(program)  # present and broken, no record: stops the start
    shutil.rmtree(broken)
    make(program, "release-report")
    (program / "release-report" / "plugin.py").write_text(
        "def register(ctx):\n    raise ValueError('own failure')\n"
    )
    inventory(program, {"release-report": str(bundled.package_sha256(program / "release-report"))})
    app = app_for(tmp_path, program)
    with TestClient(app):
        registry = app.state.chl.services["plugins"]
        assert [(b.id, b.state, b.reason) for b in registry.builtins] == [
            ("release-report", "unavailable", "register_failed")
        ]
        assert (
            registry.get("release-report") is None
        )  # discarded whole: it is not installed, mounted or ranked


def test_a_discarded_bundled_builtin_is_never_silent(tmp_path, monkeypatch, caplog):
    """The log says it (an ERROR line with the id and the loader's fixed word, nothing the plugin
    wrote) and GET /api/plugins lists it as unavailable with that word."""
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    make(program, "release-report")
    (program / "release-report" / "plugin.py").write_text(
        "def register(ctx):\n    raise ValueError('SECRET-PLUGIN-TEXT')\n"
    )
    inventory(program, {"release-report": str(bundled.package_sha256(program / "release-report"))})
    app = app_for(tmp_path, program)
    with caplog.at_level("ERROR"), TestClient(app, base_url="http://localhost") as client:
        app.dependency_overrides[current_principal] = lambda: ADMIN
        response = client.get("/api/plugins")
        listed = response.json()
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert errors == ["plugins: bundled built-in release-report discarded: register_failed"]
    assert response.status_code == 200, listed
    assert listed["builtins"] == [
        {
            "id": "release-report",
            "state": "unavailable",
            "reason": "register_failed",
            "removedBy": "",
            "removedAt": "",
        }
    ]
    assert "SECRET-PLUGIN-TEXT" not in str(listed)
