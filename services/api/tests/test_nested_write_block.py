"""CL-885: a write block opened while another write block of the SAME Database is open on the same thread.

A PLUGIN caller (`ctx.write()`, and the SDK methods with a core write of their own) is refused at `Database.write()`,
before `BEGIN`, whatever `conn.in_transaction` says: the plugin's 409. A CORE caller is only OBSERVED for now: one
`nested_write_observed` WARNING per pair of call sites per process, and it goes on exactly as before (core refuses in a
later change, once prod has shown no observation). A block of another asyncio task held across an await is told apart.
A second Database, a savepoint and the next block after a block keep working, unobserved."""

import asyncio
import copy
import logging
import sqlite3
from collections.abc import Callable, Iterator

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import install_error_handlers
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db import connection
from crewhub_loops.db.connection import OBSERVED_WORD, Database, NestedWriteBlockError
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins.context import NestedWriteError, PluginContext
from world_db import migrated

HERE = "tests/test_nested_write_block.py:"


@pytest.fixture
def db() -> Iterator[Database]:
    database = Database(":memory:")
    with database.exclusive("a private in-memory database for this test") as conn:
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL)")
    yield database
    database.close()


@pytest.fixture
def observed(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> Callable[[], list[str]]:
    """The `nested_write_observed` lines logged during the test (the once-per-process memory starts empty)."""
    monkeypatch.setattr(connection, "_observed", set())
    caplog.set_level(logging.WARNING, logger=connection.__name__)
    return lambda: [
        r.getMessage() for r in caplog.records if r.getMessage().startswith(OBSERVED_WORD)
    ]


def rows(db: Database) -> list[tuple[int, str]]:
    return [(r[0], r[1]) for r in db.query("SELECT id, text FROM notes ORDER BY id")]


def test_a_core_nested_write_is_observed_once_per_site_and_goes_on_as_before(
    db: Database, observed: Callable[[], list[str]]
) -> None:
    for round_ in (1, 2):  # the same two call sites twice: one line
        with db.write() as conn:
            conn.execute("INSERT INTO notes VALUES (?, 'outer')", (round_,))
            # as before CL-885: SQLite refuses the second BEGIN (before that write's own rollback handling, so the
            # outer transaction stays as it was and commits)
            with pytest.raises(sqlite3.OperationalError, match="within a transaction"), db.write():
                pass
            token = connection.plugin_writer.set(
                "mine"
            )  # the inner block did not end the outer's state:
            try:  # a plugin's write here is still refused
                with pytest.raises(NestedWriteBlockError), db.write():
                    pass
            finally:
                connection.plugin_writer.reset(token)
    (line,) = observed()
    assert "(a nested block; outer opened at " + HERE in line and ", inner at " + HERE in line
    assert line.endswith("it goes on as before, not refused yet (CL-885)")
    with db.write() as conn:  # the flag was cleared by the block that opened it
        conn.execute("INSERT INTO notes VALUES (3, 'next')")
    assert rows(db) == [(1, "outer"), (2, "outer"), (3, "next")] and len(observed()) == 1


def test_after_sqlite_rolled_the_block_back_a_core_inner_write_goes_on_as_before(
    db: Database, observed: Callable[[], list[str]]
) -> None:
    # The gap the later core refusal closes: the inner block begins a NEW transaction and commits on its own.
    with (
        pytest.raises(sqlite3.OperationalError, match="no transaction is active"),
        db.write() as conn,
    ):
        conn.execute("INSERT INTO notes VALUES (1, 'first')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT OR ROLLBACK INTO notes VALUES (1, 'dup')")
        with db.write() as inner:
            inner.execute("INSERT INTO notes VALUES (2, 'inner')")
    assert rows(db) == [(2, "inner")] and len(observed()) == 1


def test_a_block_whose_body_raised_leaves_the_next_block_free(
    db: Database, observed: Callable[[], list[str]]
) -> None:
    with pytest.raises(ValueError), db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (1, 'gone')")
        raise ValueError("body")
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (2, 'kept')")
    assert rows(db) == [(2, "kept")] and observed() == []


def test_a_write_on_another_database_inside_a_block_works(
    db: Database, observed: Callable[[], list[str]]
) -> None:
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
    assert observed() == []


def test_a_savepoint_inside_a_write_keeps_working(
    db: Database, observed: Callable[[], list[str]]
) -> None:
    with write_tx(db) as tx:
        tx.execute("INSERT INTO notes VALUES (1, 'outer')")
        with pytest.raises(ValueError), tx.savepoint():
            tx.execute("INSERT INTO notes VALUES (2, 'undone')")
            raise ValueError("unit")
        with tx.savepoint():
            tx.execute("INSERT INTO notes VALUES (3, 'kept')")
    assert rows(db) == [(1, "outer"), (3, "kept")] and observed() == []


def test_a_core_block_held_across_an_await_is_observed_as_another_tasks(
    db: Database, observed: Callable[[], list[str]]
) -> None:
    # The lock is re-entrant per THREAD: a second task on the loop's thread gets past it. Core: observed with its own
    # kind, and it goes on as before (SQLite refuses its BEGIN).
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
                with db.write():
                    pass
            except sqlite3.OperationalError as error:
                return str(error)
            finally:
                done.set()
            return "opened"

        _, said = await asyncio.gather(owner(), other())
        return said

    assert "within a transaction" in asyncio.run(main())
    assert rows(db) == [(1, "owner")]  # the owner's block committed
    (line,) = observed()
    assert "(another task's block held across an await; outer opened at " + HERE in line


def test_a_copy_of_the_database_shares_the_block(
    db: Database, observed: Callable[[], list[str]]
) -> None:
    """`copy.copy(db)` shares the connection and the lock (a test does it: test_plugin_write_returning), so it shares
    the block too: copied before a block, the twin's block inside it is seen; copied during one, the twin does not keep
    it open after it ended."""
    twin = copy.copy(db)
    with db.write():
        with pytest.raises(sqlite3.OperationalError, match="within a transaction"), twin.write():
            pass
    assert len(observed()) == 1
    with db.write():
        during = copy.copy(db)
    with during.write() as conn:  # the block ended: the twin opens one, unobserved
        conn.execute("INSERT INTO notes VALUES (3, 'after')")
    assert rows(db) == [(3, "after")] and len(observed()) == 1


def test_a_failed_begin_and_a_closed_block_leave_the_next_block_free(
    db: Database, observed: Callable[[], list[str]]
) -> None:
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
    assert rows(db) == [(2, "next")] and observed() == []


# --- The plugin SDK (CL-885): the three methods that open a core write of their own, inside a plugin's write block.


def plugin_world() -> tuple[Database, PluginContext]:
    db = Database(":memory:")
    migrated(db)
    with db.write() as w:
        w.execute("CREATE TABLE p_mine_notes (id INTEGER PRIMARY KEY, text TEXT)")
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
    begins: list[str] = []
    with db.exclusive("watch the statements of this test") as raw:
        raw.set_trace_callback(lambda sql: begins.append(sql) if sql.startswith("BEGIN") else None)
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
    assert begins == [
        "BEGIN IMMEDIATE"
    ]  # only the plugin's own block began: the inner write never reached BEGIN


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


@pytest.mark.parametrize(
    "raised", [RuntimeError, asyncio.CancelledError], ids=["an Exception", "CancelledError"]
)
def test_a_failing_logger_never_changes_the_write_it_observes(
    db: Database, observed: Callable[[], list[str]], raised: type[BaseException]
) -> None:
    """The observation never raises: a logging filter that raises does not turn the observed core block into an
    error; the outer block commits and its after-commit callback runs."""

    class Broken(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            raise raised("a broken log filter")

    broken = Broken()
    log = logging.getLogger(connection.__name__)
    log.addFilter(broken)
    ran: list[str] = []
    try:
        with write_tx(db, after_commit=lambda: ran.append("after commit")) as tx:
            tx.execute("INSERT INTO notes VALUES (1, 'outer')")
            with pytest.raises(sqlite3.OperationalError, match="within a transaction"), db.write():
                pass  # as before: SQLite refuses the second BEGIN
    finally:
        log.removeFilter(broken)
    assert rows(db) == [(1, "outer")] and ran == ["after commit"]


def test_a_block_that_ends_first_does_not_end_another_tasks_open_block(db: Database) -> None:
    """Task A's block is rolled back by SQLite; core task B then opens a block (observed: another task's) and waits;
    A's block ends while B's is still open. A plugin's write then is still refused: the state keeps B's block."""

    async def main() -> str:
        a_rolled_back, b_open, a_done = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def a() -> str:
            # (as before CL-885: A's COMMIT commits the transaction B began on the shared connection)
            with db.write() as conn:
                conn.execute("INSERT INTO notes VALUES (1, 'a')")
                with pytest.raises(sqlite3.IntegrityError):
                    conn.execute("INSERT OR ROLLBACK INTO notes VALUES (1, 'dup')")
                a_rolled_back.set()
                await b_open.wait()
            token = connection.plugin_writer.set("mine")  # A's block ended; B's is still open
            try:
                with db.write() as conn:
                    conn.execute("INSERT INTO notes VALUES (9, 'plugin')")
            except NestedWriteBlockError as error:
                return f"refused other_task={error.other_task}"
            finally:
                connection.plugin_writer.reset(token)
                a_done.set()
            return "committed"

        async def b() -> None:
            await a_rolled_back.wait()
            with (
                pytest.raises(sqlite3.OperationalError),
                db.write(),
            ):  # A's COMMIT ended B's transaction (as before)
                b_open.set()
                await a_done.wait()

        said, _ = await asyncio.gather(a(), b())
        return said

    assert asyncio.run(main()) == "refused other_task=True"
    assert 9 not in [r[0] for r in rows(db)]
    with db.write() as conn:  # both blocks ended: the state is empty again
        conn.execute("INSERT INTO notes VALUES (10, 'next')")


def test_one_line_per_pair_of_sites_whatever_the_kind(observed: Callable[[], list[str]]) -> None:
    for other_task in (False, True, False):
        connection._observe("domain/x.py:1", other_task)  # noqa: SLF001 - the same pair of sites each time
    assert len(observed()) == 1
