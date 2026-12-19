"""One SQLite connection (WAL) shared by the process, guarded by an RLock.

Writes go through `Database.write()`: `BEGIN IMMEDIATE` … `COMMIT`, rolled back as a whole on error.
"""

import asyncio
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from crewhub_loops.db.migrate import check_opened
from crewhub_loops.db.reading import ReadTx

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


# the connections that have an authorizer window open (guarded by their own lock)
_AUTHORIZED: set[int] = set()


class AuthorizerBusyError(RuntimeError):
    """`Database.authorizing` called while a window is open on the same connection."""


class _WriteBlock:
    """CL-885: the one write-block state of a connection. Held by reference next to the connection
    and the lock, so a copy of the Database (`copy.copy` shares both) shares it too: a twin can
    neither open a block the guard must refuse nor keep a stale one open."""

    __slots__ = ("open", "owner")

    def __init__(self) -> None:
        self.open = False
        self.owner: object = None


def block_owner() -> object:
    """CL-885: who holds a write block on this thread: its asyncio task, or None outside a loop."""
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


NESTED_SENTENCE = (
    "a write block is opened inside another write block of the same database on this thread:"
    " finish the first block before the second begins"
)
AWAIT_SENTENCE = (
    "a write block of another task on this thread is still open (held across an await):"
    " no write may wait inside a write block"
)


class NestedWriteBlockError(RuntimeError):
    """CL-885: `Database.write()` opened while a write block of the SAME Database is open on this
    thread, refused before `BEGIN`. `other_task`: the open block belongs to another asyncio task
    (it was held across an await), not to the caller. A plugin gets the 409 of `ctx`; a core
    caller has made a programming error (a 500 with this sentence), never a silent commit."""

    def __init__(self, *, other_task: bool) -> None:
        super().__init__(AWAIT_SENTENCE if other_task else NESTED_SENTENCE)
        self.other_task = other_task


class WriteDropped(Exception):  # noqa: N818 (a signal, not an error)
    """Raised by a commit guard of a read request: the write is rolled back and dropped, silently. A
    GET (or a background task it started) must still succeed while an identity is frozen."""


