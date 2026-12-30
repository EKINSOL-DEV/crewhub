"""Shutdown with a surviving worker and WAL recovery at the next safe startup."""

import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch

import pytest

from crewhub_loops.db.connection import Database


def test_an_abandoned_worker_keeps_the_connection_without_waiting_for_its_lock(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with closing(Database(":memory:")) as db:
        with patch.object(db, "lock") as lock:
            assert db.close_if_idle(workers_stopped=False) is False
            assert not lock.mock_calls
        assert db.pragma("foreign_keys") == 1
    assert caplog.record_tuples == [
        (
            Database.__module__,
            logging.ERROR,
            "Database left open at shutdown because a worker may still be using it",
        )
    ]


def test_shutdown_closes_the_database_when_every_worker_has_stopped() -> None:
    with closing(Database(":memory:")) as db:
        assert db.close_if_idle(workers_stopped=True) is True
        with pytest.raises(sqlite3.ProgrammingError):
            db.query_one("SELECT 1")


def test_an_in_memory_database_needs_no_startup_checkpoint() -> None:
    with closing(Database(":memory:")) as db, patch.object(db, "query_one") as query:
        assert db.checkpoint_on_start() is True
        query.assert_not_called()


def test_busy_wal_warns_and_allows_startup(caplog: pytest.LogCaptureFixture) -> None:
    with (
        closing(Database(":memory:")) as db,
        patch.object(db, "path", "probe.db"),
        patch.object(db, "query_one", side_effect=sqlite3.OperationalError("locked detail")),
    ):
        assert db.checkpoint_on_start() is False
        assert db.pragma("foreign_keys") == 1
    assert caplog.record_tuples == [
        (Database.__module__, logging.WARNING, "Startup WAL checkpoint did not complete")
    ]


@pytest.mark.parametrize(
    ("row", "complete"),
    [((0, 0, 0), True), ((1, 8, 3), False), ((0, -1, -1), False), (None, False)],
)
def test_startup_only_reports_a_completed_wal_truncation_as_success(
    row: tuple[int, int, int] | None, complete: bool, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        closing(Database(":memory:")) as db,
        patch.object(db, "path", "probe.db"),
        patch.object(db, "query_one", return_value=row) as query,
    ):
        assert db.checkpoint_on_start() is complete
        query.assert_called_once_with("PRAGMA wal_checkpoint(TRUNCATE)")
    expected = (Database.__module__, logging.WARNING, "Startup WAL checkpoint did not complete")
    assert caplog.record_tuples == ([] if complete else [expected])


@pytest.mark.parametrize("state", ["quiet", "writing", "in another thread", "closed"])
def test_exit_holds_the_database_only_without_an_open_write(state):
    db = Database(":memory:")
    if state == "closed":
        db.close()
    if state == "writing":  # a cancelled request of the same thread
        with db.write():
            assert not db.hold_for_exit(0)
        return
    with ThreadPoolExecutor(1) as other:
        if state == "in another thread":
            other.submit(db.lock.acquire).result()
        assert db.hold_for_exit(0) == (state != "in another thread")
        # Kept: nobody can begin a write between this answer and the exit.
        assert other.submit(db.lock.acquire, blocking=False).result() == (
            state == "in another thread"
        )
