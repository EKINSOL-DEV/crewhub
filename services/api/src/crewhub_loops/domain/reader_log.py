"""CL-313: the read log of a READER key (an external agent the owner made read-only).

One row per request of such a key, the refused ones (403, 404, 429) included: the method, the route
TEMPLATE (`-` when no route matched), the slug of the member project the request resolved to (else
nothing), the status, the key's 12-character fingerprint. NEVER a query text, a ticket ref, a
body, a header or the key. A VIEWER key (L1) writes one row per (key, method, route, status, minute)
with a `hits` count, counted in memory and flushed once a minute, instead of one per call.
Noted in memory and written after the response by `api/security.ReaderReadLog`; read by the owner at
`GET /api/agents/{name}/reads`. Rows older than 30 days are pruned for every reader
(`prune`) at the API start, by the watchdog's tick and, so that it holds with the watchdog off,
by the first write in each hour (`flush`)."""

import logging
import sqlite3
import threading
import time
from typing import Any

from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import Reader
from crewhub_loops.shutdown import WorkersClosedError
from crewhub_loops.timeutil import iso_after, now_iso

log = logging.getLogger(__name__)

KEEP_DAYS = 30
LIST_MAX = 200
PRUNE_EVERY_S = 3600.0
_pruned_at = time.monotonic()  # the API start pruned just now


def record(
    db: Database,
    *,
    agent_id: str,
    fingerprint: str,
    method: str,
    route: str,
    project: str | None,
    status: int,
    aggregate: bool = False,
) -> None:
    """Keep one read in memory, at once and without the database, so nothing between the answer and
    the write can lose it: not a queue, not a cancelled request, not the stop. `flush` writes it."""
    if aggregate:
        _count(db, agent_id, fingerprint[:12], method, route[:200], project, status)
        return
    with _lock:
        _rows.append((now_iso(), agent_id, fingerprint[:12], method, route[:200], project, status))


# A VIEWER key (F4) is counted in memory per (key, method, route, status, minute) and flushed
# in ONE write transaction, never more than once a minute (`flush` enforces it itself): a page
# that polls makes no write transaction per request on the one shared writer. The bound on how
# long a counted batch waits: the first count of a batch arms a one-minute timer, and the
# watchdog's tick and the API's stop flush it too, so with the watchdog off a batch
# is still written about a minute after it began. A crash loses at most that minute (accepted
# for a diagnostic log); the owner's page may lag it.
#
# What waits is in `_rows` and `_counts`. It leaves them only under the DATABASE lock, inside the
# transaction that writes it, and `_writing` is cleared under that same lock. So whoever holds the
# database lock (a request's worker, the timer, the stop) sees exactly what is not stored yet.
# Lock order: the database lock first, then `_lock`. That one is never held over database work,
# so the request (on the event loop) and the stop may wait for it.
FLUSH_EVERY_S = 60.0
WAITING_MAX = 1000  # what may wait for a database that refuses every write
_rows: list[tuple[Any, ...]] = []  # a reader key's reads, one row each
_counts: dict[tuple[str, str, str, str, int, str], list[Any]] = {}  # key -> [hits, project]
_writing = 0  # reads taken by the open transaction, not committed yet
_lock = threading.Lock()
_flushed_at = time.monotonic()
_timer: threading.Timer | None = None


def _count(
    db: Database,
    agent_id: str,
    fingerprint: str,
    method: str,
    route: str,
    project: str | None,
    status: int,
) -> None:
    global _timer  # noqa: PLW0603
    key = (agent_id, fingerprint, method, route, status, now_iso()[:16])
    with _lock:
        entry = _counts.setdefault(key, [0, project])
        entry[0] += 1
        if _timer is None:
            _timer = threading.Timer(FLUSH_EVERY_S, flush, args=(db,))
            _timer.daemon = True
            try:
                _timer.start()
            except RuntimeError:  # no thread to be had: the next count tries again
                _timer = None


def _maybe_prune(db: Database) -> None:
    """The 30-day retention, at most once an hour, from whichever write path runs first."""
    global _pruned_at  # noqa: PLW0603
    if time.monotonic() - _pruned_at >= PRUNE_EVERY_S:
        _pruned_at = time.monotonic()
        prune(db)


def warn_unflushed() -> None:
    """The stop could not write what waits. Another thread may still do it before the process ends,
    so the line says what is known: these reads were not confirmed as stored."""
    with _lock:
        reads = _waiting() + _writing
    if reads:
        log.warning(
            "Shutdown could not confirm the final read log write (%d %s)",
            reads,
            "read" if reads == 1 else "reads",
        )


