"""One starting point for many tests: a preparation runs once, through the product as before, and
every later test gets a copy of the database it left. What the preparation leaves outside the
database (a file, a counter, a cookie) is the fixture's own to put back."""

import sqlite3
from collections.abc import Callable

from crewhub_loops.db.connection import Database

_FROM = """SELECT (SELECT group_concat(id) FROM (SELECT id FROM principals ORDER BY id)),
 (SELECT count(*) FROM projects), (SELECT count(*) FROM tickets), (SELECT count(*) FROM events)"""


class StartingPoint[T]:
    """Kept by the module that makes it. `of` is what it belongs to (an app that lives longer than
    a test): another one prepares again. A preparation that fails is not kept."""

    def __init__(self) -> None:
        self._kept: tuple[object, tuple[object, ...], sqlite3.Connection, T] | None = None

    def reach(self, db: Database, prepare: Callable[[], T], *, of: object = None) -> T:
        """What `prepare` returned the first time; the database is as it was right after."""
        [before] = [tuple(row) for row in db.query(_FROM)]
        if self._kept is not None and self._kept[0] is of:
            _, was, copy, made = self._kept
            assert before == was, "something was made before this: the copy would take it away"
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
