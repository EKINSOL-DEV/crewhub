"""One checked copy of a SQLite database, for a start after a half update (`clients/
source_runtime.py`) and for the start that migrates. Standard library only: the first one loads
this FILE from `source/`, because the installed program may be incomplete then."""

import os
import sqlite3
import sys
import time
from pathlib import Path

TMP = ".copy-in-progress.tmp"
LOCKED_S = 30


class CopyFailed(Exception):  # noqa: N818
    """The database is good and its copy is not."""


class Damaged(Exception):  # noqa: N818
    """The database was damaged already."""


def is_whole(conn: sqlite3.Connection) -> bool:
    try:
        return bool(conn.execute("PRAGMA integrity_check(1)").fetchone()[0] == "ok")
    except sqlite3.DatabaseError as exc:
        if exc.sqlite_errorcode & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return False
        raise  # busy or unreadable is not damage


def read_only(database: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True, timeout=5)


def _remove_half(folder: Path) -> None:
    for end in ("", "-journal", "-wal", "-shm"):
        (folder / (TMP + end)).unlink(missing_ok=True)


def _to_disk(path: Path) -> None:
    if sys.platform == "win32":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def copy(database: Path, final: Path, *, if_damaged: Path | None = None) -> Path:
    """Copy `database` to `final` (0600). Until it is checked and on the disk it has one fixed
    other name in the same folder, which the next try removes: half a copy never looks good and
    never piles up. The caller keeps a second copy away (a lock). Damage in the database itself
    raises `Damaged`, or makes the copy under the name `if_damaged`."""
    tmp = final.parent / TMP
    locked_since: float | None = None

    def waiting(status: int, _remaining: int, _total: int) -> None:
        # Python itself tries again for ever. A copy that goes on is never stopped here.
        nonlocal locked_since
        if status not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            locked_since = None
        elif locked_since is None:
            locked_since = time.monotonic()
        elif time.monotonic() - locked_since > LOCKED_S:
            raise TimeoutError(f"another program keeps the database locked, for {LOCKED_S} s now")

    _remove_half(final.parent)
    try:
        tmp.touch(mode=0o600, exist_ok=False)
        source, target = read_only(database), sqlite3.connect(tmp)
        try:
            source.backup(target, progress=waiting)
            if is_whole(target):
                target.execute("PRAGMA journal_mode = DELETE")  # one file: put back by a plain copy
            elif is_whole(source):
                raise CopyFailed
            elif if_damaged is None:
                raise Damaged
            else:
                final = if_damaged
        finally:
            target.close()
            source.close()
        _to_disk(tmp)
        tmp.replace(final)
        _to_disk(final.parent)
    except BaseException:
        _remove_half(final.parent)
        raise
    return final
