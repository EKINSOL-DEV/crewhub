"""CL-962: copies from before the database of now, for whoever finds a page that asks to set up
crewhub anew while their work was here. A copy older than this database can only be of an earlier
one. Its name says when it was made, so nothing is opened: only an empty one is left out."""

import re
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


def _made(folder: Path, names: re.Pattern[str]) -> list[str]:
    """When each copy in a folder was made. One that is a folder has its database inside."""
    made = []
    with suppress(OSError):  # not there, or not ours to read
        for path in folder.iterdir():
            if found := names.fullmatch(path.name):
                with suppress(OSError):
                    file = path if path.suffix else path / "crewhub.db"
                    if file.is_file() and file.stat().st_size:
                        made.append("{}-{}-{}T{}:{}:{}".format(*found.groups()))
    return made


def newest_day(db: Database, state_dir: Path) -> str | None:
    """The day (UTC) of the newest one, as `2026-11-20`."""
    row = db.query_one("SELECT created_at FROM principals WHERE id = 'system'")
    if row is None:
        return None
    folders = [state_dir / "backup"]
    if state_dir.name == "state":  # the installed service and the desktop app: beside it
        folders.append(state_dir.parent / "backup")
    made = [moment for folder in folders for moment in _made(folder, _COPY)]
    made += _made(state_dir, _RESCUED)
    with suppress(RuntimeError):  # no home folder. A copy goes there when that disk is full
        made += _made(Path.home(), _RESCUED)
    earlier = [moment for moment in made if moment < str(row["created_at"])[:19]]
    return max(earlier)[:10] if earlier else None
