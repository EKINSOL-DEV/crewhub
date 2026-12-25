"""CL-885: a write block opened while another write block of the SAME Database is open on the same thread.

It is refused at `Database.write()`, before `BEGIN`, whatever `conn.in_transaction` says: for a PLUGIN caller
(`ctx.write()`, and the SDK methods with a core write of their own) the plugin's 409; for a CORE caller the same
`NestedWriteBlockError` (a 500) after ONE ERROR line per pair of functions per process (`nested_write_refused`). A block
of another asyncio task held across an await is told apart. A second Database, a savepoint and the next block after a
block keep working. The refusal is per database, never global."""

import asyncio
import copy
import logging
import sqlite3
import types
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import install_error_handlers
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db import connection
from crewhub_loops.db.connection import (
    AWAIT_SENTENCE,
    NESTED_SENTENCE,
    REFUSED_WORD,
    Database,
    NestedWriteBlockError,
)
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins.context import NestedWriteError
from crewhub_loops.plugins.hook_context import Sdk2Context
from sdk2_context import clicked, opened_sdk2_context
from world_db import migrated

HERE = "test_nested_write_block::"


@pytest.fixture
def db() -> Iterator[Database]:
    database = Database(":memory:")
    with database.exclusive("a private in-memory database for this test") as conn:
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL)")
    yield database
    database.close()


