"""Emptying the write-ahead file after something was erased (CL-856).

A wiped page reaches the database file only when the write-ahead file (WAL) is written back, and the
WAL itself keeps the old page until it is emptied. That is done once for a whole series: shortly
after the last erase, at the latest half a minute after the first. While somebody reads the
database (a backup, for example) it cannot be done; it is tried again until it could, and until then
no page says that the words are gone."""

import logging
import sqlite3
import threading
import time
import weakref
from collections.abc import Callable

from crewhub_loops.db.connection import Database
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)
QUIET, LATEST, AGAIN, DAY = 2.0, 30.0, 60.0, 86_400.0  # seconds


def _emptied(conn: sqlite3.Connection) -> bool:
    """False: somebody reads the database now, or this thread is inside a write. It waits a moment
    only, because every other thread waits too."""
    if conn.in_transaction:
        return False
    try:
        [before] = conn.execute("PRAGMA busy_timeout").fetchone()
        try:
            conn.execute("PRAGMA busy_timeout = 100")
            row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        finally:
            conn.execute(f"PRAGMA busy_timeout = {int(before)}")
    except sqlite3.Error:
        return False
    return tuple(row) == (0, 0, 0)


Request = tuple[str, str]  # its project and its id


class Traces:
    def __init__(self, db: Database) -> None:
        self._db = weakref.ref(db)
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._first = 0.0
        self._told = False
        self.late = False  # something has been in the way of the emptying for a day
        self.since: str | None = None  # from when on something erased is still in a file
        # Nothing is gone until a clean-up of this run looked at it (`uploads/intake_janitor`)
        self.words_left = True
        self.files_left: frozenset[Request] | None = None  # None: not looked at every file yet
        self.failed = False  # the last clean-up could not finish: somebody has to do something
        self.tell: Callable[[], None] | None = None  # the admins, once, after a day

    def later(self, since: str | None = None) -> None:
        """Something was erased (at `since`): empty the WAL soon."""
        db = self._db()
        if db is None or db.path == ":memory:":
            return
        with self._lock:
            now = time.monotonic()
            at = since or now_iso()
            if self.since is None:
                self.since, self._first, self._told = at, now, False
            self.since = min(self.since, at)  # a start names an older one after a newer one
            self._start(max(0.0, min(QUIET, self._first + LATEST - now)))

    def _start(self, seconds: float) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = threading.Timer(seconds, self.empty)
        self._timer.daemon = True
        try:
            self._timer.start()
        except RuntimeError:  # no thread to be had: that stops no erase, the clean-up asks again
            self._timer = None
            log.exception("Intake: the emptying after an erase could not be planned")

    def again(self) -> None:
        """Every hour: plan it when something waits and nothing is planned."""
        with self._lock:
            if self.since is not None and self._timer is None:
                self._start(QUIET)

    def empty(self) -> None:
        db = self._db()
        if db is None or db.closed:
            return
        with self._lock:
            before = self.since
        if before is None:
            return
        # Nothing is erased between the emptying and saying so
        with db.exclusive("the WAL is emptied after an erase, while nobody writes") as conn:
            done = _emptied(conn)
            with self._lock:
                if done:
                    self.since, self.late = None, False
                    return
                self._start(AGAIN)
                self.late = time.monotonic() - self._first >= DAY
                late = self.late and not self._told
        if late and self.tell is not None:
            try:
                self.tell()
                self._told = True
            except Exception:
                log.exception("Intake: the admins could not be told about an open reader")

    def whole(self, at: str) -> bool:
        """Whether none of the words is left of what was erased at `at`."""
        since = self.since
        return not self.words_left and (since is None or at < since)

    def files_gone(self, request: Request | None) -> bool:
        """Whether every removed file of the request was looked for on the disk and is not there."""
        left = self.files_left
        return left is not None and (request not in left if request else not left)

    def stop(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()


_of: "weakref.WeakKeyDictionary[Database, Traces]" = weakref.WeakKeyDictionary()


def of(db: Database) -> Traces:
    return _of.setdefault(db, Traces(db))
