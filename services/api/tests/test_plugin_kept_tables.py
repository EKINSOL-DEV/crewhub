"""CL-879: a removed plugin keeps its tables and its `plugin_schema` row. A later plugin whose table prefix overlaps a RECORDED id
(`demo` against the kept `p_demo_other_notes`) would own them: the start is refused before anything migrates. A plugin re-added
under its own id keeps working. In memory: two loads against one database, and a plugin's transaction that SQLite rolled back
itself stays refused even when the plugin opens a second `ctx.write()` inside the block."""

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, install_error_handlers
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.plugins.context import NestedWriteError
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.loader import setup_plugins
from crewhub_loops.settings import Settings
from sdk2_context import opened_sdk2_context
from world_db import migrated


def _plugin(directory: Path, plugin_id: str, register: str = "pass") -> None:
    folder = directory / plugin_id
    (folder / "migrations").mkdir(parents=True)
    manifest = {
        "id": plugin_id,
        "version": "0.1.0",
        "title": plugin_id,
        "sdk": 2,
        "requires": {"hooks": ">=2.0.0 <3.0.0"},
    }
    (folder / "plugin.json").write_text(json.dumps(manifest))
    (folder / "plugin.py").write_text(f"def register(ctx):\n    {register}\n")
    table = f"p_{plugin_id.replace('-', '_')}_notes"
    (folder / "migrations" / "001_init.sql").write_text(f"CREATE TABLE {table} (id TEXT);")


def _load(tmp_path: Path, db: Database, folder: str) -> None:
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        plugins_dir=tmp_path / folder,
        watchdog_mode="off",
    )
    setup_plugins(
        FastAPI(docs_url=None, redoc_url=None, openapi_url=None),
        AppState(settings=settings, db=db, bus=Bus()),
    )


@pytest.mark.parametrize(("kept", "new"), [("demo-other", "demo"), ("demo", "demo-other")])
def test_a_plugin_whose_prefix_overlaps_a_kept_one_is_refused_before_it_migrates(
    tmp_path: Path, kept: str, new: str
) -> None:
    db = Database(":memory:")
    migrated(db)
    _plugin(tmp_path / "first", kept)
    _load(tmp_path, db, "first")  # the first is installed, then removed: its table and its row stay
    _plugin(tmp_path / "second", new)
    ran = tmp_path / "earlier_registered"
    _plugin(
        tmp_path / "second", "aaa", f"open({str(ran)!r}, 'w').close()"
    )  # sorts before the new one
    with pytest.raises(PluginError, match=f"{new}.*{kept}|{kept}.*{new}") as refused:
        _load(tmp_path, db, "second")
    assert refused.value.reason == "prefix_overlap" and refused.value.plugin == new
    assert not ran.exists()  # the earlier plugin was not registered either
    names = {r[0] for r in db.query("SELECT name FROM sqlite_master")}
    kept_table, new_table = (f"p_{n.replace('-', '_')}_notes" for n in (kept, new))
    assert kept_table in names and new_table not in names  # nothing of the new plugin migrated
    assert [r[0] for r in db.query("SELECT plugin_id FROM plugin_schema")] == [kept]
    assert "p_aaa_notes" not in names  # nor the earlier plugin
    _load(tmp_path, db, "first")  # added back under its own id: its kept tables are its own
    _plugin(
        tmp_path / "third", f"{kept}s"
    )  # a NEAR id (`demos`) does not overlap: `p_demos_` is not `p_demo_`
    _load(tmp_path, db, "third")


