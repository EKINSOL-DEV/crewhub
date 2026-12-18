"""CL-315 slice 1: where the would-refuse record lives, and who writes it.

The record is a diagnostic. It is written into its OWN small SQLite file
(`<state>/write-boundary.db`), never into the main database: no recording takes the main
database's single writer lock, and no audit row is involved. The file is opened by ONE worker
thread (started and stopped by the app's lifespan, never lazily in a request) and, read-only, by
the operator's read route.

the deploy lead must know: a new file in the data folder (with its `-wal` and `-shm`), not in the
backup's must-have list, safe to delete at any time (the record starts empty again); rows older than
30 days are removed once a day.
"""

from __future__ import annotations

import logging
import os
import queue
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

QUEUE_MAX = 500  # hits waiting for the worker; a full queue drops and counts
CAP_PER_ACTOR_HOUR = 100  # rows per actor per clock hour; above it a count in `capped`
FLUSH_SECONDS = 60  # the worker logs its drops at most this often
RETENTION_DAYS = 30
RETENTION_SECONDS = 24 * 60 * 60  # the delete runs once a day
FILE_NAME = "write-boundary.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS hits (
    id      INTEGER PRIMARY KEY,
    ts      TEXT NOT NULL,
    hour    TEXT NOT NULL,
    actor   TEXT NOT NULL,
    project TEXT NOT NULL,
    method  TEXT NOT NULL,
    road    TEXT NOT NULL,
    leg     TEXT NOT NULL,
    note    TEXT
);
CREATE INDEX IF NOT EXISTS hits_actor_hour ON hits (actor, hour);
CREATE INDEX IF NOT EXISTS hits_ts ON hits (ts);
CREATE TABLE IF NOT EXISTS capped (
    actor TEXT NOT NULL,
    hour  TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (actor, hour)
) WITHOUT ROWID;

