"""Unbound drafts, stale temp files and files the database does not know: at start-up and hourly.

CL-931: after an older backup is put back, the database does not know the files that were added
after it. So a file is never removed because its row is missing or is an old draft again: it moves
to `.aside` first and comes back by itself when the database knows it again. Only a file whose row
says that a person deleted it is removed at once.
"""

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from crewhub_loops.db.connection import Database
from crewhub_loops.timeutil import iso_after, utcnow
from crewhub_loops.uploads import limits, store

log = logging.getLogger(__name__)

LET_GO = "LET-GO"  # an empty file with this name in `.aside`: a person lets a stopped sweep go on


@dataclass
class Swept:
    """What one round did, and what it left."""

    drafts: int = 0  # unsent files moved to `.aside`, their rows deleted
    returned: int = 0
    moved: int = 0  # files without a row moved to `.aside`
    expired: int = 0
    due: set[Path] = field(default_factory=set)  # old enough to go, if the next round agrees
    failed: int = 0  # files that could not be moved or removed: they stay where they are
    why: str = ""  # the reason of the last one
    aside: int = 0  # files in `.aside` after this round
    aside_bytes: int = 0
    held: int = 0  # files without a row, when there are too many: nothing was moved or removed
    held_bytes: int = 0


def _size(path: Path) -> int:
    try:
        return path.lstat().st_size
    except OSError:
        return 0


def _age(path: Path) -> float:
    try:
        return time.time() - path.lstat().st_mtime
    except OSError:  # gone meanwhile
        return 0.0


def _done(swept: Swept, step: Callable[..., None], *args: object) -> bool | None:
    """One file's move or removal; None when the file is not there. A failure (False) leaves that
    file alone and the round goes on."""
    try:
        step(*args)
    except FileNotFoundError:  # a person removed it meanwhile
        return None
    except (OSError, ValueError) as exc:  # ValueError: a damaged row, its key is not one of ours
        swept.failed += 1
        swept.why = getattr(exc, "strerror", None) or str(exc)
        return False
    return True


def sweep(
    db: Database, root: Path, *, startup: bool = False, due: Collection[Path] = frozenset()
) -> Swept:
    """One round. The order matters: files come back before anything is moved or removed.

    `due`: what the round before found old enough to go. Only that can be removed for its age, so
    a clock that is wrong at a start, or jumps, has until the next round to be put right."""
    swept = Swept()
    store.sweep_tmp(root, older_than=None if startup else limits.STALE_TMP_SECONDS)
    stored = list(store.iter_stored(root))
    aside = list(store.iter_aside(root))
    # Read AFTER the folders were listed: an upload that finished in between has its row here.
    # One scan: `storage_key` has no index, so a query per file would read the table every time.
    live: dict[str, bool] = {}
    for r in db.query("SELECT storage_key, deleted_at FROM attachments"):
        key = str(r["storage_key"])
        live[key] = live.get(key, False) or r["deleted_at"] is None  # any live row keeps the file
    waiting = []
    for day, key, path in aside:
        if live.get(key) and _done(swept, store.bring_back, root, key, path):
            swept.returned += 1
        elif live.get(key) is False:  # a person deleted it, also while the janitor is stopped
            _done(swept, store.discard, path)
        else:
            waiting.append((day, key, path))
    for key, path in stored:  # deleted by a person, but not from the disk (the unlink failed, or
        # an agent that was removed: its picture)
        if live.get(key) is False and _age(path) >= limits.UNBOUND_TTL_SECONDS:
            _done(swept, store.discard, path)

    let_go = store.aside_dir(root) / LET_GO
    going_on = let_go.is_file()
    unknown = [path for key, path in stored if key not in live]
    if len(unknown) > limits.MAX_UNKNOWN_FILES and not going_on:
        swept.held, swept.held_bytes = len(unknown), sum(map(_size, unknown))
        _done(swept, store.ensure_aside, root)  # so that a person can put LET-GO in it
    else:
        _tidy(db, root, swept, stored, waiting, live, due, going_on=going_on)
        if going_on and sum(path.exists() for path in unknown) <= limits.MAX_UNKNOWN_FILES:
            _done(swept, store.discard, let_go)  # it counts once, never for a later restore
    if swept.returned or swept.expired:
        store.prune_aside(root)
    for _, _, path in store.iter_aside(root):
        swept.aside += 1
        swept.aside_bytes += _size(path)
    return swept


