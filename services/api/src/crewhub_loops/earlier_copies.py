"""CL-962: copies from before the database of now, for whoever finds a page that asks to set up
crewhub anew while their work was here. A copy older than this database can only be of an earlier
one. Its name says when it was made, so nothing is opened."""

import re
from pathlib import Path

from crewhub_loops.db.connection import Database

# Every way of installing (all UTC): the copy command, before an update, daily, the desktop app
_COPY = re.compile(
    r"(?:crewhub-|(?:kept-\d+-)?before-.*-|state-|crewhub-backup-.*-)"
    r"(\d{4})(\d\d)(\d\d)[T-](\d\d)(\d\d)(\d\d)(?:Z\.db|-daily|Z\.tar)"
)


def newest_day(db: Database, state_dir: Path) -> str | None:
    """The day (UTC) of the newest one, as `2026-11-20`."""
    row = db.query_one("SELECT created_at FROM principals WHERE id = 'system'")
    if row is None:
        return None
    folders = [state_dir / "backup"]
    if state_dir.name == "state":  # the installed service and the desktop app: beside it
        folders.append(state_dir.parent / "backup")
    made = []
    for folder in folders:
        try:
            names = [path.name for path in folder.iterdir()]
        except OSError:  # not there, or not ours to read
            continue
        for name in names:
            if found := _COPY.fullmatch(name):
                made.append("{}-{}-{}T{}:{}:{}".format(*found.groups()))
    earlier = [moment for moment in made if moment < str(row["created_at"])[:19]]
    return max(earlier)[:10] if earlier else None
