"""One checked copy of a SQLite database, for a start after a half update (`clients/
source_runtime.py`) and for the start that migrates. Standard library only: the first one loads
this FILE from `source/`, because the installed program may be incomplete then."""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from collections.abc import (
    Callable,
    Sequence,
)
from pathlib import Path

OTHERS_KEPT = 2  # of each other database
TMP = ".copy-in-progress.tmp"
LOCKED_S = 30
# SQLite's own numbers: Python has names for them, and the code on an error, only since 3.11
BUSY, LOCKED, CORRUPT, NOTADB = 5, 6, 11, 26


class CopyFailed(Exception):  # noqa: N818
    """The database is good and its copy is not."""


class Damaged(Exception):  # noqa: N818
    """The database was damaged already."""


def is_whole(conn: sqlite3.Connection) -> bool:
    try:
        return bool(conn.execute("PRAGMA integrity_check(1)").fetchone()[0] == "ok")
    except sqlite3.DatabaseError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 0xFF in (CORRUPT, NOTADB):
            return False
        raise  # busy or unreadable is not damage, and without a code nobody knows


def read_only(database: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True, timeout=5)


def born(copy: Path) -> str | None:
    """When the database in this closed copy was made: its first migration wrote that, and it says
    WHICH database it is, also after a copy is put back. None: it cannot be read."""
    try:
        conn = sqlite3.connect(f"{copy.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
        try:
            row = conn.execute("SELECT created_at FROM principals WHERE id = 'system'").fetchone()
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return None
    return str(row[0]) if row and row[0] else None


def spare(copies: Sequence[tuple[Path, str | None]], ours: str | None, keep: int) -> list[Path]:
    """Which of these copies (path, `born`; the oldest first) can go: of our database all but the
    newest `keep`. Of each other one the newest two always stay, and older ones go one by one, only
    where new copies need the place. One that does not say which database it is stays, and beside
    such a database everything stays."""
    of: dict[str, list[Path]] = {}
    for path, birth in copies:
        if birth is not None and ours is not None:
            of.setdefault(birth, []).append(path)
    gone = of.pop(ours or "", [])[:-keep]
    too_many = sum(b is not None for _, b in copies) - len(gone) - keep
    rest = {p for all_of in of.values() for p in all_of[:-OTHERS_KEPT]}
    return gone + [p for p, _ in copies if p in rest][: max(0, too_many)]


def _of_one(said: str) -> str:
    """The same sentence about one."""
    for many, one in (
        ("copies", "copy"),
        ("do not say", "does not say"),
        ("they are of", "it is of"),
        ("are kept", "is kept"),
        ("emove them", "emove it"),
        ("need them", "need it"),
    ):
        said = said.replace(many, one)
    return said


def about_others(copies: Sequence[tuple[Path, str | None]], ours: str | None) -> str:
    """One sentence on the copies of other databases, or nothing."""
    others = [(path, birth) for path, birth in copies if birth is None or birth != ours]
    if not others:
        return ""
    room = sum(path.stat().st_size for path, _ in others) / 1e6
    good = [(path.name, b) for path, b in others if "damaged-" not in path.name]
    older = [name for name, birth in good if birth and ours and birth < ours]
    if all(birth is None for _, birth in others):
        said = (
            f"{len(others)} copies do not say which database they are of and are kept"
            f" ({room:.1f} MB). Remove them yourself when you no longer need them."
        )
    elif not older:
        said = (
            f"{len(others)} copies of another database are kept ({room:.1f} MB). Remove them"
            " yourself when you no longer need them."
        )
    else:
        said = (
            f"{len(others)} copies of another, older database are kept ({room:.1f} MB), the newest"
            f" is {older[-1]}. The database of now was made on {str(ours)[:10]}. Is your work gone?"
            " Then put that copy back: the commands with COPY.db in docs/install-source.md do that"
            " (with Docker: docs/compose.md). First copy your uploads folder to a safe place. Did"
            " you begin anew yourself? Then remove them when you no longer need them."
        )
    return _of_one(said) if len(others) == 1 else said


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


def copy(
    database: Path,
    final: Path,
    *,
    if_damaged: Path | None = None,
    read: Callable[[Path], sqlite3.Connection] | None = None,
) -> Path:
    """Copy `database` to `final` (0600). Until it is checked and on the disk it has one fixed
    other name in the same folder, which the next try removes: half a copy never looks good and
    never piles up. The caller keeps a second copy away (a lock). Damage in the database itself
    raises `Damaged`, or makes the copy under the name `if_damaged`."""
    tmp = final.parent / TMP
    locked_since: float | None = None

    def waiting(status: int, _remaining: int, _total: int) -> None:
        # Python itself tries again for ever. A copy that goes on is never stopped here.
        nonlocal locked_since
        if status not in (BUSY, LOCKED):
            locked_since = None
        elif locked_since is None:
            locked_since = time.monotonic()
        elif time.monotonic() - locked_since > LOCKED_S:
            raise TimeoutError(f"another program keeps the database locked, for {LOCKED_S} s now")

    _remove_half(final.parent)
    try:
        tmp.touch(mode=0o600, exist_ok=False)
        source, target = (read or read_only)(database), sqlite3.connect(tmp)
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