class Database:
    def __init__(self, path: Path | str, *, busy_timeout_ms: int = 5000) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        # CL-885: whether a write block of this connection is open (read and set only under
        # `lock`, so it is this thread's), and who opened it (`block_owner`)
        self._write_block = _WriteBlock()
        # CL-852 (S5): who is told of every event a write transaction emits, or None (nothing
        # subscribed: one attribute test per event). Set by the plugin loader's hook helper.
        self.event_observer: Callable[..., None] | None = None
        # isolation_level=None: autocommit, transactions are explicit (BEGIN IMMEDIATE).
        self._shared_conn = sqlite3.connect(
            self.path, check_same_thread=False, isolation_level=None, timeout=busy_timeout_ms / 1000
        )
        self._shared_conn.row_factory = sqlite3.Row
        self._shared_conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        self._shared_conn.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            try:
                # CL-292: a database made by a newer version is refused BEFORE the first statement
                # that can write (the WAL pragma below can change the file)
                check_opened(self._shared_conn)
            except BaseException:
                self._shared_conn.close()
                raise
        _retry_locked(lambda: self._shared_conn.execute("PRAGMA journal_mode = WAL"), 20)
        self._shared_conn.execute("PRAGMA synchronous = NORMAL")

    def close(self) -> None:
        with self.lock:
            self._shared_conn.close()

    def pragma(self, name: str) -> object:
        with self.lock:
            row = self._shared_conn.execute(f"PRAGMA {name}").fetchone()
        return row[0]

    @property
    def conn(self) -> sqlite3.Connection:
        """CL-878: kept for the move only (the tests); `_shared_conn` is the one name, and no module
        outside `db/` may use either. Removed in the last slice."""
        return self._shared_conn

    @contextmanager
    def reading(self) -> Iterator[ReadTx]:
        """Hold the lock for a block of reads and give a `ReadTx` for them: no connection, no
        cursor, dead after the block. No `await`, no thread join and no other lock inside it."""
        with self.lock:
            window = ReadTx(self._shared_conn)
            try:
                yield window
            finally:
                window._end()  # noqa: SLF001 - the one owner of the window

    @contextmanager
    def exclusive(self, reason: str) -> Iterator[sqlite3.Connection]:
        """The ONE door to the raw connection, for start-up, the command line, seeding and a scratch
        database: holds the lock (and only the lock: it starts no SQL transaction, a migration
        manages its own). `reason` says why this use may not go through `query` or `write`."""
        if not reason.strip():
            raise ValueError("exclusive() needs a reason")
        with self.lock:
            yield self._shared_conn

    @property
    def authorizer_open(self) -> bool:
        return id(self._shared_conn) in _AUTHORIZED

    def lock_held(self) -> bool:
        """Whether THIS thread holds the database lock (an RLock owner test, for a rule that must
        never wait for another lock while it does)."""
        return bool(self.lock._is_owned())  # type: ignore[attr-defined]  # noqa: SLF001

    def owns(self, conn: sqlite3.Connection) -> bool:
        return conn is self._shared_conn

    @contextmanager
    def authorizing(self, judge: Callable[..., int]) -> Iterator[None]:
        """Hold the lock, set SQLite's authorizer to `judge` and clear it whatever happened. One
        window per CONNECTION: a second one (whichever object it comes through) is refused with
        `AuthorizerBusyError` before anything is touched, so the outer rule is never replaced. The
        clearing is tried even when the set itself raised."""
        conn = self._shared_conn
        with self.lock:
            if id(conn) in _AUTHORIZED:
                raise AuthorizerBusyError("a statement cannot be run inside a statement")
            _AUTHORIZED.add(id(conn))
            try:
                conn.set_authorizer(judge)
                yield
            finally:
                with suppress(sqlite3.Error):  # (a closed connection has nothing to clear)
                    conn.set_authorizer(None)
                _AUTHORIZED.discard(id(conn))

    def query(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> list[sqlite3.Row]:
        with self.lock:
            return self._shared_conn.execute(sql, params).fetchall()

    def query_one(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> sqlite3.Row | None:
        with self.lock:
            row: sqlite3.Row | None = self._shared_conn.execute(sql, params).fetchone()
        return row

    @contextmanager
    def write(self, outcome: dict[str, bool] | None = None) -> Iterator[sqlite3.Connection]:
        """Hold the lock and run one `BEGIN IMMEDIATE` transaction; roll back on any error.

        `outcome`, when given, gets `dropped = True` if a read request's commit guard dropped the
        write: the caller must then run none of its after-commit effects."""
        with self.lock:
            # CL-885: refused before BEGIN, whatever `in_transaction` says (SQLite may have rolled
            # the open block back already: a BEGIN would then commit the inner write on its own)
            block = self._write_block
            if block.open:
                raise NestedWriteBlockError(other_task=block.owner is not block_owner())
            block.open, block.owner = True, block_owner()
            try:
                # busy_timeout does the waiting; at most 2 retries on top of it.
                _retry_locked(lambda: self._shared_conn.execute("BEGIN IMMEDIATE"), 3)
                try:
                    pending = delegated_in_flight.get()
                    state = None if pending is None else pending.begin(self._shared_conn)
                    yield self._shared_conn
                    if pending is not None:
                        pending.finish(
                            self._shared_conn, state
                        )  # CL-643: raises: the transaction rolls back
                    guard = commit_guard.get()
                    if guard is not None:
                        guard(self._shared_conn)  # raises: the whole transaction rolls back below
                    self._shared_conn.execute("COMMIT")
                except WriteDropped:
                    if self._shared_conn.in_transaction:
                        with suppress(sqlite3.Error):
                            self._shared_conn.execute("ROLLBACK")
                    if outcome is not None:
                        outcome["dropped"] = True
                except BaseException as exc:
                    if self._shared_conn.in_transaction:
                        with suppress(sqlite3.Error):  # never mask the original error
                            self._shared_conn.execute("ROLLBACK")
                    if isinstance(exc, sqlite3.IntegrityError) and str(exc) == "agent_renamed":
                        from crewhub_loops.api.errors import ApiError

                        raise ApiError(
                            "agent_renamed",
                            "This agent was renamed: give the work to its successor",
                            status=409,
                        ) from exc
                    raise
            finally:
                block.open, block.owner = False, None
