"""CL-885: a write block opened inside another write block of the SAME Database on the same thread is refused at
`Database.write()`, before `BEGIN`, whatever `conn.in_transaction` says; a block of another asyncio task held across an
await is told apart. A second Database, a savepoint and the next block after a refusal keep working."""

import asyncio
import copy
import sqlite3
from collections.abc import Callable, Iterator

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import install_error_handlers
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import (
    AWAIT_SENTENCE,
    NESTED_SENTENCE,
    Database,
    NestedWriteBlockError,
)
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins.context import NestedWriteError, PluginContext


@pytest.fixture
def db() -> Iterator[Database]:
    database = Database(":memory:")
    with database.exclusive("a private in-memory database for this test") as conn:
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL)")
    yield database
    database.close()


def rows(db: Database) -> list[tuple[int, str]]:
    return [(r[0], r[1]) for r in db.query("SELECT id, text FROM notes ORDER BY id")]


def test_a_write_inside_a_write_is_refused_before_begin_and_the_outer_commits(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (1, 'outer')")
        with pytest.raises(NestedWriteBlockError) as refused, db.write() as inner:
            inner.execute("INSERT INTO notes VALUES (2, 'inner')")
        assert str(refused.value) == NESTED_SENTENCE and refused.value.other_task is False
        assert conn.in_transaction  # the refusal touched nothing of the open block
    assert rows(db) == [(1, "outer")]
    with db.write() as conn:  # the flag was cleared: the next block opens
        conn.execute("INSERT INTO notes VALUES (3, 'next')")
    assert rows(db) == [(1, "outer"), (3, "next")]


def test_after_sqlite_rolled_the_block_back_the_inner_write_is_still_refused(db: Database) -> None:
    # The block catches `INSERT OR ROLLBACK`: SQLite ended the transaction itself. A BEGIN would now open a NEW one
    # and commit the inner write on its own; the flag does not look at `in_transaction`.
    begins: list[str] = []
    passed = False
    with db.exclusive("watch the statements of this test") as raw:
        raw.set_trace_callback(lambda sql: begins.append(sql) if sql.startswith("BEGIN") else None)
    try:
        with (
            pytest.raises(sqlite3.OperationalError, match="no transaction is active"),
            db.write() as conn,
        ):  # the outer COMMIT finds no transaction
            conn.execute("INSERT INTO notes VALUES (1, 'first')")
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("INSERT OR ROLLBACK INTO notes VALUES (1, 'dup')")
            assert not conn.in_transaction
            with pytest.raises(NestedWriteBlockError), db.write() as inner:
                inner.execute("INSERT INTO notes VALUES (2, 'inner')")
            passed = True  # the refusal came, and the block went on to its own COMMIT
    finally:
        with db.exclusive("stop watching") as raw:
            raw.set_trace_callback(None)
    assert passed and begins == ["BEGIN IMMEDIATE"]  # the inner block never reached a BEGIN
    assert rows(db) == []


def test_a_block_whose_body_raised_leaves_the_next_block_free(db: Database) -> None:
    with pytest.raises(ValueError), db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (1, 'gone')")
        raise ValueError("body")
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (2, 'kept')")
    assert rows(db) == [(2, "kept")]


def test_a_write_on_another_database_inside_a_block_works(db: Database) -> None:
    # the cutover pattern (`export.read_texts`): a scratch Database written inside the real one's block
    scratch = Database(":memory:")
    try:
        with scratch.exclusive("a second private in-memory database") as conn:
            conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL)")
        with db.write() as conn:
            conn.execute("INSERT INTO notes VALUES (1, 'real')")
            with scratch.write() as other:
                other.execute("INSERT INTO notes VALUES (1, 'scratch')")
        assert rows(db) == [(1, "real")] and rows(scratch) == [(1, "scratch")]
    finally:
        scratch.close()


def test_a_savepoint_inside_a_write_keeps_working(db: Database) -> None:
    with write_tx(db) as tx:
        tx.execute("INSERT INTO notes VALUES (1, 'outer')")
        with pytest.raises(ValueError), tx.savepoint():
            tx.execute("INSERT INTO notes VALUES (2, 'undone')")
            raise ValueError("unit")
        with tx.savepoint():
            tx.execute("INSERT INTO notes VALUES (3, 'kept')")
    assert rows(db) == [(1, "outer"), (3, "kept")]


