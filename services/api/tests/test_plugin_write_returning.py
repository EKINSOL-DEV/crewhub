"""CL-877 (B): what a plugin's SQL may do is decided by SQLite's authorizer (`plugins/sql_guard.py`), for `ctx.write()`
(`execute`, `query`, `query_one`) and for `ctx.read` alike: no text of the SQL is read, so no spelling hides a write. The
window takes the database lock; a transaction belongs to its thread and its block; `execute` gives no raw cursor. In memory,
no sleeps (a second thread is moved by events)."""

import copy
import sqlite3
import threading
from typing import Any

import pytest
from fastapi import APIRouter

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import AuthorizerBusyError, Database
from crewhub_loops.domain.tx import Tx
from crewhub_loops.plugins import sql_guard
from crewhub_loops.plugins.context import OwnTables, PluginContext, PluginReader
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.sql_guard import authorized
from raw_conn import unlocked


def _world() -> Database:
    db = Database(":memory:")
    with db.exclusive("test: build the tables of this world") as raw:
        raw.executescript(
            "CREATE TABLE tickets (id INTEGER, title TEXT);"
            "CREATE TABLE p_other_notes (id INTEGER, text TEXT, updated_at TEXT);"
            "CREATE TABLE p_mine_notes (id INTEGER PRIMARY KEY, text TEXT, updated_at TEXT);"
            "CREATE TABLE p_mine_trig (id INTEGER);"
            "CREATE TRIGGER p_mine_t AFTER INSERT ON p_mine_trig BEGIN UPDATE tickets SET title = 'trig'; END;"
            "INSERT INTO tickets VALUES (1, 'core');"
            "INSERT INTO p_other_notes VALUES (1, 'theirs', 'x');"
            "INSERT INTO p_mine_notes VALUES (1, 'mine', 'x');"
        )
    return db


def _rows(db: Database, table: str) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in db.query(f"SELECT * FROM {table}")]  # noqa: S608


def _own(db: Database) -> Any:
    # a genuine writable transaction, begun by hand as `write_tx` does before its block (the cases
    # below end it, hand it to another thread and nest a window in it, which `db.write()` would not allow)
    with db.exclusive("a test world: a plugin's write transaction begins by hand") as conn:
        conn.execute("BEGIN")
        return OwnTables(Tx(conn), "mine", db)


def test_a_plugin_statement_writes_its_own_tables_only_whatever_it_looks_like() -> None:
    db = _world()
    before = {t: _rows(db, t) for t in ("tickets", "p_other_notes")}
    tx = _own(db)
    refused = (
        (tx.query_one, "UPDATE p_other_notes SET text = 'x' RETURNING id", "p_other_notes"),
        (tx.query, 'DELETE FROM "p_other_notes" RETURNING id', "p_other_notes"),  # a quoted name
        (
            tx.query,
            'DELETE FROM"p_other_notes" RETURNING id',
            "p_other_notes",
        ),  # no space before it
        (
            tx.query_one,
            "-- the ticket's title\nUPDATE p_other_notes SET text = 'x' RETURNING id",
            "p_other_notes",
        ),
        (
            tx.query,
            "WITH gone AS (SELECT 1) DELETE FROM p_other_notes RETURNING id",
            "p_other_notes",
        ),
        (tx.query, "REPLACE INTO p_other_notes (id) VALUES (9) RETURNING id", "p_other_notes"),
        (tx.query_one, "UPDATE tickets SET title = 'x' RETURNING id", "tickets"),  # a core table
        (tx.query, "DROP TABLE p_other_notes", "schema change"),  # DDL names its object
        (tx.query, "CREATE TABLE p_mine_new (id INTEGER)", "schema change"),
        (tx.query, "PRAGMA foreign_keys = OFF", "pragma foreign_keys"),
        (tx.query, "COMMIT", "transaction command"),  # it would end the transaction early
        (tx.query, "SAVEPOINT s", "savepoint command s"),
        (tx.execute, "DELETE FROM p_other_notes", "a write holds"),
        (
            tx.execute,
            "INSERT INTO p_mine_trig VALUES (1)",
            "tickets",
        ),  # an own table's trigger writes tickets
    )
    for call, sql, named in refused:
        with pytest.raises(PluginError, match="refused|a write holds") as why:
            call(sql)
        assert named in str(why.value)
    assert {t: _rows(db, t) for t in before} == before  # nothing of theirs or the core's changed
    # the own tables, and a word that only LOOKS like a write, keep working
    assert (
        tx.query_one("UPDATE P_MINE_NOTES SET text = 'new' WHERE id = 1 RETURNING text")["text"]
        == "new"
    )
    assert tx.query_one(
        "SELECT 1 AS \"UPDATE tickets\" FROM p_other_notes WHERE text <> 'delete from x'"
    )
    upsert = "INSERT INTO p_mine_notes (id, text) VALUES (1, 'a') ON CONFLICT (id) DO UPDATE SET text = 'b' RETURNING text"
    assert tx.query_one(upsert)["text"] == "b"
    # the connection is put back: a core statement runs at once
    with db.exclusive(
        "test: a core statement on the connection a plugin statement just used"
    ) as raw:
        raw.execute("UPDATE tickets SET title = 'core again'")
    assert _rows(db, "tickets") == [(1, "core again")]
    # a statement the core prepared first is judged afresh when the plugin runs the SAME text (Python's statement cache)
    with db.exclusive("test: the core prepares the text first, on the same connection") as raw:
        raw.execute("UPDATE tickets SET title = 'x' WHERE 0")
    with pytest.raises(PluginError):
        tx.query("UPDATE tickets SET title = 'x' WHERE 0")
    read: Any = PluginReader(db, "mine")
    tx.query("UPDATE p_mine_notes SET text = 'q' WHERE 0")
    with pytest.raises(PluginError):  # the same text under the reader, which writes nothing
        read.query("UPDATE p_mine_notes SET text = 'q' WHERE 0")