def test_a_transaction_sqlite_ended_stays_refused_when_a_second_write_opens_inside(
    tmp_path: Path,
) -> None:
    db = Database(":memory:")
    migrated(db)
    with db.write() as w:
        w.execute("CREATE TABLE p_mine_notes (id INTEGER PRIMARY KEY, text TEXT)")
    with db.write() as w:
        w.execute("INSERT INTO p_mine_notes VALUES (1, 'a')")
    manifest = PluginManifest.model_validate(
        {
            "id": "mine",
            "version": "1.0.0",
            "title": "Mine",
            "sdk": 2,
            "requires": {"hooks": ">=2.0.0 <3.0.0"},
        }
    )
    ctx = opened_sdk2_context(manifest, db, None, lambda name: "s")
    # SQLite ends the first transaction itself (the `INSERT OR ROLLBACK` below). ANOTHER plugin's block opened
    # inside is refused before BEGIN (CL-885: one write block per Database on a thread, whatever SQLite's state;
    # it used to commit on its own), so nothing of it is written; the first block's own commit finds no transaction
    with db.write() as w:
        w.execute("CREATE TABLE p_other_notes (id INTEGER PRIMARY KEY, text TEXT)")
    other_manifest = PluginManifest.model_validate(
        {
            "id": "other",
            "version": "1.0.0",
            "title": "Other",
            "sdk": 2,
            "requires": {"hooks": ">=2.0.0 <3.0.0"},
        }
    )
    other = opened_sdk2_context(other_manifest, db, None, lambda name: "s")
    with pytest.raises(sqlite3.OperationalError, match="no transaction"), ctx.write() as old:
        with pytest.raises(sqlite3.IntegrityError):  # SQLite rolls the transaction back itself
            old.execute("INSERT OR ROLLBACK INTO p_mine_notes (id, text) VALUES (1, 'dup')")
        with pytest.raises(NestedWriteError) as refused, other.write() as newer:
            newer.execute("INSERT INTO p_other_notes (id, text) VALUES (2, 'new')")
        assert refused.value.status == 409
        with pytest.raises(PluginError, match="ended by SQLite"):
            old.execute("INSERT INTO p_mine_notes (id, text) VALUES (3, 'late')")
    assert [r[0] for r in db.query("SELECT id FROM p_mine_notes ORDER BY id")] == [1]
    assert [r[0] for r in db.query("SELECT id FROM p_other_notes")] == []


def test_a_handle_sqlite_ended_stays_unusable_while_a_new_transaction_is_open() -> None:
    # CL-879's own check, kept apart (CL-885 refuses a second write BLOCK before BEGIN, so that road no longer opens
    # a new transaction): a raw transaction opened on the connection after SQLite ended the block's does not make
    # the old handle usable again, although `in_transaction` is true.
    db = Database(":memory:")
    migrated(db)
    with db.write() as w:
        w.execute("CREATE TABLE p_mine_notes (id INTEGER PRIMARY KEY, text TEXT)")
    with db.write() as w:
        w.execute("INSERT INTO p_mine_notes VALUES (1, 'a')")
    manifest = PluginManifest.model_validate(
        {
            "id": "mine",
            "version": "1.0.0",
            "title": "Mine",
            "sdk": 2,
            "requires": {"hooks": ">=2.0.0 <3.0.0"},
        }
    )
    ctx = opened_sdk2_context(manifest, db, None, lambda name: "s")
    with pytest.raises(sqlite3.OperationalError, match="no transaction"), ctx.write() as old:
        with pytest.raises(sqlite3.IntegrityError):  # SQLite rolls the transaction back itself
            old.execute("INSERT OR ROLLBACK INTO p_mine_notes (id, text) VALUES (1, 'dup')")
        with db.exclusive("test: a raw transaction of its own, as the case needs") as raw:
            raw.execute("BEGIN")  # a fresh transaction on the same connection
            assert raw.in_transaction
            with pytest.raises(PluginError, match="ended by SQLite"):
                old.execute("INSERT INTO p_mine_notes (id, text) VALUES (3, 'late')")
            raw.execute("ROLLBACK")
    assert [r[0] for r in db.query("SELECT id FROM p_mine_notes ORDER BY id")] == [1]