def test_a_block_held_across_an_await_refuses_the_other_task_not_the_owner(db: Database) -> None:
    # The lock is re-entrant per THREAD: a second task on the loop's thread gets past it. It is refused with its own
    # sentence; the task that holds the block goes on and commits.
    async def main() -> str:
        holding, done = asyncio.Event(), asyncio.Event()

        async def owner() -> None:
            with db.write() as conn:
                conn.execute("INSERT INTO notes VALUES (1, 'owner')")
                holding.set()
                await done.wait()  # the mistake: a write block held across an await

        async def other() -> str:
            await holding.wait()
            try:
                with db.write() as conn:
                    conn.execute("INSERT INTO notes VALUES (2, 'other')")
            except NestedWriteBlockError as error:
                assert error.other_task is True
                return str(error)
            finally:
                done.set()
            return "opened"

        _, said = await asyncio.gather(owner(), other())
        return said

    assert asyncio.run(main()) == AWAIT_SENTENCE
    assert rows(db) == [(1, "owner")]


# --- The plugin SDK (CL-885): the three methods that open a core write of their own, inside a plugin's write block.


def plugin_world() -> tuple[Database, PluginContext]:
    db = Database(":memory:")
    migrate(db.conn)
    db.conn.execute("CREATE TABLE p_mine_notes (id INTEGER PRIMARY KEY, text TEXT)")
    manifest = PluginManifest.model_validate(
        {"id": "mine", "version": "1.0.0", "title": "Mine", "sdk": 1, "hostTasks": [TASK]}
    )
    ctx = PluginContext(manifest, db, None, APIRouter(), lambda name: "s")  # type: ignore[arg-type]
    return db, ctx


TASK = "twg.bitbucket.prs"
PERSON = Principal(id="u_owner", kind="user", display_name="Owner", via="session", role="admin")
CALLS: dict[str, Callable[[PluginContext], object]] = {
    "comment": lambda ctx: ctx.comment("T-1", actor_id="u_owner", text="hello"),
    "host_task": lambda ctx: ctx.host_task(
        TASK, {"workspace": "ws", "repo": "r"}, "h1", asked_by=PERSON
    ),
    "host_task_result": lambda ctx: ctx.host_task_result("ht_1"),
}


def count(db: Database, table: str) -> int:
    return int(db.query_one(f"SELECT count(*) FROM {table}")[0])  # type: ignore[index]  # noqa: S608 - fixed names


@pytest.mark.parametrize("state", ["healthy", "after a caught rollback"])
@pytest.mark.parametrize("method", list(CALLS))
def test_an_sdk_method_with_a_core_write_inside_a_block_is_the_409(method: str, state: str) -> None:
    """CL-885: ctx.comment, ctx.host_task and ctx.host_task_result open a core write of their own. Inside a plugin's
    `ctx.write()` they get the plugin-facing 409 naming the method, never SQLite's error or a 500; after SQLite rolled
    the block back, nothing of theirs is committed on its own either."""
    db, ctx = plugin_world()
    expected = (
        f"plugin mine: ctx.{method}() is called inside a ctx.write() block: it opens a write of its own, so finish the"
        " block first (or call it after the block)"
    )
    if state == "healthy":
        with ctx.write() as own:
            own.execute("INSERT INTO p_mine_notes (id, text) VALUES (1, 'outer')")
            with pytest.raises(NestedWriteError) as refused:
                CALLS[method](ctx)
        assert [r[0] for r in db.query("SELECT id FROM p_mine_notes")] == [1]  # the block committed
    else:
        with pytest.raises(sqlite3.OperationalError, match="no transaction"), ctx.write() as own:
            own.execute("INSERT INTO p_mine_notes (id, text) VALUES (1, 'first')")
            with pytest.raises(sqlite3.IntegrityError):  # SQLite rolls the transaction back itself
                own.execute("INSERT OR ROLLBACK INTO p_mine_notes (id, text) VALUES (1, 'dup')")
            with pytest.raises(NestedWriteError) as refused:
                CALLS[method](ctx)
        assert count(db, "p_mine_notes") == 0
    assert str(refused.value) == expected
    assert refused.value.status == 409 and refused.value.reason == "nested_write"
    assert count(db, "comments") == 0 and count(db, "host_tasks") == 0


