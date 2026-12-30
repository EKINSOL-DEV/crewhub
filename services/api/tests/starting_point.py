"""One starting point for many tests: a preparation runs once, through the product as before, and
every later test gets a copy of the database it left. What the preparation leaves outside the
database (a file, a counter, a cookie) is the fixture's own to put back."""

import re
import sqlite3
from collections.abc import Callable

from crewhub_loops.db.connection import Database

# what is another one each time and says nothing about what was made: a time, a token, a password
_OTHER_EACH_TIME = re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+Z|\b[0-9a-f]{64}\b|\$argon2[^']+")


def _rows(db: Database) -> dict[str, str]:
    """Every row of every table (about 2 ms), so a changed row is seen as well as a new one."""
    names = [str(r["name"]) for r in db.query("SELECT name FROM sqlite_schema WHERE type='table'")]
    found = {name: [tuple(row) for row in db.query(f'SELECT * FROM "{name}"')] for name in names}  # noqa: S608
    return {name: _OTHER_EACH_TIME.sub("", repr(rows)) for name, rows in found.items() if rows}


class StartingPoint[T]:
    """Kept by the module that makes it. `of` is what it belongs to (an app that lives longer than
    a test): another one prepares again. A preparation that fails is not kept."""

    def __init__(self) -> None:
        self._kept: tuple[object, dict[str, str], sqlite3.Connection, T] | None = None

    def reach(self, db: Database, prepare: Callable[[], T], *, of: object = None) -> T:
        """What `prepare` returned the first time; the database is as it was right after."""
        before = _rows(db)
        if self._kept is not None and self._kept[0] is of:
            _, was, copy, made = self._kept
            other = sorted(t for t in {*before, *was} if before.get(t) != was.get(t))
            assert not other, f"not what the copy was made from, it would take this away: {other}"
            with db.exclusive("a test world: its starting point put in place") as conn:
                copy.backup(conn)
            return made
        made = prepare()
        copy = sqlite3.connect(":memory:", check_same_thread=False)
        with db.exclusive("a test world: the copy of its starting point") as conn:
            conn.backup(copy)
        self._kept = (of, before, copy, made)
        return made


def same_login(kept: object, fresh: object) -> None:
    """The login of `kept` for a client of this test: the copy of the database knows that one."""
    fresh.cookies.clear()  # type: ignore[attr-defined]
    fresh.cookies.update(kept.cookies)  # type: ignore[attr-defined]
    fresh.password = kept.password  # type: ignore[attr-defined]