@pytest.fixture
def refused(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> Callable[[], list[str]]:
    """The `nested_write_refused` lines logged during the test (the once-per-process memory starts empty)."""
    monkeypatch.setattr(connection, "_observed", set())
    caplog.set_level(logging.ERROR, logger=connection.__name__)
    return lambda: [
        r.getMessage() for r in caplog.records if r.getMessage().startswith(REFUSED_WORD)
    ]


def rows(db: Database) -> list[tuple[int, str]]:
    return [(r[0], r[1]) for r in db.query("SELECT id, text FROM notes ORDER BY id")]


def test_a_core_nested_write_is_refused_with_one_error_line_per_pair(
    db: Database, refused: Callable[[], list[str]]
) -> None:
    for round_ in (1, 2):  # the same two functions twice: one line, refused both times
        with db.write() as conn:
            conn.execute("INSERT INTO notes VALUES (?, 'outer')", (round_,))
            with pytest.raises(NestedWriteBlockError) as error, db.write() as inner:
                inner.execute("INSERT INTO notes VALUES (9, 'inner')")
            assert str(error.value) == NESTED_SENTENCE and error.value.other_task is False
    (line,) = refused()
    name = "test_a_core_nested_write_is_refused_with_one_error_line_per_pair"
    assert f"(a nested block; outer {HERE}{name}, inner {HERE}{name}); refused" in line
    assert (
        "INSERT" not in line and "notes" not in line
    )  # the two functions only: no statement, no value
    with (
        db.write() as conn
    ):  # the outer's entry ended with it; the refused one never opened an entry
        conn.execute("INSERT INTO notes VALUES (3, 'next')")
    assert rows(db) == [(1, "outer"), (2, "outer"), (3, "next")] and len(refused()) == 1


def test_after_sqlite_rolled_the_block_back_a_core_inner_write_is_refused_not_committed(
    db: Database, refused: Callable[[], list[str]]
) -> None:
    # The gap this closes: the inner block used to begin a NEW transaction and commit on its own.
    with pytest.raises(NestedWriteBlockError), db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (1, 'first')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT OR ROLLBACK INTO notes VALUES (1, 'dup')")
        with db.write() as inner:
            inner.execute("INSERT INTO notes VALUES (2, 'inner')")
    assert rows(db) == [] and len(refused()) == 1


def test_an_interrupt_during_site_capture_leaves_the_next_write_free(
    db: Database, monkeypatch: pytest.MonkeyPatch, refused: Callable[[], list[str]]
) -> None:
    def interrupt() -> str:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(connection, "_call_site", interrupt)
        with pytest.raises(KeyboardInterrupt), db.write():
            pytest.fail("the interrupted write must not start")
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (1, 'kept')")
    assert rows(db) == [(1, "kept")] and refused() == []


def test_site_capture_cannot_commit_a_reentrant_write(
    db: Database, monkeypatch: pytest.MonkeyPatch, refused: Callable[[], list[str]]
) -> None:
    # Frame inspection can call an audit hook before the outer BEGIN.
    real_site = connection._call_site  # noqa: SLF001
    errors: list[NestedWriteBlockError] = []

    def capture() -> str:
        monkeypatch.setattr(connection, "_call_site", real_site)
        try:
            with db.write() as inner:
                inner.execute("INSERT INTO notes VALUES (1, 'inner')")
        except NestedWriteBlockError as error:
            errors.append(error)
        return "caller::outer"

    monkeypatch.setattr(connection, "_call_site", capture)
    with pytest.raises(ValueError, match="abort"), db.write() as outer:
        outer.execute("INSERT INTO notes VALUES (2, 'outer')")
        assert refused() == []
        raise ValueError("abort")
    assert rows(db) == []
    (error,) = errors
    assert str(error) == NESTED_SENTENCE and error.other_task is False
    (line,) = refused()
    name = "test_site_capture_cannot_commit_a_reentrant_write"
    assert f"(a nested block; outer ?, inner {HERE}{name}.<locals>.capture); refused" in line


def test_the_refusal_is_immediate_but_the_error_is_logged_after_unlock(
    db: Database, refused: Callable[[], list[str]]
) -> None:
    held: list[bool] = []

    def observe(record: logging.LogRecord) -> bool:
        if record.getMessage().startswith(REFUSED_WORD):
            held.append(db.lock_held())
        return True

    def nested() -> None:
        with db.write():
            pytest.fail("a nested write must not start")

    log = logging.getLogger(connection.__name__)
    log.addFilter(observe)
    try:
        with db.exclusive("a caller already owns the database lock"):
            with pytest.raises(NestedWriteBlockError) as error, db.write() as conn:
                conn.execute("INSERT INTO notes VALUES (1, 'rolled back')")
                with pytest.raises(NestedWriteBlockError):
                    nested()
                nested()
            assert str(error.value) == NESTED_SENTENCE and error.value.other_task is False
            assert rows(db) == []
    finally:
        log.removeFilter(observe)
    (line,) = refused()
    name = "test_the_refusal_is_immediate_but_the_error_is_logged_after_unlock"
    assert (
        f"(a nested block; outer {HERE}{name}, inner {HERE}{name}.<locals>.nested); refused" in line
    )
    assert held == [False]


def test_an_explicit_acquire_delays_the_log_until_the_caller_releases(
    db: Database, refused: Callable[[], list[str]]
) -> None:
    twin = copy.copy(db)
    assert db.lock.acquire(blocking=False)
    try:
        with db.write() as conn:
            conn.execute("INSERT INTO notes VALUES (1, 'kept')")
            with pytest.raises(NestedWriteBlockError), twin.write():
                pytest.fail("the copy must share the open write")
        assert refused() == []
    finally:
        db.lock.release()
    assert len(refused()) == 1 and rows(twin) == [(1, "kept")]


def test_a_block_whose_body_raised_leaves_the_next_block_free(
    db: Database, refused: Callable[[], list[str]]
) -> None:
    with pytest.raises(ValueError), db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (1, 'gone')")
        raise ValueError("body")
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (2, 'kept')")
    assert rows(db) == [(2, "kept")] and refused() == []


def test_a_write_on_another_database_inside_a_block_is_not_refused(
    db: Database, refused: Callable[[], list[str]]
) -> None:
    # the cutover pattern (`export.read_texts`): a scratch Database written inside the real one's block. Other
    # database, other block state, other lock: the refusal is per database, never global.
    scratch = Database(":memory:")
    try:
        with scratch.exclusive("a second private in-memory database") as conn:
            conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL)")
        with db.write() as conn:
            conn.execute("INSERT INTO notes VALUES (1, 'real')")
            with scratch.write() as other:
                other.execute("INSERT INTO notes VALUES (1, 'scratch')")
                with (
                    pytest.raises(NestedWriteBlockError),
                    scratch.write(),
                ):  # its own nesting is refused
                    pass
        assert rows(db) == [(1, "real")] and rows(scratch) == [(1, "scratch")]
    finally:
        scratch.close()
    assert len(refused()) == 1  # only the scratch database's own nesting