def test_ctx_read_writes_nothing_and_still_reads_everywhere() -> None:
    db = _world()
    read: Any = PluginReader(db, "mine")
    assert read.query_one("SELECT title FROM tickets")["title"] == "core"
    for sql in (
        "UPDATE tickets SET title = 'x' RETURNING id",
        "DELETE FROM p_mine_notes RETURNING id",  # not even its own table: it is a reader
        "INSERT INTO p_mine_notes (id) VALUES (9) RETURNING id",
        "VACUUM",  # SQLite asks to ATTACH its temporary copy: refused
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


def test_a_core_thread_waits_for_the_window_and_a_slipped_one_is_not_judged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(sql_guard, "_slipped_logged", False)
    db = _world()
    inside, tried, closed = threading.Event(), threading.Event(), threading.Event()
    seen: dict[str, Any] = {}
    failure: list[BaseException] = []

    def core() -> None:  # another server thread, on the same connection
        try:
            inside.wait(5)
            seen["took_the_lock"] = db.lock.acquire(
                blocking=False
            )  # the window holds it: it must NOT get it
            unlocked(db).execute(
                "INSERT INTO tickets VALUES (2, 'slipped past the lock')"
            )  # the second net
            tried.set()
            closed.wait(5)
            with db.lock:  # after the window the lock is free and the core goes on
                unlocked(db).execute("INSERT INTO tickets VALUES (3, 'after')")
        except BaseException as exc:  # noqa: BLE001 - handed to the test thread
            failure.append(exc)
            tried.set()

    worker = threading.Thread(target=core)
    worker.start()
    try:
        with pytest.raises(PluginError):
            with authorized(db, "mine", "p_mine_", may_write=True):
                inside.set()  # the plugin's rule is set now
                assert tried.wait(5)
                unlocked(db).execute(
                    "DELETE FROM p_other_notes"
                )  # then the plugin's own foreign write
    finally:
        closed.set()  # (a failed assert above must not leave the worker waiting)
        worker.join(5)
    assert not failure and seen == {"took_the_lock": False}
    assert [r[0] for r in _rows(db, "tickets")] == [1, 2, 3]
    said = [r.getMessage() for r in caplog.records if r.name == sql_guard.log.name]
    assert (
        len(said) == 1 and "without Database.lock" in said[0]
    )  # the net says so, once, with no SQL
    assert "tickets" not in said[0]
    assert _rows(db, "p_other_notes") == [(1, "theirs", "x")]


def test_a_write_transaction_is_its_threads_and_its_blocks_and_gives_no_raw_cursor() -> None:
    db = _world()
    tx = _own(db)
    done = tx.execute("UPDATE p_mine_notes SET text = 'z' WHERE id = 1")
    assert (done.rowcount, done.fetchall()) == (1, []) and not hasattr(done, "execute")
    added = tx.execute("INSERT INTO p_mine_notes (id, text) VALUES (5, 'n') RETURNING id")
    assert added.fetchone()["id"] == 5 and added.lastrowid == 5 and added.fetchone() is None
    # cursor-shaped over the fetched rows: iteration, fetchmany, description (a self-hoster's `for row in tx.execute(...)`)
    many = tx.execute("UPDATE p_mine_notes SET text = 'm' RETURNING id, text")
    # successive fetchone reads on and ends (a `while (row := r.fetchone()) is not None` loop terminates), mixed with fetchmany
    walk = tx.execute("UPDATE p_mine_notes SET text = 'w' RETURNING id")
    assert [walk.fetchone()["id"], walk.fetchone()["id"], walk.fetchone()] == [1, 5, None]
    walk = tx.execute("UPDATE p_mine_notes SET text = 'w' RETURNING id")
    assert walk.fetchone()["id"] == 1 and [r["id"] for r in walk.fetchall()] == [5]
    assert walk.fetchone() is None and walk.fetchmany(3) == [] and walk.fetchall() == []
    assert [c[0] for c in many.description] == ["id", "text"] and many.rowcount == 2
    assert [r["id"] for r in many.fetchmany(1)] == [1] and [r["id"] for r in many.fetchmany(5)] == [
        5
    ]
    assert many.fetchall() == [] and many.fetchone() is None  # a cursor reads on from where it was
    assert [r["id"] for r in tx.execute("UPDATE p_mine_notes SET text = 'i' RETURNING id")] == [
        1,
        5,
    ]
    assert not any(
        hasattr(many, n) for n in ("execute", "executemany", "executescript", "connection")
    )
    outcome: list[BaseException] = []

    def elsewhere() -> None:
        try:
            tx.query("SELECT 1")
        except BaseException as exc:  # noqa: BLE001 - handed to the test thread
            outcome.append(exc)

    other = threading.Thread(target=elsewhere)
    other.start()
    other.join(5)
    assert len(outcome) == 1 and isinstance(outcome[0], PluginError)  # another thread: refused
    with pytest.raises(PluginError, match="inside a statement"):  # a window inside a window
        with authorized(db, "mine", "p_mine_", may_write=True):
            with authorized(db, "mine", "p_mine_", may_write=True):
                pass
    tx.query("SELECT 1")  # (the refused nesting put nothing wrong back)
    tx._tx.ended = True  # what `write_tx` sets when its block is over
    with pytest.raises(PluginError, match="its own `with` block"):
        tx.query("SELECT 1")


def test_a_transaction_sqlite_rolled_back_itself_takes_no_more_writes() -> None:
    db = _world()
    manifest = PluginManifest.model_validate(
        {"id": "mine", "version": "1.0.0", "title": "Mine", "sdk": 1}
    )
    ctx = PluginContext(manifest, db, None, APIRouter(), lambda name: "s")  # type: ignore[arg-type]
    with pytest.raises(PluginError, match="ended by SQLite"):
        with ctx.write() as tx:
            tx.execute("INSERT INTO p_mine_notes (id, text) VALUES (2, 'kept?')")
            with pytest.raises(sqlite3.IntegrityError):  # the plugin catches it inside its block
                tx.execute("INSERT OR ROLLBACK INTO p_mine_notes (id, text) VALUES (1, 'dup')")
            tx.execute("INSERT INTO p_mine_notes (id, text) VALUES (3, 'autocommitted?')")
    assert [r[0] for r in _rows(db, "p_mine_notes")] == [1]  # nothing of the block stayed


def test_a_failed_window_leaves_no_nesting_mark_behind() -> None:
    db = Database(":memory:")
    db.close()
    with pytest.raises(sqlite3.ProgrammingError):
        with authorized(db, "mine", "p_mine_", may_write=True):
            pass
    assert not db.authorizer_open  # (the failed set left nothing marked)


def test_a_second_window_on_the_same_connection_is_refused_whichever_object_it_comes_through() -> (
    None
):
    db = Database(":memory:")
    twin = copy.copy(db)  # shares the connection and the lock, not the object
    with db.authorizing(lambda *_a: 0):
        with pytest.raises(AuthorizerBusyError):
            with twin.authorizing(lambda *_a: 0):
                pass
        with pytest.raises(PluginError, match="inside a statement"):
            with authorized(twin, "mine", "p_mine_", may_write=True):
                pass
        assert db.authorizer_open  # the outer window is still marked, its rule not replaced
    assert not db.authorizer_open and not twin.authorizer_open
