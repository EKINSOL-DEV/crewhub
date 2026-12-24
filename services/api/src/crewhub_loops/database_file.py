"""CL-964: the file of the database is gone, or another one stands in its place, while crewhub runs.

This process still has the real one open, so everything can still be read, until it stops. So the
admins hear it on every page and in the log, and a copy is made THROUGH that open connection, in a
new folder: nothing is ever written over. As long as it lasts a newer copy follows, because work
goes on.

The path is only looked at, never opened: to close a second handle on the same file would end the
locks SQLite holds on it."""

import errno
import hashlib
import logging
import os
import shutil
import sqlite3
import time
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, cast

from crewhub_loops import checked_copy
from crewhub_loops.db.connection import Database
from crewhub_loops.fault_record import outside
from crewhub_loops.timeutil import now_iso, utcnow

log = logging.getLogger(__name__)

LOOK_S = 30.0
COPY_S, AGAIN_S = 900.0, 300.0  # until a newer copy, and until the next try after a failed one
KEPT = 2  # copies of this one time, and as many of a database that is damaged
NAME = (
    "crewhub.db"  # with the list of its sum beside it, `crewhub service restore` takes the folder
)

FileId = tuple[int, int]
Made = tuple[Path, FileId]  # a folder of ours, and which one it was when it was made
Failed = Literal["full", "failed"]


@dataclass(frozen=True)
class Lost:
    """What the admins read. `folder`: the newest copy, made at `copied_at`."""

    kind: Literal["gone", "replaced"]
    since: str
    folder: str | None = None
    copied_at: str | None = None
    damaged: bool = False  # the database was damaged already, and so is its copy
    failed: Failed | None = None  # the last try


def file_id(path: str) -> FileId | None:
    """Which file stands there, or None when none does. Raises when it cannot be told."""
    try:
        found = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return found.st_dev, found.st_ino


def _disk(place: Path) -> int | None:
    try:
        return place.stat().st_dev
    except OSError:
        return None


class _Open:
    """The open connection for `checked_copy`, which closes what it reads from: not this one."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def backup(self, target: sqlite3.Connection, **how: Any) -> None:
        with self._db.exclusive("a copy of a database whose file is gone") as conn:
            conn.backup(target, **how)

    def execute(self, sql: str) -> sqlite3.Cursor:
        with self._db.exclusive("whether a database whose file is gone is whole") as conn:
            return conn.execute(sql)

    def close(self) -> None:
        pass


def _why(exc: BaseException) -> Failed:
    full = (
        getattr(exc, "errno", None) in (errno.ENOSPC, errno.EDQUOT)
        or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
    )
    return "full" if full else "failed"


class DatabaseFile:
    """`tick` belongs to one timer. `lost` is read by anybody."""

    def __init__(self, db: Database, *places: Path) -> None:
        """`places`: where a copy may go, the best one first. Only a folder that is there is used:
        what is left of a disk that went away is not filled, also not the empty folder it was
        mounted on."""
        self._db, self._places = db, tuple(dict.fromkeys(places))
        self._disks = {place: _disk(place) for place in self._places}
        self._ours = None if db.path == ":memory:" else file_id(db.path)
        self._before: tuple[FileId | None] | None = None  # what the last look found, when not ours
        self._next_copy = 0.0
        self._copies: list[Made] = []
        self._damaged: list[Made] = []
        self.lost: Lost | None = None

    def tick(self) -> None:
        if self._ours is None:
            return
        try:
            there = file_id(self._db.path)
        except OSError:  # it cannot be told: no alarm, and none is taken back
            return
        if there == self._ours:
            if self.lost is not None:
                log.warning("the file of the database is back in its place")
            self._before, self.lost, self._next_copy = None, None, 0.0
            self._copies, self._damaged = [], []
            return
        # Two looks must find the same: who renames a file is halfway for a moment.
        before, self._before = self._before, (there,)
        if before != (there,):
            return
        kind: Literal["gone", "replaced"] = "gone" if there is None else "replaced"
        if self.lost is None:
            self.lost = Lost(kind, now_iso())
            log.error(
                "THE FILE OF THE DATABASE IS %s: %s. Do not restart crewhub: it still has"
                " everything open, and a copy is made now",
                "GONE" if there is None else "ANOTHER ONE",
                self._db.path,
            )
        self.lost = replace(self.lost, kind=kind)
        if time.monotonic() >= self._next_copy:
            self._save(self.lost)

    def _save(self, lost: Lost) -> None:
        failed: Failed = "failed"
        for place in self._places:
            if not place.is_dir() or self._disks.get(place) not in (None, _disk(place)):
                continue
            try:
                self._room(place)
                folder, which, damaged = self._copy_into(place)
            except (OSError, sqlite3.Error, checked_copy.CopyFailed) as exc:
                failed = _why(exc)
                log.error("no copy of the database in %s: %s", place, type(exc).__name__)
                continue
            self.lost = replace(
                lost, folder=str(folder), copied_at=now_iso(), damaged=damaged, failed=None
            )
            self._next_copy = time.monotonic() + COPY_S
            log.error("a copy of the open database is in %s", folder)
            # Each kind for itself: a good copy never goes because of a damaged one.
            made = self._damaged if damaged else self._copies
            made.append((folder, which))
            self._drop_older(made)
            return
        self.lost = replace(lost, failed=failed)
        self._next_copy = time.monotonic() + AGAIN_S

    def _room(self, place: Path) -> None:
        """A copy that cannot fit does not fill the disk of everybody else first."""
        pages, size = (int(str(self._db.pragma(what))) for what in ("page_count", "page_size"))
        if shutil.disk_usage(place).free < pages * size:
            raise OSError(errno.ENOSPC, "no room for a copy")

    def _copy_into(self, place: Path) -> tuple[Path, FileId, bool]:
        outside()
        folder = place / f"crewhub-rescued-{utcnow().strftime('%Y%m%d-%H%M%S')}"
        folder.mkdir(mode=0o700)  # refuses a name that is there: nothing is written over
        try:
            which = os.lstat(folder)
            made = checked_copy.copy(
                Path(self._db.path),
                folder / NAME,
                if_damaged=folder / "damaged.db",
                read=lambda _: cast(sqlite3.Connection, _Open(self._db)),
            )
            with made.open("rb") as copy:
                total = hashlib.file_digest(copy, "sha256").hexdigest()
            (folder / "SHA256SUMS").write_text(f"{total}  {made.name}\n")
        except BaseException:
            for name in (NAME, "damaged.db", "SHA256SUMS"):
                (folder / name).unlink(missing_ok=True)
            with suppress(OSError):
                folder.rmdir()
            raise
        return folder, (which.st_dev, which.st_ino), made.name != NAME

    def _drop_older(self, copies: list[Made]) -> None:
        """Only what this process made this time, and only after a newer one of the same kind.
        What somebody moved stays, also when a link stands in its place."""
        outside()
        while len(copies) > KEPT:
            old, ours = copies.pop(0)
            try:
                found = os.lstat(old)
                if (found.st_dev, found.st_ino) != ours:
                    log.warning("an older copy was moved, so it is not removed: %s", old)
                    continue
                for name in (NAME, "damaged.db", "SHA256SUMS"):
                    (old / name).unlink(missing_ok=True)
                old.rmdir()
            except OSError:
                log.warning("an older copy could not be removed: %s", old)
