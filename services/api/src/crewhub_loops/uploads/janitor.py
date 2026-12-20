"""Unbound drafts and stale temp files (PLAN §2a "Janitor"): at start-up and hourly."""

import logging
import sqlite3
import threading
import time
from pathlib import Path

from crewhub_loops.db.connection import Database
from crewhub_loops.timeutil import iso_after
from crewhub_loops.uploads import limits, store

log = logging.getLogger(__name__)


def sweep(db: Database, root: Path, *, startup: bool = False) -> int:
    """Delete drafts unbound for over 24 h and remove stale `.tmp` files. Returns rows deleted.

    The DELETE runs in `BEGIN IMMEDIATE`, the lock `bind` holds while it checks and updates: a
    row is either bound or deleted, never both. Files are unlinked after the commit.
    """
    cutoff = iso_after(-limits.UNBOUND_TTL_SECONDS)
    with db.write() as conn:
        keys = [
            str(r["storage_key"])
            for r in conn.execute(
                "DELETE FROM attachments WHERE bound_at IS NULL AND ticket_id IS NULL"
                " AND created_at < ? RETURNING storage_key",
                (cutoff,),
            )
        ]
    for key in keys:
        store.remove(root, key)
    store.sweep_tmp(root, older_than=None if startup else limits.STALE_TMP_SECONDS)
    sweep_orphans(db, root)
    return len(keys)


def sweep_orphans(db: Database, root: Path) -> int:
    """Remove stored files that have no live row and are older than 24 h (a crash between the
    move and the insert, a deleted row whose unlink failed). Younger files may be in flight."""
    removed = 0
    for key, path in store.iter_stored(root):
        try:
            if time.time() - path.lstat().st_mtime < limits.UNBOUND_TTL_SECONDS:
                continue
        except FileNotFoundError:
            continue
        row = db.query_one(
            "SELECT 1 FROM attachments WHERE storage_key = ? AND deleted_at IS NULL", (key,)
        )
        if row is None:
            store.remove(root, key)
            removed += 1
    return removed


class Janitor:
    """Runs `sweep` now and then every hour on a daemon thread; `close()` stops it."""

    def __init__(self, db: Database, root: Path, interval: float | None = None) -> None:
        self._db = db
        self._root = root
        self._interval = limits.JANITOR_INTERVAL_SECONDS if interval is None else interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="uploads-janitor", daemon=True)

    def start(self) -> None:
        self._run_once(startup=True)  # before the first request: `.tmp` holds only leftovers
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def close(self, deadline: float | None = None) -> bool:
        self.stop()
        if self.is_alive():
            left = 5.0 if deadline is None else min(5.0, deadline - time.monotonic())
            if left > 0:
                self._thread.join(timeout=left)
        return not self.is_alive()

    def _run_once(self, *, startup: bool = False) -> None:
        try:
            deleted = sweep(self._db, self._root, startup=startup)
            if deleted:
                log.info("uploads janitor: removed %d unbound drafts", deleted)
        except sqlite3.ProgrammingError:  # the database closed under us: shutting down
            self._stop.set()
        except Exception:
            log.exception("uploads janitor failed")

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self._run_once()
