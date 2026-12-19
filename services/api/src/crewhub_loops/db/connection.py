"""One SQLite connection (WAL) shared by the process, guarded by an RLock.

Writes go through `Database.write()`: `BEGIN IMMEDIATE` … `COMMIT`, rolled back as a whole on error.
"""

import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from crewhub_loops.db.migrate import check_opened

_LOCK_SLEEP = 0.1

# Set by the request's authenticated actor for a non-GET request (`auth.deps.bound_principal`):
# called inside every write transaction of that request, right before COMMIT, with the connection.
# It is how an identity migration's write freeze reaches every write, whether or not it goes through
# `Tx`.
commit_guard: ContextVar[Callable[[sqlite3.Connection], None] | None] = ContextVar(
    "commit_guard", default=None
)


# CL-643: the delegated write whose function is running (an object with `begin(conn)` and
# `finish(conn, state)`, set by `delegations.delegated_write` around the function). THE ONE PLACE
# every write passes, a `Tx` (`write_tx`) or a bare `db.write()`: a transaction of that function
# that changed rows may commit only if the confirmed request was consumed IN THAT SAME transaction
# (`finish` raises, and the whole transaction rolls back). None for every other write.
delegated_in_flight: ContextVar[Any] = ContextVar("delegated_in_flight", default=None)


def _retry_locked[T](fn: Callable[[], T], attempts: int) -> T:
    """Run `fn`, retrying while SQLite reports `database is locked`, up to `attempts` runs."""
    for attempt in range(attempts):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == attempts - 1:
                raise
            time.sleep(_LOCK_SLEEP)
    raise AssertionError("unreachable")


class WriteDropped(Exception):  # noqa: N818 (a signal, not an error)
    """Raised by a commit guard of a read request: the write is rolled back and dropped, silently. A
    GET (or a background task it started) must still succeed while an identity is frozen."""


class Database:
    def __init__(self, path: Path | str, *, busy_timeout_ms: int = 5000) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        # CL-852 (S5): who is told of every event a write transaction emits, or None (nothing
        # subscribed: one attribute test per event). Set by the plugin loader's hook helper.
        self.event_observer: Callable[..., None] | None = None
        # isolation_level=None: autocommit, transactions are explicit (BEGIN IMMEDIATE).
        self.conn = sqlite3.connect(
            self.path, check_same_thread=False, isolation_level=None, timeout=busy_timeout_ms / 1000
        )
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        self.conn.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            try:
                # CL-292: a database made by a newer version is refused BEFORE the first statement
                # that can write (the WAL pragma below can change the file)
                check_opened(self.conn)
            except BaseException:
                self.conn.close()
                raise
        _retry_locked(lambda: self.conn.execute("PRAGMA journal_mode = WAL"), 20)
        self.conn.execute("PRAGMA synchronous = NORMAL")

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    def pragma(self, name: str) -> object:
        with self.lock:
            row = self.conn.execute(f"PRAGMA {name}").fetchone()
        return row[0]

    def query(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, params).fetchall()

    def query_one(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> sqlite3.Row | None:
        with self.lock:
            row: sqlite3.Row | None = self.conn.execute(sql, params).fetchone()
        return row

    @contextmanager
    def write(self, outcome: dict[str, bool] | None = None) -> Iterator[sqlite3.Connection]:
        """Hold the lock and run one `BEGIN IMMEDIATE` transaction; roll back on any error.

        `outcome`, when given, gets `dropped = True` if a read request's commit guard dropped the
        write: the caller must then run none of its after-commit effects."""
        with self.lock:
            # busy_timeout does the waiting; at most 2 retries on top of it.
            _retry_locked(lambda: self.conn.execute("BEGIN IMMEDIATE"), 3)
            try:
                pending = delegated_in_flight.get()
                state = None if pending is None else pending.begin(self.conn)
                yield self.conn
                if pending is not None:
                    pending.finish(self.conn, state)  # CL-643: raises: the transaction rolls back
                guard = commit_guard.get()
                if guard is not None:
                    guard(self.conn)  # raises: the whole transaction rolls back below
                self.conn.execute("COMMIT")
            except WriteDropped:
                if self.conn.in_transaction:
                    with suppress(sqlite3.Error):
                        self.conn.execute("ROLLBACK")
                if outcome is not None:
                    outcome["dropped"] = True
            except BaseException as exc:
                if self.conn.in_transaction:
                    with suppress(sqlite3.Error):  # never mask the original error
                        self.conn.execute("ROLLBACK")
                if isinstance(exc, sqlite3.IntegrityError) and str(exc) == "agent_renamed":
                    from crewhub_loops.api.errors import ApiError

                    raise ApiError(
                        "agent_renamed",
                        "This agent was renamed: give the work to its successor",
                        status=409,
                    ) from exc
                raise