def _tidy(
    db: Database,
    root: Path,
    swept: Swept,
    stored: list[tuple[str, Path]],
    waiting: list[tuple[date, str, Path]],
    live: dict[str, bool],
    due: Collection[Path],
    *,
    going_on: bool,
) -> None:
    today = utcnow().date()
    # In `BEGIN IMMEDIATE`, the lock `bind` holds while it checks and updates: a draft is either
    # bound or it goes, never both. Its row goes only when its file did: after a move that failed
    # it stays a draft, for the next round, and never looks like a file nobody knows.
    with db.write() as conn:
        for row in conn.execute(
            "SELECT id, storage_key, deleted_at FROM attachments"
            " WHERE bound_at IS NULL AND ticket_id IS NULL AND created_at < ?",
            (iso_after(-limits.UNBOUND_TTL_SECONDS),),
        ).fetchall():
            key = str(row["storage_key"])
            if row["deleted_at"] is not None:  # a person took it away: never set aside
                gone = _done(swept, store.remove, root, key)
            else:
                # After an older backup this can be a file that was put on a ticket later.
                gone = _done(swept, store.set_aside, root, key, today)
                swept.drafts += gone is True
            if gone is not False:
                conn.execute("DELETE FROM attachments WHERE id = ?", (row["id"],))

    # A younger file may be an upload in flight (moved into place, its row not yet written).
    unknown_age = limits.STALE_TMP_SECONDS if going_on else limits.UNBOUND_TTL_SECONDS
    for key, path in stored:
        if key not in live and _age(path) >= unknown_age:
            swept.moved += _done(swept, store.set_aside, root, key, today) is True

    oldest = today - timedelta(days=limits.ASIDE_DAYS)
    for day, key, path in waiting:
        if key in live or day >= oldest:
            continue
        if path in due:
            swept.expired += _done(swept, store.discard, path) is True
        else:
            swept.due.add(path)


class Janitor:
    """Runs `sweep` now and then every hour on a daemon thread; `close()` stops it."""

    def __init__(self, db: Database, root: Path, interval: float | None = None) -> None:
        self._db = db
        self._root = root
        self._interval = limits.JANITOR_INTERVAL_SECONDS if interval is None else interval
        self._told: dict[str, int] = {}  # what the log said last: no repeating every hour
        self._held_told = 0.0  # when it last said that it is stopped
        self._due: set[Path] = set()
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
            swept = sweep(self._db, self._root, startup=startup, due=self._due)
            self._due = swept.due
            self._tell(swept)
        except sqlite3.ProgrammingError:  # the database closed under us: shutting down
            self._stop.set()
        except Exception:
            self._due = set()  # two rounds in a row, or nothing goes for its age
            log.exception("uploads janitor failed")

    def _news(self, what: str, number: int) -> bool:
        """True when this number is not zero and not the one the log gave last."""
        before = self._told.get(what, 0)
        self._told[what] = number
        return number not in (0, before)

    def _tell(self, swept: Swept) -> None:
        folder = store.aside_dir(self._root)
        if swept.drafts:
            log.info(
                "uploads janitor: moved %d unsent files, over a day old, to %s",
                swept.drafts,
                folder,
            )
        if swept.returned:
            log.info("uploads janitor: %d files came back from %s", swept.returned, folder)
        if swept.moved:
            log.info(
                "uploads janitor: moved %d files the database does not know to %s",
                swept.moved,
                folder,
            )
        if swept.expired:
            log.info(
                "uploads janitor: removed %d files that were in %s for over %d days",
                swept.expired,
                folder,
                limits.ASIDE_DAYS,
            )
        if self._news("failed", swept.failed):
            log.warning(
                "uploads janitor: %d files could not be moved or removed and stay where they are"
                " (%s)",
                swept.failed,
                swept.why,
            )
        if self._news("aside", swept.aside):
            log.info(
                "uploads janitor: %s holds %d files (%.1f MB)",
                folder,
                swept.aside,
                swept.aside_bytes / limits.MIB,
            )
        now = time.monotonic()
        again = swept.held and now - self._held_told >= limits.HELD_AGAIN_SECONDS
        if self._news("held", swept.held) or again:
            self._held_told = now
            log.warning(
                "uploads janitor: STOPPED, nothing is cleaned up: the database does not know"
                " %d uploaded files (%.1f MB). Was an older backup put back? Then put the newer"
                " database back to keep these files. To go on without them, make the empty file %s:"
                " they then move aside and are removed after %d days.",
                swept.held,
                swept.held_bytes / limits.MIB,
                folder / LET_GO,
                limits.ASIDE_DAYS,
            )

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self._run_once()
