"""CL-313: the read log of a READER key (an external agent the owner made read-only).

One row per request of such a key, the refused ones (403, 404, 429) included: the method, the route
TEMPLATE (`-` when no route matched), the slug of the member project the request resolved to (else
nothing), the status, the key's 12-character fingerprint. NEVER a query text, a ticket ref, a
body, a header or the key. A VIEWER key (L1) writes one row per (key, method, route, status, minute)
with a `hits` count, counted in memory and flushed once a minute, instead of one per call.
Written after the response by `api/security.ReaderReadLog`; read by the owner at
`GET /api/agents/{name}/reads`. Rows older than 30 days are pruned for every reader
(`prune`) at the API start, by the watchdog's tick and, so that it holds with the watchdog off,
by the first row written in each hour (`record`)."""

import logging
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
    """Never raises: a log that fails must not turn a read into an error. The first row of
    each hour also runs `prune` (only paced rows reach here, so a flood cannot make it run
    more than once an hour)."""
    try:
        finish = db.workers.reserve()
    except WorkersClosedError:
        log.warning("Reader read log: a row was not written because the server is stopping")
        return
    try:
        if aggregate:
            _count(db, agent_id, fingerprint[:12], method, route[:200], project, status)
            return
        _maybe_prune(db)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO reader_reads"
                " (ts, agent_id, fingerprint, method, route, project, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (now_iso(), agent_id, fingerprint[:12], method, route[:200], project, status),
            )
    except Exception:  # noqa: BLE001
        log.exception("reader read log: a row was not written")
    finally:
        finish()


# A VIEWER key (F4) is counted in memory per (key, method, route, status, minute) and flushed
# in ONE write transaction, never more than once a minute (`flush` enforces it itself): a page
# that polls makes no write transaction per request on the one shared writer. The bound on how
# long a counted batch waits: the first count of a batch arms a one-minute timer, and the next
# request, the watchdog's tick and the API's stop flush it too, so with the watchdog off a batch
# is still written about a minute after it began. A crash loses at most that minute (accepted
# for a diagnostic log); the owner's page may lag it.
FLUSH_EVERY_S = 60.0
_counts: dict[tuple[str, str, str, str, int, str], list[Any]] = {}  # key -> [hits, project]
_writing: dict[int, int] = {}  # batches the timer has taken but has not committed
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
            _timer.start()
    flush(db)


def _maybe_prune(db: Database) -> None:
    """The 30-day retention, at most once an hour, from whichever write path runs first."""
    global _pruned_at  # noqa: PLW0603
    if time.monotonic() - _pruned_at >= PRUNE_EVERY_S:
        _pruned_at = time.monotonic()
        prune(db)


def warn_unflushed() -> None:
    """Report the pending viewer hits when shutdown cannot safely flush them."""
    # Snapshot the batch without waiting for the timer lock or consuming any rows.
    if not _lock.acquire(blocking=False):
        log.warning("Shutdown skipped the final viewer log flush (batch busy)")
        return
    try:
        hits = sum(entry[0] for entry in _counts.values()) + sum(_writing.values())
    finally:
        _lock.release()
    _warn_pending(hits)


def _warn_pending(hits: int) -> None:
    if hits:
        log.warning(
            "Shutdown skipped the final viewer log flush (%d pending %s)",
            hits,
            "hit" if hits == 1 else "hits",
        )


def flush(db: Database, *, force: bool = False) -> None:
    """Write the counted viewer rows in one transaction, at most once a minute (`force`: the
    API's stop). Also the hourly pruning: it runs here whatever the minute guard says, so the
    retention holds with the watchdog off and only viewer traffic. Not with `force`: many expired
    rows would take the stop past its deadline, and the next start prunes anyway. Never raises;
    what could not be written is dropped (a lost minute), never kept to grow."""
    if force:
        # The coordinator owns the database lock. Other workers may still be alive.
        _flush(db, force=True)
        return
    try:
        finish = db.workers.reserve()
    except WorkersClosedError:
        return  # a late timer lost the race to shutdown, which owns the remaining batch
    try:
        _flush(db, force=False)
    finally:
        finish()


def _flush(db: Database, *, force: bool) -> None:
    global _flushed_at, _timer  # noqa: PLW0603
    if not force:  # no retention at the stop: its time has no bound, and the next start prunes
        try:
            _maybe_prune(db)
        except Exception:  # noqa: BLE001
            log.exception("reader read log: the retention failed")
    if not _lock.acquire(blocking=not force):  # the stop never waits: the batch stays, with a line
        warn_unflushed()
        return
    try:
        if force:
            # A batch the timer took is the timer's to write: never twice, but it may come too late.
            _warn_pending(sum(_writing.values()))
        if not _counts:
            return
        if not force and time.monotonic() - _flushed_at < FLUSH_EVERY_S:
            return
        _flushed_at = time.monotonic()
        taken = dict(_counts)
        if not force:  # the stop holds the database lock until its batch is written
            _writing[id(taken)] = sum(entry[0] for entry in taken.values())
        _counts.clear()
        if _timer is not None:
            if not force:  # cancel takes the timer's own lock; a late timer finds nothing to write
                _timer.cancel()
            _timer = None
    finally:
        _lock.release()
    try:
        with db.write() as conn:
            conn.executemany(
                "INSERT INTO reader_reads"
                " (ts, agent_id, fingerprint, method, route, project, status, minute, hits)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (agent_id, fingerprint, method, route, status, minute)"
                " WHERE minute IS NOT NULL DO UPDATE SET hits = hits + excluded.hits",
                [
                    (f"{k[5]}:00.000Z", k[0], k[1], k[2], k[3], v[1], k[4], k[5], v[0])
                    for k, v in taken.items()
                ],
            )
    except Exception:  # noqa: BLE001
        log.exception("viewer read log: %d counted rows were not written", len(taken))
    finally:
        if not force:
            with _lock:
                del _writing[id(taken)]


def prune(db: Database) -> int:
    """Rows older than KEEP_DAYS, of EVERY reader (an agent that was disabled or whose keys were
    revoked keeps nothing forever). Run at the API start, by the watchdog's tick and hourly by
    `record`."""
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