def test_a_savepoint_inside_a_write_keeps_working(
    db: Database, refused: Callable[[], list[str]]
) -> None:
    with write_tx(db) as tx:
        tx.execute("INSERT INTO notes VALUES (1, 'outer')")
        with pytest.raises(ValueError), tx.savepoint():
            tx.execute("INSERT INTO notes VALUES (2, 'undone')")
            raise ValueError("unit")
        with tx.savepoint():
            tx.execute("INSERT INTO notes VALUES (3, 'kept')")
    assert rows(db) == [(1, "outer"), (3, "kept")] and refused() == []


def test_a_core_block_held_across_an_await_is_refused_as_another_tasks(
    db: Database, refused: Callable[[], list[str]]
) -> None:
    # The lock is re-entrant per THREAD: a second task on the loop's thread gets past it. Core: refused with its own
    # sentence; the owner's block commits.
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
            except NestedWriteBlockError as error:
                assert error.other_task is True
                return str(error)
            finally:
                done.set()
            return "opened"

        _, said = await asyncio.gather(owner(), other())
        return said

    assert asyncio.run(main()) == AWAIT_SENTENCE
    assert rows(db) == [(1, "owner")]  # the owner's block committed
    (line,) = refused()
    assert f"(another task's block held across an await; outer {HERE}" in line


def test_a_copy_of_the_database_shares_the_block(
    db: Database, refused: Callable[[], list[str]]
) -> None:
    """`copy.copy(db)` shares the connection and the lock (a test does it: test_plugin_write_returning), so it shares
    the block too: copied before a block, the twin's block inside it is refused; copied during one, the twin does not
    keep it open after it ended."""
    twin = copy.copy(db)
    with db.write(), pytest.raises(NestedWriteBlockError), twin.write():
        pass
    assert len(refused()) == 1
    with db.write():
        during = copy.copy(db)
    with during.write() as conn:  # the block ended: the twin opens one
        conn.execute("INSERT INTO notes VALUES (3, 'after')")
    assert rows(db) == [(3, "after")] and len(refused()) == 1


def test_a_failed_begin_and_a_closed_block_leave_the_next_block_free(
    db: Database, refused: Callable[[], list[str]]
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
    assert rows(db) == [(2, "next")] and refused() == []


# --- The plugin SDK (CL-885): the three methods that open a core write of their own, inside a plugin's write block.


def plugin_world() -> tuple[Database, Sdk2Context]:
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
            "hostTasks": [TASK],
            "commands": ["comment.create", "host_task.ask"],
        }
    )
    ctx = opened_sdk2_context(manifest, db, None, lambda name: "s")
    return db, ctx


TASK = "twg.bitbucket.prs"
PERSON = Principal(id="u_owner", kind="user", display_name="Owner", via="session", role="admin")


def comment(ctx: Sdk2Context) -> object:
    with clicked("mine", "u_owner"):
        return ctx.comment("T-1", actor_id="u_owner", text="hello")


def host_task(ctx: Sdk2Context) -> object:
    with clicked("mine", "u_owner"):
        return ctx.host_task(TASK, {"workspace": "ws", "repo": "r"}, "h1", asked_by=PERSON)


CALLS: dict[str, Callable[[Sdk2Context], object]] = {
    "comment": lambda ctx: comment(ctx),
    "host_task": lambda ctx: host_task(ctx),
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
            comment(ctx)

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
    db: Database, refused: Callable[[], list[str]], raised: type[BaseException]
) -> None:
    """The log line never raises: a logging filter that raises changes nothing about the refusal (the same error
    comes out) and the outer block commits with its after-commit callback."""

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
            with pytest.raises(NestedWriteBlockError), db.write():
                pass
    finally:
        log.removeFilter(broken)
    assert rows(db) == [(1, "outer")] and ran == ["after commit"]


def test_a_core_refusal_is_a_500_and_the_outer_write_is_not_touched() -> None:
    """A core route that nests answers 500 (a programming error), and what its outer block wrote before is rolled
    back with the error, as for any other exception."""
    db = Database(":memory:")
    try:
        migrated(db)
        with db.write() as w:
            w.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL)")
        app = FastAPI()
        install_error_handlers(app)

        @app.post("/nested")
        def nested() -> None:
            with db.write() as conn:
                conn.execute("INSERT INTO notes VALUES (1, 'outer')")
                with db.write():
                    pass

        answer = TestClient(app, raise_server_exceptions=False).post("/nested")
        assert answer.status_code == 500
        assert db.query_one("SELECT count(*) FROM notes")[0] == 0  # type: ignore[index]
    finally:
        db.close()