def waiting() -> bool:
    with _lock:
        return bool(_rows or _counts)


def _waiting() -> int:
    return len(_rows) + sum(int(entry[0]) for entry in _counts.values())


def flush(db: Database, *, force: bool = False) -> None:
    """Write what waits in one transaction: a reader key's rows at once, the viewer counts at most
    once a minute (`force`: the API's stop, everything). Also the hourly pruning: it runs here
    whatever the minute guard says, so the retention holds with the watchdog off and only viewer
    traffic. Not with `force`: many expired rows would take the stop past its deadline, and the next
    start prunes anyway. Never raises: a log that fails must not turn a read into an error."""
    if force:
        # The coordinator owns the database lock. Other workers may still be alive.
        _flush(db, force=True)
        return
    try:
        finish = db.workers.reserve()
    except WorkersClosedError:
        return  # a late timer lost the race to shutdown, which owns the remaining batch
    try:
        try:
            _maybe_prune(db)
        except Exception:  # noqa: BLE001
            log.exception("reader read log: the retention failed")
        _flush(db, force=False)
    finally:
        finish()


def _counts_due(force: bool) -> bool:
    return bool(_counts) and (force or time.monotonic() - _flushed_at >= FLUSH_EVERY_S)


def _flush(db: Database, *, force: bool) -> None:
    global _timer, _writing  # noqa: PLW0603
    with _lock:  # no transaction when there is nothing to write
        if not _rows and not _counts_due(force):
            return
    taken = False
    try:
        with db.lock:  # `_writing` is cleared before anyone else can have the database
            try:
                with db.write() as conn:
                    rows, counts = _take(force)
                    taken = True
                    _insert(conn, rows, counts)
            finally:
                _writing = 0
    except Exception:  # noqa: BLE001
        log.exception("reader read log: a batch was not written")
        with _lock:
            _timer = None  # the next count arms a new one
            # What was not taken waits for the next write, never to grow without a bound.
            if not taken and len(_rows) + len(_counts) > WAITING_MAX:
                log.error("reader read log: %d reads were dropped", _waiting())
                _rows.clear()
                _counts.clear()


def _take(force: bool) -> tuple[list[tuple[Any, ...]], dict[Any, list[Any]]]:
    global _flushed_at, _timer, _writing  # noqa: PLW0603
    with _lock:
        rows, counts = list(_rows), {}
        _rows.clear()
        if _counts_due(force):
            _flushed_at = time.monotonic()
            counts = dict(_counts)
            _counts.clear()
            if _timer is not None:
                if not force:  # cancel takes the timer's own lock; a late timer finds nothing
                    _timer.cancel()
                _timer = None
        _writing = len(rows) + sum(entry[0] for entry in counts.values())
        return rows, counts


def _insert(
    conn: sqlite3.Connection, rows: list[tuple[Any, ...]], counts: dict[Any, list[Any]]
) -> None:
    conn.executemany(
        "INSERT INTO reader_reads (ts, agent_id, fingerprint, method, route, project, status)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.executemany(
        "INSERT INTO reader_reads"
        " (ts, agent_id, fingerprint, method, route, project, status, minute, hits)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (agent_id, fingerprint, method, route, status, minute)"
        " WHERE minute IS NOT NULL DO UPDATE SET hits = hits + excluded.hits",
        [
            (f"{k[5]}:00.000Z", k[0], k[1], k[2], k[3], v[1], k[4], k[5], v[0])
            for k, v in counts.items()
        ],
    )


def prune(db: Database) -> int:
    """Rows older than KEEP_DAYS, of EVERY reader (an agent that was disabled or whose keys were
    revoked keeps nothing forever). Run at the API start, by the watchdog's tick and hourly by
    `flush`."""
    with db.write() as conn:
        return conn.execute(
            "DELETE FROM reader_reads WHERE ts < ?", (iso_after(-KEEP_DAYS * 86400),)
        ).rowcount


def list_reads(reader: Reader, agent_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
    rows = reader.query(
        "SELECT ts, fingerprint, method, route, project, status, hits FROM reader_reads"
        " WHERE agent_id = ? ORDER BY id DESC LIMIT ?",
        (agent_id, max(1, min(limit, LIST_MAX))),
    )
    return [
        {
            "ts": r["ts"],
            "fingerprint": r["fingerprint"],
            "method": r["method"],
            "route": r["route"],
            "project": r["project"],
            "status": r["status"],
            "hits": r["hits"],
        }
        for r in rows
    ]
