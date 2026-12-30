"""CL-853: what the project roles answered, added up per day and kept, so that the days on Log prove
something before the roles are turned on.

A write only puts its answers in a queue in memory, and only after its commit; a refusal by the
roles also counts, from the rollback. ONE worker adds them up in a file of its own
(`<state>/role-counts.db`), never inside the transaction of the write. A fault here costs the day,
never a write.

A day counts only with proof. What is going on is a stretch: it ends at midnight and at a clean
stop, and only then it gets its row, with how many answers were asked and how many were kept. Each
row holds the last event of the main database at both its ends. So a server that stopped hard, a
counter that did not run, and an older copy that was put back all leave something that does not join
up. `domain/role_count_days.py` judges it.

The account stands in the file only with a no, a fault, a tie and a case that is counted apart: an
ordinary yes needs no name. After `KEPT` days it is gone, also from the bytes of the file. There is
never a ticket, a title, a text or a key in it."""

from __future__ import annotations

import collections
import contextlib
import logging
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

if TYPE_CHECKING:
    from crewhub_loops.db.connection import Database

log = logging.getLogger(__name__)

FILE_NAME = "role-counts.db"
KEPT = 90  # days
QUEUE_MAX = 10_000  # answers that wait for the worker
PAGES = 4096  # of 4 KiB: a full file stops counting and never throws an old day away
POLL_S = 0.1
CLEAN_S = 3600.0  # how soon a cleaning that failed is tried again

