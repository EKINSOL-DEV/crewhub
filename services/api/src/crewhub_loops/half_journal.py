"""CL-962: a `-journal` that a start left when it was cut off. SQLite takes that half change back by
itself, as soon as somebody opens the database to write, and it does not see whether the journal
belongs to this file. Beside another copy that was put in place it damages that copy, or empties it.

So nobody opens such a database to write before this looked. The one change that crewhub ever makes
with a `-journal` is that of a file to the WAL mode, and it changes nothing but a few numbers in the
header. That is what is asked here, on a copy: is the file the same afterwards, but for those
numbers? If not, or if it cannot be tried: refuse, and touch nothing."""

import hashlib
import logging
import re
import shutil
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path

from crewhub_loops.checked_copy import _to_disk, read_only
from crewhub_loops.db.connection import Database
from crewhub_loops.fault_record import outside
from crewhub_loops.migration_copy import BackupGateRefused
from crewhub_loops.settings import Settings

log = logging.getLogger(__name__)

MAGIC = b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7"  # how every journal begins (SQLite's file format, 3)
# in the first page: the mode, the change counter, and the two numbers that follow the counter
NUMBERS = ((18, 20), (24, 28), (92, 100))
FOLDER = ".half-journal-"  # while the database itself is not touched yet
KEPT = "half-journal-kept-"  # from there on: the copy in it can be the only good one
OURS = re.compile(re.escape(FOLDER) + "[a-z0-9_]{8}")  # what mkdtemp makes of it, and nothing else


def journal_of(database: Path) -> Path:
    real = database.resolve()  # SQLite puts it beside the file itself, not beside a link to it
    return real.with_name(f"{real.name}-journal")


def is_half(database: Path) -> bool:
    """Whether SQLite would take a change back when somebody opens this to write. It says so itself,
    and not about the journal of a program that is at work now."""
    if not journal_of(database).exists():
        return False
    try:
        with closing(read_only(database)) as conn:
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.Error as exc:
        return getattr(exc, "sqlite_errorcode", 0) == sqlite3.SQLITE_READONLY_ROLLBACK
    return False


def of_a_first_start(database: Path) -> bool:
    """There was nothing in the database before the change, and there is no table in it now: a first
    start that was cut off. Nothing can get lost. Both are asked: beside a copy that was put in
    place the same journal would empty it."""
    try:
        with open(journal_of(database), "rb") as handle:
            head = handle.read(20)
    except OSError:  # the copy aside will say it
        return False
    if len(head) < 20 or head[:8] != MAGIC or head[16:20] != b"\0\0\0\0":  # pages it had before
        return False
    outside()
    try:
        with closing(
            sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
        ) as conn:
            return conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() is None
    except sqlite3.Error:
        return False


def _digest(path: Path) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _same(one: Path, two: Path) -> bool:
    """The same bytes, but for the numbers in the header."""
    if one.stat().st_size != two.stat().st_size:
        return False
    with open(one, "rb") as a, open(two, "rb") as b:
        first = True
        while True:
            x, y = bytearray(a.read(1 << 20)), bytearray(b.read(1 << 20))
            if first:
                for start, end in NUMBERS:
                    x[start:end] = y[start:end] = bytes(end - start)
                first = False
            if x != y:
                return False
            if not x:
                return True


def _copy(database: Path, into: Path) -> Path:
    """The database and its journal together, on the disk, and read again."""
    outside()
    into.mkdir(mode=0o700)
    for source in (database, journal_of(database)):
        target = into / source.name
        shutil.copyfile(source, target)
        _to_disk(target)
        if _digest(source) != _digest(target):
            raise OSError(f"the copy of {source.name} is not the same as the file")
    for place in (into, into.parent):
        _to_disk(place)
    return into / database.name


def _open_and_close(database: Path) -> None:
    Database(database, must_exist=True).close()


def _does_not_fit(database: Path) -> BackupGateRefused:
    journal = journal_of(database).name
    return BackupGateRefused(
        f"migrations: REFUSED: {journal} lies beside {database.resolve()} and does not fit it: it"
        " is a change that was cut off, and taking it back would change what is in the database."
        " Nothing was changed. Did you put a copy in place? Then this file belongs to the one"
        f" before it: move {journal} to another folder and start again. If not, move both to"
        " another folder and put a copy back."
    )


def why_not(settings: Settings) -> str | None:
    """For who does not hold the lock, a command: only what a first start left goes on."""
    path = settings.db_path
    if not is_half(path) or of_a_first_start(path):
        return None
    return (
        f"the last start was cut off while it changed {path}, and only a start can take that back."
        " Nothing was changed. Start crewhub first."
    )


