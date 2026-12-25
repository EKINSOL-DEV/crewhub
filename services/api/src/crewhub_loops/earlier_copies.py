"""CL-962: copies from before the database of now, for whoever finds a page that asks to set up
crewhub anew while their work was here. A copy older than this database can only be of an earlier
one. Its name says when it was made. What holds no work is left out: an empty file, and a database
without an account, which a night after an empty start leaves too."""

import re
import sqlite3
from contextlib import suppress
from pathlib import Path

from crewhub_loops.db.connection import Database

# Every way of installing (all UTC): the copy command, before an update, daily, the desktop app,
# and what crewhub saved itself when the file of the database was gone while it ran
_COPY = re.compile(
    r"(?:crewhub-|(?:kept-\d+-)?before-.*-|state-|crewhub-backup-.*-)"
    r"(\d{4})(\d\d)(\d\d)[T-](\d\d)(\d\d)(\d\d)(?:Z\.db|-daily|Z(?:-\d+)?\.tar)"
)
_RESCUED = re.compile(r"crewhub-rescued-(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)")


def _no_account(copy: Path) -> bool:
    """Only when it says so itself. An archive is not opened, and one that cannot be read counts:
    better a copy too many on the page than none for whoever lost their work."""
    if copy.suffix != ".db":
        return False
    try:
        conn = sqlite3.connect(f"{copy.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
        try:
            return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return False


def _made(folder: Path, names: re.Pattern[str]) -> list[tuple[str, Path]]:
    """Each copy in a folder and when it was made. One that is a folder has its database inside."""
    made = []
    with suppress(OSError):  # not there, or not ours to read
        for path in folder.iterdir():
            if found := names.fullmatch(path.name):
                with suppress(OSError):
                    file = path if path.suffix else path / "crewhub.db"
                    if file.is_file() and file.stat().st_size:
                        made.append(("{}-{}-{}T{}:{}:{}".format(*found.groups()), file))
    return made


def newest_day(db: Database, state_dir: Path) -> str | None:
    """The day (UTC) of the newest one, as `2026-11-20`."""
    row = db.query_one("SELECT created_at FROM principals WHERE id = 'system'")
    if row is None:
        return None
    folders = [state_dir / "backup"]
    if state_dir.name == "state":  # the installed service and the desktop app: beside it
        folders.append(state_dir.parent / "backup")
    made = [copy for folder in folders for copy in _made(folder, _COPY)]
    made += _made(state_dir, _RESCUED)
    with suppress(RuntimeError):  # no home folder. A copy goes there when that disk is full
        made += _made(Path.home(), _RESCUED)
    for moment, copy in sorted(made, reverse=True):
        if moment < str(row["created_at"])[:19] and not _no_account(copy):
            return moment[:10]
    return None