def test_one_line_per_pair_of_sites_whatever_the_kind(refused: Callable[[], list[str]]) -> None:
    for other_task in (False, True, False):
        connection._log_refused("domain/x.py::f", other_task)  # noqa: SLF001 - the same outer site each time
    assert len(refused()) == 1


PAIR = (
    "def outer_{k}():\n    with db.write():\n        inner_{k}()\n"
    "def inner_{k}():\n    with db.write():\n        pass\n"
)


def run_pair(db: object, module: str | None, key: str, times: int = 1) -> None:
    """Compile `outer_<key>` -> `inner_<key>` under a PACKAGE-RELATIVE file name (as a frozen build gives) in a module
    named `module` (or with no `__name__` at all) and run it `times` times; each run is refused."""
    names: dict[str, object] = {} if module is None else {"__name__": module}
    names["db"] = db
    exec(compile(PAIR.format(k=key), "crewhub_loops/domain/x.py", "exec"), names)  # noqa: S102 - a fixture
    for _ in range(times):
        with pytest.raises(NestedWriteBlockError):
            names[f"outer_{key}"]()  # type: ignore[operator]


def test_two_distinct_pairs_are_two_lines_each_logged_once(
    db: Database, refused: Callable[[], list[str]]
) -> None:
    run_pair(db, "crewhub_loops.domain.a", "a", times=3)
    run_pair(db, "crewhub_loops.domain.b", "b", times=3)
    run_pair(db, "crewhub_loops.domain.a", "a", times=2)  # the first pair again: still no new line
    assert [line.split("(", 1)[1] for line in refused()] == [
        "a nested block; outer crewhub_loops.domain.a::outer_a, inner crewhub_loops.domain.a::inner_a);"
        " refused (CL-885)",
        "a nested block; outer crewhub_loops.domain.b::outer_b, inner crewhub_loops.domain.b::inner_b);"
        " refused (CL-885)",
    ]


def test_a_frame_without_a_module_name_reads_unknown_and_is_never_skipped(
    db: Database, refused: Callable[[], list[str]]
) -> None:
    run_pair(db, None, "c")  # exec without `__name__`: neither skipped nor a crash
    (line,) = refused()
    assert "outer ?::outer_c, inner ?::inner_c)" in line


def test_a_frozen_builds_file_names_do_not_hide_the_callers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """PyInstaller gives `co_filename` package-relative and `__file__` absolute: a skip by file name never matches.
    The module is compiled that way here; the pair named is still the caller's, never `connection::...`."""
    path = Path(connection.__file__)
    frozen = types.ModuleType("crewhub_loops.db.connection_frozen")
    frozen.__file__ = str(path)
    exec(compile(path.read_text(), "crewhub_loops/db/connection.py", "exec"), frozen.__dict__)  # noqa: S102
    caplog.set_level(logging.ERROR)
    database = frozen.Database(":memory:")
    try:
        names: dict[str, object] = {"__name__": "crewhub_loops.domain.x", "db": database}
        exec(compile(PAIR.format(k="f"), "crewhub_loops/domain/x.py", "exec"), names)  # noqa: S102
        with pytest.raises(frozen.NestedWriteBlockError):
            names["outer_f"]()  # type: ignore[operator]
    finally:
        database.close()
    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith(REFUSED_WORD)]
    assert "outer crewhub_loops.domain.x::outer_f, inner crewhub_loops.domain.x::inner_f)" in line
    assert "connection" not in line and "/" not in line


def test_a_nest_through_write_tx_names_the_caller_not_the_transaction_module(
    refused: Callable[[], list[str]],
) -> None:
    world = Database(":memory:")
    migrated(world)

    def outer_tx() -> None:
        with write_tx(world), pytest.raises(NestedWriteBlockError), write_tx(world):
            pass

    try:
        outer_tx()
    finally:
        world.close()
    (line,) = refused()
    here = f"{HERE}test_a_nest_through_write_tx_names_the_caller_not_the_transaction_module.<locals>.outer_tx"
    assert f"outer {here}, inner {here})" in line
