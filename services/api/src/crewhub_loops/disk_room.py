"""CL-963: the room on the disks with crewhub's data. An admin is warned while there is still some:
on a full disk nobody can sign in, and no change is saved."""

import logging
import sqlite3
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from crewhub_loops.fault_record import is_full
from crewhub_loops.settings import Settings

log = logging.getLogger(__name__)

LOOK_S, AGAIN_S = 30.0, 86400.0  # between two looks, and between two lines in the log
OVER = 1.2  # it is over with this much more than the limit, so it does not jump on and off
NOTHING_LEFT = 1 << 20  # SQLite cannot open a database with less, and calls that a disk error

FreeBytes = Callable[[Path], int]


def free_bytes(folder: Path) -> int:
    from crewhub_loops.uploads import (
        store,  # noqa: PLC0415 - a start looks before it loads all that
    )

    return store.free_bytes(folder)


def _fullest(folders: Iterable[Path], free_bytes: FreeBytes) -> tuple[int, Path] | None:
    left: list[tuple[int, Path]] = []
    for folder in folders:
        try:
            left.append((free_bytes(folder), folder))
        except OSError:
            continue
    return min(left, key=lambda one: one[0], default=None)


def is_why(
    fault: BaseException, folders: Iterable[Path], *, free_bytes: FreeBytes = free_bytes
) -> bool:
    """Whether a start failed because one of these folders has no room. An error of the database
    counts only when the disk has nothing left."""
    if (fullest := _fullest(folders, free_bytes)) is None:
        return False
    nothing = isinstance(fault, sqlite3.OperationalError) and fullest[0] < NOTHING_LEFT
    return nothing or is_full(fault)


def of(settings: Settings) -> tuple[Path, ...]:
    """The folders a start writes in."""
    return (
        settings.db_path.parent,
        settings.state_dir,
        settings.uploads_dir,
        settings.socket_path.parent,
        Path(tempfile.gettempdir()),
    )


def sentence(
    folders: Sequence[Path], *, unchanged: bool, free_bytes: FreeBytes = free_bytes
) -> str:
    """It names the fullest of the folders."""
    fullest = _fullest(folders, free_bytes)
    folder = fullest[1] if fullest else folders[0]
    nothing = " Nothing was changed." if unchanged else ""
    return (
        f"crewhub does not start: there is no room left in {folder}.{nothing}"
        " Free some space there and start again."
    )


@dataclass(frozen=True)
class Low:
    """What the admins read. `free`: bytes, on the fullest disk that is low."""

    free: int
    database: bool  # the database stands on a disk that is low
    uploads_refused: bool
    no_room_for_copy: bool


class DiskRoom:
    """`tick` belongs to one timer. `low` is read by anybody."""

    def __init__(
        self,
        database: Path | None,
        uploads: Path,
        *,
        free_bytes: FreeBytes = free_bytes,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`database`: None for one in memory."""
        self._database, self._uploads = database, uploads
        self._free_bytes, self._clock = free_bytes, clock
        self._next_look = self._next_line = 0.0
        self.low: Low | None = None

    def tick(self) -> None:
        if self._clock() < self._next_look:
            return
        self._next_look = self._clock() + LOOK_S
        try:
            low = self._look()
        except OSError:  # it cannot be told: what was known stays
            return
        before, self.low = self.low, low
        if low is None:
            if before is not None:
                log.warning("There is room again on the disk with crewhub's data")
        elif before is None or self._clock() >= self._next_line:
            self._next_line = self._clock() + AGAIN_S
            log.warning(
                "The disk with crewhub's data is almost full: %d MB left (database %s, uploads %s)",
                low.free >> 20,
                self._database,
                self._uploads,
            )

    def _look(self) -> Low | None:
        from crewhub_loops.uploads import limits  # noqa: PLC0415

        more = OVER if self.low is not None else 1.0
        uploads = self._free_bytes(self._uploads)
        low = [uploads] if uploads < limits.MIN_FREE_BYTES * more else []
        beside = no_copy = False
        if self._database is not None:
            free, copy = self._free_bytes(self._database.parent), 2 * self._size(self._database)
            beside = free < max(limits.MIN_FREE_BYTES, copy) * more
            no_copy = free < copy
            low += [free] if beside else []
        if not low:
            return None
        return Low(min(low), beside, uploads < limits.MIN_FREE_BYTES, no_copy)

    @staticmethod
    def _size(database: Path) -> int:
        log_file = database.with_name(database.name + "-wal")
        return sum(f.stat().st_size for f in (database, log_file) if f.exists())
