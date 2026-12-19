"""CL-885: a write block opened inside another write block of the SAME Database on the same thread is refused at
`Database.write()`, before `BEGIN`, whatever `conn.in_transaction` says; a block of another asyncio task held across an
await is told apart. A second Database, a savepoint and the next block after a refusal keep working."""

import asyncio
import sqlite3
from collections.abc import Iterator

import pytest

from crewhub_loops.db.connection import (
    AWAIT_SENTENCE,
    NESTED_SENTENCE,
    Database,
    NestedWriteBlockError,
)
from crewhub_loops.domain.tx import write_tx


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
    with (
        pytest.raises(sqlite3.OperationalError),
        db.write() as conn,
    ):  # the outer COMMIT finds no transaction
        conn.execute("INSERT INTO notes VALUES (1, 'first')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT OR ROLLBACK INTO notes VALUES (1, 'dup')")
        assert not conn.in_transaction
        with pytest.raises(NestedWriteBlockError), db.write() as inner:
            inner.execute("INSERT INTO notes VALUES (2, 'inner')")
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
