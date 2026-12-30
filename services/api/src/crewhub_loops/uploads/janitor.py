"""Unbound drafts, stale temp files and files the database does not know: at start-up and hourly.

CL-931: after an older backup is put back, the database does not know the files that were added
after it. So a file is never removed because its row is missing or is an old draft again: it moves
to `.aside` first and comes back by itself when the database knows it again. Only a file whose row
says that a person deleted it is removed at once.

CL-962: beside a database that was made anew because the right one was gone, nothing is known.
Then the clean-up stops and says so (`_doubt`), however few the files are.
"""

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from crewhub_loops.db.connection import Database
from crewhub_loops.timeutil import iso_after, parse_iso, utcnow
from crewhub_loops.uploads import limits, store

log = logging.getLogger(__name__)

LET_GO = "LET-GO"  # an empty file with this name in `.aside`: a person lets a stopped sweep go on
LET_GO_AT = "LET-GO-INTAKE"  # beside it: its time is when that was last done, for Intake's files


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
    held: int = 0  # files without a row, when `doubt` stopped it: nothing was moved or removed
    held_bytes: int = 0
    doubt: str = ""
    # The answer for the clean-up of Intake: from this day at the earliest its days in `.aside`
    # count. None: this round was stopped or did not get here: nothing goes, files only come back.
    since: date | None = None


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


def _let_go_day(swept: Swept, path: Path, *, now: bool) -> date | None:
    """When a person last let a stopped clean-up go on. None: that cannot be told, and why."""
    try:
        if now:
            path.touch()
        return datetime.fromtimestamp(path.stat().st_mtime, UTC).date()
    except (OSError, ValueError, OverflowError) as exc:
        if isinstance(exc, FileNotFoundError) and not now:
            return date.min
        swept.failed += 1
        swept.why = f"{path.name}: {getattr(exc, 'strerror', None) or exc}"
        return None


def _born(db: Database) -> datetime:
    """When this database was made: its first migration writes this row, and nothing changes it."""
    row = db.query_one("SELECT created_at FROM principals WHERE id = 'system'")
    return parse_iso(row["created_at"]) if row else datetime.min.replace(tzinfo=UTC)


def _doubt(
    live: Collection[str], unknown: list[Path], older: set[Path]
) -> tuple[str, Collection[Path]]:
    """Why these files may well belong to another database, and which files. Empty: no doubt."""
    # (A file of less than an hour can be the first upload, its row not yet written.)
    if not live and any(_age(path) >= limits.STALE_TMP_SECONDS for path in unknown):
        why = "the database knows no uploaded file at all, and there are %d (%.1f MB)"
        return why, {*unknown, *older}
    if older:
        why = "%d uploaded files (%.1f MB) are older than the database, which does not know them"
        return why, older
    if len(unknown) > limits.MAX_UNKNOWN_FILES:
        return "the database does not know %d uploaded files (%.1f MB)", unknown
    return "", ()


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
    asked = let_go.is_file()
    since = _let_go_day(swept, let_go.with_name(LET_GO_AT), now=asked)
    going_on = asked and since is not None  # first its day is written, or nobody goes on
    unknown = [path for key, path in stored if key not in live]
    born = _born(db)
    # What LET-GO allowed for files older than the database stays, for this one database only.
    let_older_go = let_go.with_name(f"{LET_GO}-{born:%Y%m%dT%H%M%S}")
    # A move keeps the time of a file; a copy may not, but its key still has the month.
    older = {
        path
        for key, path in [*stored, *((key, path) for _, key, path in waiting)]
        if key not in live
        and (key[:7] < f"{born:%Y/%m}" or time.time() - _age(path) < born.timestamp())
        and not let_older_go.is_file()
    }
    swept.doubt, held = _doubt(live, unknown, older)
    if held and not going_on:
        swept.held, swept.held_bytes = len(held), sum(map(_size, held))
        _done(swept, store.ensure_aside, root)  # so that a person can put LET-GO in it
    else:
        if going_on and older:
            today = utcnow().date()
            anew = [  # the days of those that are aside already begin now
                _done(swept, store.set_aside_anew, root, key, path, today)
                for day, key, path in waiting
                if path in older and day != today
            ]
            if False not in anew:  # only then: without this name they stay
                _done(swept, let_older_go.touch)
        _tidy(db, root, swept, stored, waiting, live, due, going_on=going_on)
        swept.since = since
        if asked and sum(path.exists() for path in unknown) <= limits.MAX_UNKNOWN_FILES:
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
        self._since: date | None = None  # the last round's answer for Intake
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
        self._since = None
        try:
            swept = sweep(self._db, self._root, startup=startup, due=self._due)
            self._due = swept.due
            self._since = swept.since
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
                f"uploads janitor: STOPPED, nothing is cleaned up: {swept.doubt}. Was an older"
                " backup put back, or did crewhub start with a new, empty database? Then put the"
                " right database back to keep these files. To go on without them, make the empty"
                " file %s: they then move aside and are removed after %d days.",
                swept.held,
                swept.held_bytes / limits.MIB,
                folder / LET_GO,
                limits.ASIDE_DAYS,
            )

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self._round()

    def _round(self) -> None:
        """Every hour. Not at the start: the storage of Intake is verified after that."""
        from crewhub_loops.uploads import intake_janitor

        self._run_once()
        intake_janitor.clean(self._db, self._root, self._since)