# Why a stretch does not count. Never free text.
WHY = frozenset({"switch", "queue", "clock", "full", "write", "lost", "older_copy"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS role_counts (
    day     TEXT NOT NULL,
    project TEXT NOT NULL,
    action  TEXT NOT NULL,
    kind    TEXT NOT NULL,
    roles   TEXT NOT NULL,
    answer  TEXT NOT NULL,
    why     TEXT NOT NULL,
    apart   TEXT NOT NULL,
    tie     TEXT NOT NULL,
    almost  TEXT NOT NULL,
    account TEXT NOT NULL,
    n       INTEGER NOT NULL,
    PRIMARY KEY (day, project, action, kind, roles, answer, why, apart, tie, almost, account)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS role_count_days (
    id         INTEGER PRIMARY KEY,
    day        TEXT NOT NULL,
    begin_at   TEXT NOT NULL,
    end_at     TEXT NOT NULL,
    asked      INTEGER NOT NULL,
    kept       INTEGER NOT NULL,
    why        TEXT NOT NULL,
    from_event INTEGER NOT NULL,
    from_ts    TEXT NOT NULL,
    event      INTEGER NOT NULL,
    event_ts   TEXT NOT NULL
);
"""

Row = tuple[str, ...]  # project .. account, as in the table


def iso(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _wall() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def row_of(answer: Any) -> Row:
    """One answer of `role_asks` as it is kept."""
    ordinary = answer.allowed and answer.why != "tie" and answer.apart is None
    return (
        answer.project_id,
        answer.action,
        answer.kind,
        ",".join(sorted(answer.roles)),
        "yes" if answer.allowed else "no",
        answer.why,
        answer.apart or "",
        answer.tie or "",
        answer.almost or "",
        "" if ordinary else answer.actor_id,
    )


@dataclass(frozen=True)
class Mark:
    """The last event of the main database at one moment."""

    seq: int = 0
    ts: str = ""


NOWHERE = Mark(-1)  # joins up with no stretch
OPEN = "open"  # a stretch that has not ended well: its row proves nothing


def last_event(conn: sqlite3.Connection) -> Mark:
    """For the start, before the migration: only what others wrote since the last stop can differ.
    It never stops a start; without it the stretches do not join up."""
    try:
        row = conn.execute("SELECT seq, ts FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    except sqlite3.Error:
        return NOWHERE
    return Mark() if row is None else Mark(int(row[0]), str(row[1]))


@dataclass
class Stretch:
    begin: datetime
    asked: int = 0
    why: str = ""


@dataclass(frozen=True)
class _End:
    stretch: Stretch
    end: datetime
    then: Stretch | None = None  # the stretch that follows at once


@dataclass
class _Worker:
    """What only the worker writes."""

    kept: int = 0
    since: Mark = field(default_factory=Mark)
    fault: str = ""
    clean_at: float = 0.0
    first: Stretch | None = None  # until its row stands
    row: int | None = None  # of the stretch that goes on


class RoleCounts:
    def __init__(
        self,
        path: Path,
        db: Database,
        found: Mark,
        *,
        wall: Callable[[], datetime] = _wall,
    ) -> None:
        self.path = path
        self._db = db
        self._wall = wall
        self._lock = threading.Lock()  # held for a few lines, never while something is read
        self._queue: collections.deque[tuple[date, list[Row]] | _End] = collections.deque()
        self._waiting = 0
        self._now = Stretch(wall())
        self._closed = False
        self._work = _Worker(since=found, first=self._now)
        self._conn: sqlite3.Connection | None = None
        self._thread: threading.Thread | None = None
        self._leave = threading.Event()

    # -- the side of the writes ------------------------------------------------------------------

    def put(self, rows: list[Row]) -> None:
        with self._lock:
            day = self._roll()
            self._now.asked += len(rows)
            if self._closed or self._waiting + len(rows) > QUEUE_MAX:
                self._now.why = self._now.why or "queue"
                return
            self._waiting += len(rows)
            self._queue.append((day, rows))

    def gap(self, why: str) -> None:
        """Something could not be asked: this day is not whole."""
        with self._lock:
            self._roll()
            self._now.why = self._now.why or why

    def _roll(self) -> date:
        """Today, with the lock. Another day than the stretch that is going on ends that one: its
        end stands in the queue behind everything of it."""
        now = self._wall()
        day, begun = now.date(), self._now.begin.date()
        if day == begun:
            return day
        end = _midnight(begun + timedelta(days=1))
        joined = day == end.date()
        if not joined:  # days were skipped, or the clock went back
            self._now.why = self._now.why or "clock"
        ended, self._now = self._now, Stretch(end if joined else now, why="" if joined else "clock")
        self._queue.append(_End(ended, end if joined else max(now, ended.begin), self._now))
        return day

    # -- start and stop: the lifespan ------------------------------------------------------------

    def start(self) -> None:
        """Never stops a start: without a worker no day counts, and the page says so."""
        try:
            self._conn = self._open()
            thread = threading.Thread(target=self._run, name="role-counts", daemon=True)
            thread.start()
            self._thread = thread
        except Exception as exc:  # noqa: BLE001
            self._close()
            log.warning("the counts of the roles are off (%s)", type(exc).__name__)
        _of[self._db] = self

    def stop(self, timeout: float = 2.0) -> None:
        """After the last write: what waits is kept and the stretch gets its row. A fault costs the
        day, never the stop."""
        try:
            self._stop(timeout)
        except Exception as exc:  # noqa: BLE001
            log.warning("the counts of the roles did not stop well (%s)", type(exc).__name__)

    def _stop(self, timeout: float) -> None:
        with self._lock:
            if not self._closed:
                self._roll()
                self._queue.append(_End(self._now, self._wall()))
                self._closed = True
        self._leave.set()
        if self._thread is not None:
            self._thread.join(timeout)
        if _of.get(self._db) is self:
            del _of[self._db]

    def state(self) -> dict[str, object]:
        """For the page of an admin: does it count now, and what is wrong with today."""
        alive = self._thread is not None and self._thread.is_alive()
        with self._lock:
            why = self._now.why
        return {"counting": alive and not self._closed, "why": self._work.fault or why or None}

    def live(self) -> dict[str, object] | None:
        """The same for whoever judges the days; None until the worker looked for an older copy of
        the database, because until then the file may tell of another one."""
        return None if self._work.first is not None else self.state()

    # -- the worker ------------------------------------------------------------------------------

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        main = Path(self._db.path)
        if self.path.exists() and main.exists() and os.path.samefile(self.path, main):
            raise OSError("this is the main database under another name")
        if sys.platform == "win32":
            os.close(os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_BINARY | os.O_NOINHERIT))  # type: ignore[attr-defined]
        else:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
        conn = sqlite3.connect(
            self.path, isolation_level=None, timeout=1.0, check_same_thread=False
        )
        try:
            _prepare(conn)
        except BaseException:
            conn.close()
            raise
        return conn

    def _run(self) -> None:
        try:
            while True:
                leaving = self._leave.is_set()  # read first: what came before it is still done
                self._step()
                if leaving:
                    return
                self._leave.wait(POLL_S)
        except Exception as exc:  # noqa: BLE001 - no row is written, so the day does not count
            log.warning("the counts of the roles stopped (%s)", type(exc).__name__)
        finally:
            with self._lock:
                self._closed = True
            self._close()

    def _step(self) -> None:
        """One round of the worker. A fault costs the stretch it falls in: it never ends the worker,
        and the cleaning goes on whatever failed before it."""
        try:
            self._take()
        except Exception as exc:  # noqa: BLE001
            self._failed(exc)
            self._work.since, self._work.row = NOWHERE, None  # an end may be among what was lost
        if time.monotonic() >= self._work.clean_at:
            self._clean()

    def _take(self) -> None:
        """All that waits, one transaction per day."""
        self._begin()
        with self._lock:
            self._roll()
            items = list(self._queue)
            self._queue.clear()
            self._waiting = 0
        ready: list[Row] = []
        day: date | None = None
        for item in items:
            if isinstance(item, _End):
                self._keep(day, ready)
                day, ready = None, []
                self._end(item)
            else:
                day = item[0]
                ready += item[1]
        self._keep(day, ready)

    def _keep(self, day: date | None, rows: list[Row]) -> None:
        if day is None or not rows:
            return
        try:
            self._store(day.isoformat(), collections.Counter(rows))
            self._work.kept += len(rows)
        except Exception as exc:  # noqa: BLE001
            self._failed(exc)

    def _failed(self, exc: Exception) -> None:
        full = getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
        if not self._work.fault:
            log.warning("the counts of the roles could not be kept (%s)", type(exc).__name__)
        self._work.fault = "full" if full else "write"

    def _store(self, day: str, rows: collections.Counter[Row]) -> None:
        conn = self._conn
        assert conn is not None
        with _transaction(conn):
            conn.executemany(
                "INSERT INTO role_counts (day, project, action, kind, roles, answer, why, apart,"
                " tie, almost, account, n) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT DO UPDATE SET n = n + excluded.n",
                [(day, *row, n) for row, n in rows.items()],
            )

    def _begin(self) -> None:
        """Before anything is counted, and tried again until it is done: the first stretch has its
        row, so whoever starts later sees that it was there."""
        if (first := self._work.first) is not None:
            self._look_for_an_older_copy()
            self._work.row = self._end_stretch(_opened(first))
            self._work.first = None

    def _end(self, item: _End) -> None:
        """The row is finished, and the next stretch gets its own, both or none. Where it fails the
        row stays unfinished: that day has no proof, whoever starts afterwards."""
        stretch, work = item.stretch, self._work
        why = work.fault or stretch.why or ("lost" if work.kept != stretch.asked else "")
        try:
            mark = self._event()
            row = (stretch, item.end, work.kept, why, work.since, mark)
            then = () if item.then is None else (_opened(item.then),)
            at = self._end_stretch(row, *then)
            work.row = at if then else None
        except Exception as exc:  # noqa: BLE001
            self._failed(exc)
            mark, work.row = NOWHERE, None
        work.kept, work.since, work.clean_at, work.fault = 0, mark, 0.0, ""

    def _end_stretch(self, *rows: tuple[Stretch, datetime, int, str, Mark, Mark]) -> int:
        """All or none, in the row of the stretch that goes on and then in new ones: a stretch, its
        end, what was kept, why it is not whole, and the last event at both ends. Answers the last
        row."""
        conn = self._conn
        assert conn is not None
        at, last = self._work.row, None
        with _transaction(conn):
            for stretch, end, kept, why, since, mark in rows:
                begin = stretch.begin
                at = conn.execute(
                    "INSERT OR REPLACE INTO role_count_days (id, day, begin_at, end_at, asked,"
                    " kept, why, from_event, from_ts, event, event_ts)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (at, begin.date().isoformat(), iso(begin), iso(end), stretch.asked, kept, why)
                    + (since.seq, since.ts, mark.seq, mark.ts),
                ).lastrowid
                last, at = at, None
        return int(last or 0)

    def _event(self, seq: int | None = None) -> Mark:
        """The last event of the main database, or the one with this number."""
        which = "ORDER BY seq DESC LIMIT 1" if seq is None else "WHERE seq = ?"
        row = self._db.query_one(
            f"SELECT seq, ts FROM events {which}",  # noqa: S608 - our own words
            () if seq is None else (seq,),
        )
        return Mark() if row is None else Mark(int(row["seq"]), str(row["ts"]))

    def _look_for_an_older_copy(self) -> None:
        """Before anything is counted: the last event that this file saw must still be there. If
        not, an older copy of the main database was put back, and no day up to now is proof."""
        assert self._conn is not None
        row = self._conn.execute(
            "SELECT event, event_ts FROM role_count_days WHERE event > 0 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        seen = Mark() if row is None else Mark(int(row[0]), str(row[1]))
        if seen.seq > 0 and self._event(seen.seq) != seen:
            now, mark = self._wall(), self._event()
            self._end_stretch((Stretch(now), now, 0, "older_copy", mark, mark))
            log.warning("an older copy of the database was put back: the counted days start again")

    def _clean(self) -> None:
        """What is older than `KEPT` days goes, also from the bytes: `secure_delete` wipes the
        pages, and the log beside the file is emptied."""
        self._work.clean_at = time.monotonic() + CLEAN_S
        conn = self._conn
        assert conn is not None
        try:
            until = (self._wall().date() - timedelta(days=KEPT)).isoformat()
            with _transaction(conn):
                conn.execute("DELETE FROM role_counts WHERE day <= ?", (until,))
                conn.execute("DELETE FROM role_count_days WHERE day <= ?", (until,))
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        except Exception as exc:  # noqa: BLE001 - tried again in an hour
            log.warning("old counts of the roles could not be removed (%s)", type(exc).__name__)

    def _close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()


def _opened(stretch: Stretch) -> tuple[Stretch, datetime, int, str, Mark, Mark]:
    """The row with which a stretch begins. It is not finished, so it proves nothing."""
    return Stretch(stretch.begin), stretch.begin, 0, OPEN, NOWHERE, NOWHERE


def _prepare(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA secure_delete = ON")
    conn.execute(f"PRAGMA max_page_count = {PAGES}")
    conn.executescript(_SCHEMA)


@contextlib.contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[None]:
    if conn.in_transaction:  # what an earlier fault left open
        conn.execute("ROLLBACK")
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


# -- what a write calls ---------------------------------------------------------------------------

_of: WeakKeyDictionary[Database, RoleCounts] = WeakKeyDictionary()


@contextlib.contextmanager
def around(db: Database, outcome: dict[str, bool]) -> Iterator[list[Any]]:
    """Around one write (`write_tx`), outside its lock. The block puts its transaction in the list.
    Saved: its answers count. Taken back: only a refusal by the roles does."""
    writes: list[Any] = []
    try:
        yield writes
    except BaseException:
        _tell(db, writes, saved=False)
        raise
    _tell(db, writes, saved=not outcome.get("dropped"))


def _tell(db: Database, writes: list[Any], *, saved: bool) -> None:
    try:
        answers = [a for tx in writes for a in tx.role_answers if saved or a.refused]
        if answers and (counts := _of.get(db)) is not None:
            # the same question twice in one write counts once
            counts.put([row_of(a) for a in dict.fromkeys(answers)])
    except Exception as exc:  # noqa: BLE001 - the write is done: nothing here may fail it
        log.warning("the counts of the roles missed a write (%s)", type(exc).__name__)
        gap("lost")


def gap(why: str) -> None:
    """A question was not asked, or an answer was lost: today is not whole."""
    with contextlib.suppress(Exception):
        for counts in list(_of.values()):
            counts.gap(why)


# -- reading ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Kept:
    stretches: list[sqlite3.Row]
    counts: list[sqlite3.Row]


def read_counts(path: Path, since: str, *, sums: bool = False) -> Kept | None:
    """Everything from this day on, from one moment, through a read-only connection; None when the
    file cannot be read. One stretch before it comes along: the first day joins up with it.
    `sums`: only what the days are judged by, added up."""
    try:
        if not path.is_file():
            return Kept([], [])
        with contextlib.closing(
            sqlite3.connect(
                f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=1.0, isolation_level=None
            )
        ) as conn:
            return read_from(conn, since, sums=sums)
    except (OSError, sqlite3.Error) as exc:
        log.warning("the counts of the roles cannot be read (%s)", type(exc).__name__)
        return None


_ALL = "SELECT * FROM role_counts WHERE day >= ? ORDER BY day, project, action"
_SUMS = (
    "SELECT day, kind, answer, why, apart, sum(n) AS n FROM role_counts WHERE day >= ?"
    " GROUP BY day, kind, answer, why, apart"
)


def read_from(conn: sqlite3.Connection, since: str, *, sums: bool = False) -> Kept:
    cursor = conn.cursor()
    cursor.row_factory = sqlite3.Row
    cursor.execute("BEGIN")
    try:
        return Kept(
            cursor.execute(
                "SELECT * FROM role_count_days WHERE id >= coalesce((SELECT max(id) FROM"
                " role_count_days WHERE id < (SELECT min(id) FROM role_count_days WHERE day >= ?)),"
                " 0) ORDER BY id",
                (since,),
            ).fetchall(),
            cursor.execute(_SUMS if sums else _ALL, (since,)).fetchall(),
        )
    finally:
        conn.execute("ROLLBACK")