def test_a_route_that_lets_the_refusal_out_answers_409() -> None:
    _, ctx = plugin_world()
    app = FastAPI()
    install_error_handlers(app)

    @app.post("/nested")
    def nested() -> None:
        with ctx.write():
            ctx.comment("T-1", actor_id="u_owner", text="hello")

    answer = TestClient(app, raise_server_exceptions=False).post("/nested")
    assert (
        answer.status_code == 409
        and "ctx.comment() is called inside a ctx.write() block" in answer.text
    )


def test_a_copy_of_the_database_shares_the_block(db: Database) -> None:
    """`copy.copy(db)` shares the connection and the lock (a test does it: test_plugin_write_returning), so it shares
    the block too: copied before a block, the twin cannot open one inside it, also after SQLite rolled the block back;
    copied during one, the twin does not keep it open after it ended."""
    twin = copy.copy(db)
    with (
        pytest.raises(sqlite3.OperationalError, match="no transaction is active"),
        db.write() as conn,
    ):
        with pytest.raises(NestedWriteBlockError), twin.write():
            pass
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO notes VALUES (1, 'first')")
            conn.execute("INSERT OR ROLLBACK INTO notes VALUES (1, 'dup')")
        with pytest.raises(NestedWriteBlockError), twin.write() as inner:
            inner.execute("INSERT INTO notes VALUES (2, 'twin')")
    assert rows(db) == []
    with db.write():
        during = copy.copy(db)
    with during.write() as conn:  # the block ended: the twin opens one
        conn.execute("INSERT INTO notes VALUES (3, 'after')")
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (4, 'again')")
    assert rows(db) == [(3, "after"), (4, "again")]


def test_a_failed_begin_and_a_closed_block_leave_the_next_block_free(db: Database) -> None:
    with db.exclusive("a raw transaction left open, so the next BEGIN fails") as raw:
        raw.execute("BEGIN")
    with pytest.raises(sqlite3.OperationalError, match="within a transaction"), db.write():
        pass
    with db.exclusive("end the raw transaction") as raw:
        raw.execute("ROLLBACK")
    block = db.write()
    block.__enter__().execute("INSERT INTO notes VALUES (1, 'never')")
    block.gen.close()  # the generator is closed at its yield (GeneratorExit): rolled back, the block ended
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (2, 'next')")
    assert rows(db) == [(2, "next")]


def test_a_core_refusal_inside_a_plugin_block_is_not_the_plugins_409() -> None:
    """Only the ENTRY of `ctx.write()` is translated: a NestedWriteBlockError raised from inside the block (a core
    nesting bug there) stays the core's error, not the plugin's 409."""
    _, ctx = plugin_world()
    with pytest.raises(NestedWriteBlockError) as raised, ctx.write():
        raise NestedWriteBlockError(other_task=False)
    assert not isinstance(raised.value, NestedWriteError)


def test_the_same_plugin_in_another_task_gets_the_await_sentence() -> None:
    """Task A holds the plugin's `ctx.write()` across an await; task B of the same plugin on the same thread is told
    that, not that it nested; A still commits."""
    db, ctx = plugin_world()

    async def main() -> str:
        holding, done = asyncio.Event(), asyncio.Event()

        async def owner() -> None:
            with ctx.write() as own:
                own.execute("INSERT INTO p_mine_notes (id, text) VALUES (1, 'owner')")
                holding.set()
                await done.wait()

        async def other() -> str:
            await holding.wait()
            try:
                with ctx.write() as own:
                    own.execute("INSERT INTO p_mine_notes (id, text) VALUES (2, 'other')")
            except NestedWriteError as error:
                return str(error)
            finally:
                done.set()
            return "opened"

        _, said = await asyncio.gather(owner(), other())
        return said

    assert asyncio.run(main()) == (
        "plugin mine: ctx.write() is called while a write block of another task on this thread is still open (held"
        " across an await): no write may wait inside a write block"
    )
    assert [r[0] for r in db.query("SELECT id FROM p_mine_notes")] == [1]