def test_a_ctx_write_inside_another_is_refused_at_once_and_nothing_else_changes() -> None:
    db = Database(":memory:")
    migrated(db)
    with db.write() as w:
        w.execute("CREATE TABLE p_mine_notes (id INTEGER PRIMARY KEY, text TEXT)")
    manifest = PluginManifest.model_validate(
        {
            "id": "mine",
            "version": "1.0.0",
            "title": "Mine",
            "sdk": 2,
            "requires": {"hooks": ">=2.0.0 <3.0.0"},
        }
    )
    ctx = opened_sdk2_context(manifest, db, None, lambda name: "s")
    with ctx.write() as outer:
        outer.execute("INSERT INTO p_mine_notes (id, text) VALUES (1, 'outer')")
        with pytest.raises(PluginError, match="inside another ctx.write") as refused:
            with ctx.write() as inner:  # refused before it begins: nothing is written
                inner.execute("INSERT INTO p_mine_notes (id, text) VALUES (2, 'inner')")
        assert isinstance(refused.value, ApiError) and refused.value.status == 409
        app = FastAPI()
        install_error_handlers(app)  # a route that lets it out answers 409 with the sentence

        @app.get("/nested")
        def nested() -> None:
            raise refused.value

        answer = TestClient(app, raise_server_exceptions=False).get("/nested")
        assert answer.status_code == 409 and "inside another ctx.write" in answer.text
        assert (
            ctx.read.query_one("SELECT text FROM p_mine_notes WHERE id = 1") is not None
        )  # a read inside
        outer.execute(
            "INSERT INTO p_mine_notes (id, text) VALUES (3, 'outer again')"
        )  # still its own
    with ctx.write() as later:  # a sequential block works
        later.execute("INSERT INTO p_mine_notes (id, text) VALUES (4, 'later')")
    assert [r[0] for r in db.query("SELECT id FROM p_mine_notes ORDER BY id")] == [1, 3, 4]


def test_a_same_plugin_block_after_sqlite_ended_the_first_is_refused_and_writes_nothing() -> None:
    # the original CL-880 failure: the plugin catches `INSERT OR ROLLBACK` (SQLite ended the transaction, so the
    # connection is NOT in one), then opens another block of the SAME plugin and lets the refusal out of the outer block
    db = Database(":memory:")
    migrated(db)
    with db.write() as w:
        w.execute("CREATE TABLE p_mine_notes (id INTEGER PRIMARY KEY, text TEXT)")
    with db.write() as w:
        w.execute("INSERT INTO p_mine_notes VALUES (1, 'a')")
    manifest = PluginManifest.model_validate(
        {
            "id": "mine",
            "version": "1.0.0",
            "title": "Mine",
            "sdk": 2,
            "requires": {"hooks": ">=2.0.0 <3.0.0"},
        }
    )
    ctx = opened_sdk2_context(manifest, db, None, lambda name: "s")
    with pytest.raises(PluginError, match="inside another ctx.write") as refused:
        with ctx.write() as outer:
            with pytest.raises(sqlite3.IntegrityError):
                outer.execute("INSERT OR ROLLBACK INTO p_mine_notes (id, text) VALUES (1, 'dup')")
            with db.exclusive("test: is a transaction still open") as raw:
                assert (
                    not raw.in_transaction
                )  # SQLite ended it: a check on in_transaction alone would let the next in
            with ctx.write() as inner:
                inner.execute("INSERT INTO p_mine_notes (id, text) VALUES (2, 'inner')")
    assert (
        isinstance(refused.value, ApiError) and refused.value.status == 409
    )  # what escaped is the 409
    assert [r[0] for r in db.query("SELECT id FROM p_mine_notes ORDER BY id")] == [1]
    with db.exclusive("test: is a transaction left open") as raw:
        assert not raw.in_transaction
    with ctx.write() as later:  # the plugin's next block works
        later.execute("INSERT INTO p_mine_notes (id, text) VALUES (3, 'later')")
    assert [r[0] for r in db.query("SELECT id FROM p_mine_notes ORDER BY id")] == [1, 3]
