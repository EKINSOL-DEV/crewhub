"""One SQLite connection (WAL) shared by the process, guarded by an RLock.

Writes go through `Database.write()`: `BEGIN IMMEDIATE` … `COMMIT`, rolled back as a whole on error.
"""

import asyncio
import logging
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from crewhub_loops import fault_record
from crewhub_loops.db.migrate import check_opened
from crewhub_loops.db.reading import ReadTx
from crewhub_loops.shutdown import DatabaseWorkers

if TYPE_CHECKING:
    from crewhub_loops.auth.still import Still

_LOCK_SLEEP = 0.1
logger = logging.getLogger(__name__)

# Set by the request's authenticated actor for a non-GET request (`auth.deps.bound_principal`):
# called inside every write transaction of that request, right before COMMIT, with the connection.
# It is how an identity migration's write freeze reaches every write, whether or not it goes through
# `Tx`.
commit_guard: ContextVar[Callable[[sqlite3.Connection], None] | None] = ContextVar(
    "commit_guard", default=None
)

# Who sent the request that this write belongs to (`auth/still.py`, set by `AuthGuard`): asked once
# more at the start of the transaction. None: the server's own work.
still_holds: ContextVar["Still | None"] = ContextVar("still_holds", default=None)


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


class _WriteBlock(threading.local):
    """Copies of the database share the connection, lock and this record. Tasks on the
    lock's owning thread see the same open write. Each thread keeps its own diagnostics so
    a writer acquiring the lock during a flush cannot consume the previous writer's batch."""

    def __init__(self) -> None:
        self.active: tuple[object, str] | None = None
        self.refusals: dict[tuple[str, str], bool] = {}


class _DatabaseLock:
    """Flush diagnostics after the last release, including a surrounding explicit acquire.

    A synchronous handler can block. Capture sites at refusal time, then detach the batch
    before logging so a handler can itself use the database without replaying it.
    """

    def __init__(self, mutex: threading.RLock, block: _WriteBlock) -> None:
        self._mutex = mutex
        self._block = block

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        return self._mutex.acquire(blocking, timeout)

    def _is_owned(self) -> bool:
        return bool(self._mutex._is_owned())  # type: ignore[attr-defined]  # noqa: SLF001

    def release(self) -> None:
        self._mutex.release()
        if self._block.refusals and not self._is_owned():
            lines, self._block.refusals = self._block.refusals, {}
            for (outer, inner), other_task in lines.items():
                _log_refused(outer, other_task, inner=inner)

    def __enter__(self) -> bool:
        return self._mutex.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()


def block_owner() -> object:
    """CL-885: who holds a write block on this thread: its asyncio task, or None outside a loop."""
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


# CL-885: set by the plugin SDK (`ctx.write()`'s entry, and around `ctx.comment()`,
# `ctx.host_task()`, `ctx.host_task_result()`) to the plugin's id. A write block opened while one
# of the same Database is open on this thread is REFUSED for such a caller (the plugin's 409);
# for a core caller it is REFUSED as well (a `NestedWriteBlockError`, a 500), with ONE ERROR line
# per pair of call sites per process (`nested_write_refused`): the prod safety net, because the
# static search for core nesting resolves only some calls.
plugin_writer: ContextVar[str | None] = ContextVar("plugin_writer", default=None)
REFUSED_WORD = "nested_write_refused"
_observed: set[tuple[str, str]] = set()  # the (outer site, inner site) pairs already logged
_observed_lock = threading.Lock()  # one process-wide check-and-add (each Database has its own lock)
_SKIP_MODULES = frozenset({__name__, "contextlib", "crewhub_loops.domain.tx"})


def _call_site() -> str:
    """The first frame outside this module, `contextlib` and `write_tx`, found by MODULE name, never
    by file name (a frozen build gives `co_filename` and `__file__` different forms):
    `module::function`. A frame without a `__name__` (exec, a callback from C) is never skipped and
    reads `?`."""
    frame = sys._getframe(1)  # noqa: SLF001 - a cheap walk of a few frames
    while frame.f_back is not None and frame.f_globals.get("__name__") in _SKIP_MODULES:
        frame = frame.f_back
    return f"{frame.f_globals.get('__name__') or '?'}::{frame.f_code.co_qualname}"


def _safe_site() -> str:
    """`_call_site`, never raising: a write must not fail for a diagnostic."""
    try:
        return _call_site()
    except Exception:  # noqa: BLE001 - the observation never changes what the write does
        return "?"