def take_back(settings: Settings) -> None:
    """Only for who holds the lock of the data folder. Afterwards no half change is there."""
    path = settings.db_path
    _take_away_what_is_not_needed(settings)
    _name_what_stayed(path)
    if not is_half(path) or of_a_first_start(path):
        return
    real = path.resolve()
    wal = real.with_name(f"{real.name}-wal")
    if wal.exists() and wal.stat().st_size:  # one of the two is of another file
        raise _does_not_fit(path)
    outside()
    try:
        folder = Path(tempfile.mkdtemp(prefix=FOLDER, dir=real.parent))
    except OSError as exc:
        raise _no_copy(path, exc) from exc
    keep = False
    try:
        try:
            aside = _copy(real, folder / "aside")
            trial = _copy(real, folder / "trial")
        except OSError as exc:
            raise _no_copy(path, exc) from exc
        try:
            _open_and_close(trial)
        except (sqlite3.Error, RuntimeError) as exc:
            raise _does_not_fit(path) from exc
        if not _same(trial, aside):
            raise _does_not_fit(path)
        try:
            folder = folder.rename(folder.with_name(KEPT + folder.name.removeprefix(FOLDER)))
            # Also after a power cut the name says what is in it. BEFORE the database is touched:
            # the next start may take a folder with the first name away.
            _to_disk(real.parent)
        except OSError as exc:
            raise _no_copy(path, exc) from exc
        aside, keep = folder / "aside" / real.name, True  # until it is good, or put back
        try:
            _open_and_close(real)
            good = _same(real, aside)
        except (sqlite3.Error, RuntimeError, OSError):
            good = False
        if not good:
            try:
                _put_back(real, aside)
            except OSError as exc:
                raise BackupGateRefused(
                    f"migrations: REFUSED: a change that was cut off does not fit {real}, and the"
                    f" database could not be put back as it was ({exc.strerror or exc}). It stands,"
                    f" with its journal, in {aside.parent}. Do not start crewhub: copy both files"
                    f" from there back to {real.parent} first."
                ) from exc
            keep = False
            raise _does_not_fit(path)
        keep = False
    finally:
        if not keep:
            shutil.rmtree(folder, ignore_errors=True)


def _take_away_what_is_not_needed(settings: Settings) -> None:
    """A start that was killed before it touched the database leaves its folder with the first name.
    It goes only when every byte of the copy in it also stands in the database and the journal of
    now: else it can be the only good one. Only in the folder that the lock is of (beside a file
    that a link goes to another crewhub can be at work), never the folder with the second name."""
    place = settings.db_path.resolve().parent
    if place != settings.state_dir.resolve():
        return
    for left in sorted(place.glob(f"{FOLDER}*")):
        if not OURS.fullmatch(left.name):
            continue
        try:
            info = left.lstat()  # a link is no folder
            ours = stat.S_ISDIR(info.st_mode) and info.st_dev == place.stat().st_dev
            if ours and _still_there(left, place):
                outside()
                shutil.rmtree(left)
                log.info("Removed %s, a copy that a start left when it was cut off.", left)
        except OSError:  # it stays, and is named
            continue


def _still_there(left: Path, place: Path) -> bool:
    """Whether every byte of `aside`, whole or cut off halfway, also stands in the file beside the
    folder. `trial` is not asked: it is made after `aside`, from the same files, and changed."""
    parts = {part.name for part in left.iterdir()}
    if "aside" not in parts:
        return not parts  # cut off before the first copy
    return parts <= {"aside", "trial"} and all(
        _begins_with(place / copy.name, copy) for copy in (left / "aside").iterdir()
    )


def _begins_with(whole: Path, copy: Path) -> bool:
    with open(whole, "rb") as a, open(copy, "rb") as b:
        while part := b.read(1 << 20):
            if a.read(len(part)) != part:
                return False
    return True


def _name_what_stayed(database: Path) -> None:
    """A start that was killed while it did this leaves its folder. What is still there is named."""
    folder = database.resolve().parent
    for left in sorted(folder.glob(f"{FOLDER}*")):
        log.warning(
            "A start that was cut off left a copy of the database in %s. Look first whether"
            " everything is there in crewhub; only then remove that folder.",
            left,
        )
    for left in sorted(folder.glob(f"{KEPT}*")):
        log.warning(
            "A start that was cut off left the database as it was before, with its journal, in %s."
            " Look first whether everything is there in crewhub; only then remove that folder.",
            left / "aside",
        )


def _put_back(real: Path, aside: Path) -> None:
    """The journal first: without it the file could be taken for a whole one. Copied, not moved: cut
    off halfway, the folder still holds both; and a hard link gets it back under its other name."""
    outside()
    for source, target in ((journal_of(aside), journal_of(real)), (aside, real)):
        shutil.copyfile(source, target)
        _to_disk(target)


def _no_copy(database: Path, exc: OSError) -> BackupGateRefused:
    return BackupGateRefused(
        f"migrations: REFUSED: the last start was cut off while it changed {database}. Before that"
        f" is taken back, crewhub makes a copy of it, and that did not work"
        f" ({exc.strerror or exc}). Nothing was changed. Is the disk full, or may this user not"
        " read or write there? Solve that and start again."
    )
