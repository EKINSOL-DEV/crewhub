"""CL-877: what a plugin's SQL may do is decided by SQLite's authorizer (`plugins/sql_guard.py`), for
`ctx.write()` (`execute`, `query`, `query_one`) and for `ctx.read` alike: no text of the SQL is read,
so no spelling hides a write. In memory, no sleeps (a second thread is moved by events)."""

import threading
from typing import Any

import pytest
from fastapi import APIRouter

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.tx import Tx
from crewhub_loops.plugins.context import OwnTables, PluginContext, PluginReader
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.sql_guard import authorized


def _world() -> Database:
    db = Database(":memory:")
    with db.lock:
        db.conn.executescript(
            "CREATE TABLE tickets (id INTEGER, title TEXT);"
            "CREATE TABLE p_other_notes (id INTEGER, text TEXT, updated_at TEXT);"
            "CREATE TABLE p_mine_notes (id INTEGER PRIMARY KEY, text TEXT, updated_at TEXT);"
            "INSERT INTO tickets VALUES (1, 'core');"
            "INSERT INTO p_other_notes VALUES (1, 'theirs', 'x');"
            "INSERT INTO p_mine_notes VALUES (1, 'mine', 'x');"
        )
    return db


def _rows(db: Database, table: str) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in db.conn.execute(f"SELECT * FROM {table}")]  # noqa: S608


def test_a_plugin_statement_writes_its_own_tables_only_whatever_it_looks_like() -> None:
    db = _world()
    before = {t: _rows(db, t) for t in ("tickets", "p_other_notes")}
    tx: Any = OwnTables(Tx(db.conn), "mine")
    refused = (
        (tx.query_one, "UPDATE p_other_notes SET text = 'x' RETURNING id"),
        (tx.query, 'DELETE FROM "p_other_notes" RETURNING id'),  # a quoted name
        (tx.query, 'DELETE FROM"p_other_notes" RETURNING id'),  # no space before the quote
        (tx.query_one, "-- the ticket's title\nUPDATE p_other_notes SET text = 'x' RETURNING id"),
        (tx.query, "WITH gone AS (SELECT 1) DELETE FROM p_other_notes RETURNING id"),
        (tx.query_one, "UPDATE tickets SET title = 'x' RETURNING id"),  # a core table
        (tx.query, "DROP TABLE p_other_notes"),  # DDL
        (tx.query, "CREATE TABLE p_mine_new (id INTEGER)"),
        (tx.query, "PRAGMA foreign_keys = OFF"),
        (tx.execute, "DELETE FROM p_other_notes"),
    )
    for call, sql in refused:
        with pytest.raises(PluginError):
            call(sql)
    assert {t: _rows(db, t) for t in before} == before  # nothing of theirs or the core's changed
    # the own tables, and a word that only LOOKS like a write, keep working
    assert (
        tx.query_one("UPDATE P_MINE_NOTES SET text = 'new' WHERE id = 1 RETURNING text")["text"]
        == "new"
    )
    assert tx.query_one(
        "SELECT 1 AS \"UPDATE tickets\" FROM p_other_notes WHERE text <> 'delete from x'"
    )
    upsert = (
        "INSERT INTO p_mine_notes (id, text) VALUES (1, 'a') ON CONFLICT (id) DO UPDATE SET text = 'b'"
        " RETURNING text"
    )
    assert tx.query_one(upsert)["text"] == "b"
    # the connection is put back: a core statement runs at once, one the plugin was just refused too
    db.conn.execute("UPDATE tickets SET title = 'core again'")
    assert _rows(db, "tickets") == [(1, "core again")]


def test_ctx_read_writes_nothing_and_still_reads_everywhere() -> None:
    db = _world()
    read: Any = PluginReader(db, "mine")
    assert read.query_one("SELECT title FROM tickets")["title"] == "core"
    for sql in (
        "UPDATE tickets SET title = 'x' RETURNING id",
        "DELETE FROM p_mine_notes RETURNING id",  # not even its own table: it is a reader
        "INSERT INTO p_mine_notes (id) VALUES (9) RETURNING id",
    ):
        with pytest.raises(PluginError):
            read.query_one(sql)
    assert _rows(db, "tickets") == [(1, "core")] and len(_rows(db, "p_mine_notes")) == 1
    manifest = PluginManifest.model_validate(
        {"id": "mine", "version": "1.0.0", "title": "Mine", "sdk": 1}
    )
    ctx = PluginContext(manifest, db, None, APIRouter(), lambda name: "s")  # type: ignore[arg-type]
    with pytest.raises(PluginError):  # the context's own `ctx.read` is that reader
        ctx.read.query_one("DELETE FROM tickets RETURNING id")


def test_a_core_write_on_another_thread_runs_while_a_plugin_statement_is_judged() -> None:
    db = _world()
    inside, written = threading.Event(), threading.Event()
    failure: list[BaseException] = []

    def core() -> None:  # the server's other thread, on the same connection
        try:
            inside.wait(5)
            db.conn.execute("INSERT INTO tickets VALUES (2, 'written meanwhile')")
        except BaseException as exc:  # noqa: BLE001 - handed to the test thread
            failure.append(exc)
        finally:
            written.set()

    worker = threading.Thread(target=core)
    worker.start()
    with db.lock, pytest.raises(PluginError):
        with authorized(db.conn, "mine", "p_mine_", may_write=True):
            inside.set()  # the plugin's rule is set now
            assert written.wait(5)  # and the core write has been made under it
            db.conn.execute("DELETE FROM p_other_notes")  # then the plugin's own foreign write
    worker.join(5)
    assert not failure and _rows(db, "tickets")[-1] == (2, "written meanwhile")
    assert _rows(db, "p_other_notes") == [(1, "theirs", "x")]