def _log_refused(outer: str, other_task: bool, *, inner: str | None = None) -> None:
    """CL-885: one ERROR line per process for each pair of call sites: the two functions only,
    never a statement or a value. NEVER raises: a failing logger (a handler or a filter that
    raises) must not change the refusal that follows."""
    try:
        if inner is None:
            inner = _call_site()
        with _observed_lock:
            if (outer, inner) in _observed:
                return
            _observed.add((outer, inner))
        kind = "another task's block held across an await" if other_task else "a nested block"
    except Exception:  # noqa: BLE001 - the log line never changes what the write does
        return
    try:  # the log call itself: EVERYTHING it raises stays here (a filter or handler may raise
        # even a BaseException such as CancelledError; there is no await in it, so nothing else can)
        logger.error(
            "%s: a write block was opened while another of the same database is open on this"
            " thread (%s; outer %s, inner %s); refused (CL-885)",
            REFUSED_WORD,
            kind,
            outer,
            inner,
        )
    except BaseException:  # noqa: BLE001, S110 - the refusal never sees a logging failure
        pass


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
    thread, refused before `BEGIN`; for a PLUGIN caller (`plugin_writer`) the SDK turns it into the
    plugin's 409, for a core caller it is the 500 (a programming error). `other_task`: the open
    block belongs to another asyncio task (it was held across an await), not to the caller."""

    def __init__(self, *, other_task: bool) -> None:
        super().__init__(AWAIT_SENTENCE if other_task else NESTED_SENTENCE)
        self.other_task = other_task


class WriteDropped(Exception):  # noqa: N818 (a signal, not an error)
    """Raised by a commit guard of a read request: the write is rolled back and dropped, silently. A
    GET (or a background task it started) must still succeed while an identity is frozen."""


class Database:
    def __init__(
        self, path: Path | str, *, busy_timeout_ms: int = 5000, must_exist: bool = False
    ) -> None:
        """`must_exist` (CL-962): never make the file; it is an error when it is not there."""
        self.path = str(path)
        if self.path != ":memory:" and not must_exist:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.workers = DatabaseWorkers()
        self.closed = False
        # CL-885: whether a write block of this connection is open (read and set only under
        # `lock`, so it is this thread's), and who opened it (`block_owner`)
        self._write_block = _WriteBlock()
        self.lock = _DatabaseLock(threading.RLock(), self._write_block)
        # CL-852 (S5): who is told of every event a write transaction emits, or None (nothing
        # subscribed: one attribute test per event). Set by the plugin loader's hook helper.
        self.event_observer: Callable[..., None] | None = None
        # isolation_level=None: autocommit, transactions are explicit (BEGIN IMMEDIATE).
        self._shared_conn = sqlite3.connect(
            f"{Path(self.path).resolve().as_uri()}?mode=rw" if must_exist else self.path,
            check_same_thread=False,
            isolation_level=None,
            timeout=busy_timeout_ms / 1000,
            **({"uri": True} if must_exist else {}),
        )
        self._shared_conn.row_factory = sqlite3.Row
        self._shared_conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        self._shared_conn.execute("PRAGMA foreign_keys = ON")
        # What is deleted or overwritten is wiped in the file, so an erased text is really gone
        self._shared_conn.execute("PRAGMA secure_delete = ON")
        # The temporary tables (the write journal) stay in memory, 16 MB at most: in a
        # file, with its folder full, SQLite refuses every write on this connection. The cache
        # is larger than the limit, so nothing goes to a file. At the limit the journal gives way
        # (`write_journal.is_full`). Sorting still uses the folder. CL-963: in a file it could find
        # its disk full at a COMMIT that did save the change, and `not_saved` would not be true.
        self._shared_conn.execute("PRAGMA temp.journal_mode = MEMORY")
        self._shared_conn.execute("PRAGMA temp.cache_size = 8000")
        self._shared_conn.execute("PRAGMA temp.max_page_count = 4000")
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
            self.closed = True

    def close_if_idle(self, *, workers_stopped: bool) -> bool:
        """Only the shutdown coordinator knows whether every worker has stopped.
        A surviving worker may own the lock now or need this connection later."""
        if not workers_stopped:
            logger.error("Database left open at shutdown because a worker may still be using it")
            return False
        self.close()
        return True

    def hold_for_exit(self, timeout: float) -> bool:
        """For a process about to end itself: True when no write transaction is open. The lock is
        then KEPT, so none can begin either. False: somebody still has the database."""
        if not self.lock.acquire(timeout=max(0.0, timeout)):
            return False
        writing = not self.closed and self._shared_conn.in_transaction
        if writing:  # a cancelled request of this same thread (the lock reenters)
            self.lock.release()
        return not writing

    def checkpoint_on_start(self) -> bool:
        """After schema checks and before workers start, reclaim any WAL left by an earlier exit."""
        if self.path == ":memory:":
            return True
        try:
            row = self.query_one("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            row = None  # a failed checkpoint need not prevent a safe start
        # A successful TRUNCATE reports no busy flag and both frame counts zero.
        if row is not None and tuple(row) == (0, 0, 0):
            return True
        logger.warning("Startup WAL checkpoint did not complete")
        return False

    def pragma(self, name: str) -> object:
        with self.lock:
            row = self._shared_conn.execute(f"PRAGMA {name}").fetchone()
        return row[0]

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
        fault_record.unsure()  # no transaction of ours: nobody knows here what stays
        with self.lock:
            yield self._shared_conn

    @property
    def authorizer_open(self) -> bool:
        return id(self._shared_conn) in _AUTHORIZED

    def lock_held(self) -> bool:
        """Whether THIS thread holds the database lock (an RLock owner test, for a rule that must
        never wait for another lock while it does)."""
        return self.lock._is_owned()  # noqa: SLF001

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
            # A second block is refused immediately. Core diagnostics wait for the last unlock.
            # Refuse before BEGIN even if SQLite already rolled back the open block.
            # A second BEGIN would then commit the inner write on its own.
            block = self._write_block
            owner = block_owner()
            if block.active is not None:
                outer_owner, outer = block.active
                other_task = owner is not outer_owner
                if plugin_writer.get() is None:
                    block.refusals.setdefault((outer, _safe_site()), other_task)
                raise NestedWriteBlockError(other_task=other_task)
            try:
                # Frame inspection can run an audit hook. Reserve the write first so
                # a callback cannot commit a separate transaction during site capture.
                block.active = (owner, "?")
                block.active = (owner, _safe_site())
                # busy_timeout does the waiting; at most 2 retries on top of it.
                _retry_locked(lambda: self._shared_conn.execute("BEGIN IMMEDIATE"), 3)
                no_room = False
                try:
                    asker = still_holds.get()
                    if asker is not None and asker.db is not self:
                        asker = None  # another database (an export's, in memory) knows nobody
                    if asker is not None:
                        asker.begin(self._shared_conn)
                    pending = delegated_in_flight.get()
                    state = None if pending is None else pending.begin(self._shared_conn)
                    yield self._shared_conn
                    if pending is not None:
                        pending.finish(
                            self._shared_conn, state
                        )  # CL-643: raises: the transaction rolls back
                    mark = fault_record.unsure()  # it may be saved, also when COMMIT fails
                    guard = commit_guard.get()
                    if guard is not None:
                        guard(self._shared_conn)  # raises: the whole transaction rolls back below
                    try:
                        self._shared_conn.execute("COMMIT")
                    except sqlite3.OperationalError as exc:
                        # CL-963: no room for it: SQLite took the whole transaction back itself
                        if fault_record.is_full(exc) and not self._shared_conn.in_transaction:
                            fault_record.not_saved(mark)
                            no_room = True
                        raise
                    if asker is not None:
                        asker.saved(self._shared_conn)
                except WriteDropped:
                    if self._shared_conn.in_transaction:
                        with suppress(sqlite3.Error):
                            self._shared_conn.execute("ROLLBACK")
                    if outcome is not None:
                        outcome["dropped"] = True
                except BaseException as exc:
                    taken_back = False
                    if self._shared_conn.in_transaction:
                        with suppress(sqlite3.Error):  # never mask the original error
                            self._shared_conn.execute("ROLLBACK")
                            taken_back = True
                    # also when SQLite had ended the transaction by itself
                    if not taken_back and not no_room:
                        fault_record.unsure()
                    if isinstance(exc, sqlite3.IntegrityError) and str(exc) == "agent_renamed":
                        from crewhub_loops.api.errors import ApiError

                        raise ApiError(
                            "agent_renamed",
                            "This agent was renamed: give the work to its successor",
                            status=409,
                        ) from exc
                    raise
            finally:
                block.active = None