-- CL-847: the proposed-permission counters (`permission_shadow.py`), in this same file: no second
-- worker thread, no second file. Counters per day and key, so the rows are bounded by the keys.
CREATE TABLE IF NOT EXISTS permission_shadow (
    day      TEXT NOT NULL,
    actor    TEXT NOT NULL,
    caller   TEXT NOT NULL,
    project  TEXT NOT NULL,
    method   TEXT NOT NULL,
    road     TEXT NOT NULL,
    decision TEXT NOT NULL,
    outcome  TEXT NOT NULL,
    count    INTEGER NOT NULL,
    first    TEXT NOT NULL,
    last     TEXT NOT NULL,
    PRIMARY KEY (day, actor, caller, project, method, road, decision, outcome)
) WITHOUT ROWID;
"""


@dataclass(frozen=True)
class Hit:
    actor: str
    slug: str
    method: str
    road: str
    leg: str
    note: str | None = None


class Recorder:
    """A bounded in-memory queue drained by ONE thread that owns the record file.

    The request path only calls `submit` (a `put_nowait`): it never opens a file, never starts a
    thread and never waits for a lock. A full queue drops the hit and counts it; a failed write
    drops that hit and counts it (`dropped_failed`); nothing is retried in a loop, and the drops
    are logged at most once a minute. At shutdown the queue is lost: the record is a diagnostic,
    not a ledger."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.queue: queue.Queue[Any] = queue.Queue(
            maxsize=QUEUE_MAX
        )  # a Hit, an Observation or None
        self._lock = threading.Lock()  # the counters and `state`
        self._dropped_full = 0
        self._dropped_failed = 0
        self._written = 0
        self._logged_drops = 0
        self.state = "not started"  # not started | ok | failed
        self._conn: sqlite3.Connection | None = None
        self._close_on_exit = False
        self._thread: threading.Thread | None = None
        self._last_log = time.monotonic()
        self._last_retention = 0.0
        # CL-847: the permission shadow's observations ride the same queue and worker; the worker
        # reads the main database (project, membership) through `reader`, set by the lifespan
        self.reader: Any = None
        self.shadow_counts = {"written": 0, "failed": 0, "capped": 0}

    # lifecycle: the app's lifespan, nowhere else ---------------------------------------------
    def start(self) -> None:
        """Opens the file HERE, in the caller (the lifespan, before it yields), then starts the
        worker. The worker opens nothing by itself: no descriptor appears in the process at a
        moment nobody controls (a test counting descriptors while a lifespan is up was racy
        against a worker opening the file, its `-wal` and its `-shm` later). A file that cannot be
        opened sets `failed`; the app still starts and every hit is dropped and counted."""
        if self._thread is not None:
            return
        try:
            self._conn = self._open()
            with self._lock:
                self.state = "ok"
        except Exception:  # noqa: BLE001 - a file that cannot be opened: drop, count, say so
            self._conn = None
            with self._lock:
                self.state = "failed"
            log.warning("write boundary: the record file cannot be opened: %s", self.path)
        try:
            thread = threading.Thread(target=self._run, name="write-boundary-record", daemon=True)
            thread.start()
            self._thread = thread
        except Exception:  # noqa: BLE001 - no thread: the app still starts, the record is off
            self._close()
            with self._lock:
                self.state = "failed"
            log.warning("write boundary: the record worker could not be started")

    def stop(self, timeout: float = 2.0) -> None:
        """A sentinel, a join, then the connection is closed HERE, after the join. If the join
        times out (the worker is inside one statement of the record's own file, which waits at most
        the 1 s busy timeout) the worker closes the connection itself the moment it leaves its
        loop (`_close_on_exit`): its descriptors go within about a second, and a new lifespan
        makes a NEW recorder with a new connection, so nothing of it leaks into the next one."""
        thread = self._thread
        if thread is None:
            return
        try:
            self.queue.put_nowait(None)  # the sentinel
        except queue.Full:
            pass  # the worker is busy; it reads the sentinel or the flag when its loop ends
        thread.join(timeout)
        if thread.is_alive():
            self._close_on_exit = True  # the worker closes it when its statement is done
            if not thread.is_alive():  # it ended between the join and the flag
                self._close()
        else:
            self._close()
        self._thread = None
        with self._lock:
            self.state = "not started"

    def _close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    # request side ----------------------------------------------------------------------------
    def submit(self, hit: Any) -> None:
        if self._thread is None:
            return  # not started (a test without a lifespan): nothing is written, nothing waits
        try:
            self.queue.put_nowait(hit)
        except queue.Full:
            with self._lock:
                self._dropped_full += 1

    def health(self) -> dict[str, Any]:
        with self._lock:
            state = self.state
            counts = {
                "written": self._written,
                "droppedQueueFull": self._dropped_full,
                "droppedWriteFailed": self._dropped_failed,
            }
        alive = self._thread is not None and self._thread.is_alive()
        if self._thread is not None and not alive:
            state = "failed"  # the worker died: only the next start of the app restarts it
        return {"state": state, "workerAlive": alive, "queued": self.queue.qsize(), **counts}

    def shadow_health(self) -> dict[str, int]:
        """CL-847: the shadow's own counters, apart from `health` (which keeps its keys)."""
        return dict(self.shadow_counts)

    def wait_idle(self, timeout: float = 5.0) -> None:
        """For tests: until the worker has handled everything submitted so far."""
        deadline = time.monotonic() + timeout
        while self.queue.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.005)

    # worker side -----------------------------------------------------------------------------
    def _open(self) -> sqlite3.Connection:
        if sys.platform == "win32":
            return self._open_windows()  # Windows only (CL-457)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 0600, made by us before SQLite opens it (O_CREAT with the mode, so no moment with a wider
        # one); an existing file with a wider mode is narrowed here. The `-wal` and `-shm` take the
        # main file's mode: READ in SQLite's unix VFS (`findCreateFileMode`, os_unix.c: a journal or
        # WAL file is created with the permissions of the database file it belongs to).
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        conn = sqlite3.connect(  # opened in start() (the lifespan), used by the one worker
            self.path, isolation_level=None, timeout=1.0, check_same_thread=False
        )
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.executescript(_SCHEMA)
        return conn

    def _open_windows(self) -> sqlite3.Connection:
        """Windows only (CL-457): `_open` without O_NOFOLLOW, O_CLOEXEC and fchmod, which Windows
        does not have, and without a mode (none exists there: the record lies in the data folder,
        under the user's own profile, whose ACL is the boundary). The file is made by us before
        SQLite opens it, as in `_open`; the connection is `_open`'s (keep the two in step)."""
        if sys.platform != "win32":
            raise RuntimeError("Windows only")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_BINARY | os.O_NOINHERIT))
        conn = sqlite3.connect(
            self.path, isolation_level=None, timeout=1.0, check_same_thread=False
        )
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.executescript(_SCHEMA)
        return conn

    def _run(self) -> None:
        while True:
            try:
                hit = self.queue.get(timeout=FLUSH_SECONDS)
            except queue.Empty:
                self._tick()
                continue
            try:
                if hit is None:
                    break
                self._handle(hit)
            except Exception:  # noqa: BLE001 - one hit never ends the worker
                with self._lock:
                    self._dropped_failed += 1
            finally:
                self.queue.task_done()
            self._tick()
        if self._close_on_exit:
            self._close()  # stop()'s join timed out: the worker lets go of the file itself

    def _handle(self, hit: Any) -> None:
        if not isinstance(hit, Hit):  # CL-847: a permission-shadow observation
            from crewhub_loops.auth.permission_shadow import apply

            apply(self, hit)
            return
        from crewhub_loops.timeutil import now_iso

        conn = self._conn
        if conn is None:  # the file never opened (see `start`): the hit is dropped and counted
            with self._lock:
                self._dropped_failed += 1
            return
        ts = now_iso()
        hour = ts[:13]
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                seen = conn.execute(
                    "SELECT count(*) FROM hits WHERE actor = ? AND hour = ?", (hit.actor, hour)
                ).fetchone()[0]
                if seen >= CAP_PER_ACTOR_HOUR:
                    conn.execute(
                        "INSERT INTO capped (actor, hour, count) VALUES (?, ?, 1)"
                        " ON CONFLICT (actor, hour) DO UPDATE SET count = count + 1",
                        (hit.actor, hour),
                    )
                else:
                    conn.execute(
                        "INSERT INTO hits (ts, hour, actor, project, method, road, leg, note)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (ts, hour, hit.actor, hit.slug, hit.method, hit.road, hit.leg, hit.note),
                    )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            with self._lock:
                self._written += 1
                self.state = "ok"
        except Exception:  # noqa: BLE001 - dropped and counted, never retried in a loop
            with self._lock:
                self._dropped_failed += 1  # exactly the hit that was lost
                self.state = "failed"

    def _tick(self) -> None:
        now = time.monotonic()
        if now - self._last_log >= FLUSH_SECONDS:
            self._last_log = now
            with self._lock:
                drops = self._dropped_full + self._dropped_failed
                detail = (self._dropped_full, self._dropped_failed)
            if drops != self._logged_drops:
                log.warning(
                    "write boundary: %d hits dropped (queue full %d, write failed %d)",
                    drops,
                    *detail,
                )
                self._logged_drops = drops
        if self._conn is not None and now - self._last_retention >= RETENTION_SECONDS:
            self._last_retention = now
            self._retention(self._conn)

    @staticmethod
    def _retention(conn: sqlite3.Connection) -> None:
        from crewhub_loops.timeutil import iso_after

        cutoff = iso_after(-RETENTION_DAYS * 86400)
        try:
            conn.execute("DELETE FROM hits WHERE ts < ?", (cutoff,))
            conn.execute("DELETE FROM capped WHERE hour < ?", (cutoff[:13],))
            conn.execute("DELETE FROM permission_shadow WHERE day < ?", (cutoff[:10],))
        except sqlite3.Error:
            log.warning("write boundary: the retention delete failed", exc_info=True)


def read_record(path: Path, since_iso: str) -> dict[str, Any]:
    """The aggregated list, read through a READ-ONLY connection of the file (the writer is the
    worker). A file that is not there yet is an empty record."""
    empty: dict[str, Any] = {"rows": [], "cappedHits": 0}
    if not path.is_file():
        return empty
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT actor, project, method, road, leg, note, count(*) AS hits, min(ts) AS first,"
            " max(ts) AS last FROM hits WHERE ts >= ? GROUP BY 1, 2, 3, 4, 5, 6"
            " ORDER BY hits DESC, 1, 2",
            (since_iso,),
        ).fetchall()
        capped = conn.execute(
            "SELECT coalesce(sum(count), 0) FROM capped WHERE hour >= ?", (since_iso[:13],)
        ).fetchone()[0]
    except sqlite3.Error:
        return {**empty, "readFailed": True}
    finally:
        conn.close()
    return {
        "cappedHits": int(capped),
        "rows": [
            {
                "actor": r["actor"],
                "project": r["project"],
                "method": r["method"],
                "road": r["road"],
                "leg": r["leg"],
                "note": r["note"],
                "hits": r["hits"],
                "first": r["first"],
                "last": r["last"],
            }
            for r in rows
        ],
    }
