"""CL-878: a test world's calls that take the raw SQLite connection, through the one named door.

`Database.exclusive(reason)` holds the lock (and starts no SQL transaction), so a test says what it
needs from the connection here, never by naming the connection. `migrated` is the module's own
`migrate` read at call time: the conftest swaps in the template-copy one (CL-289), and a name
imported earlier would miss that."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from crewhub_loops.db import migrate as _runner
from crewhub_loops.db.connection import Database


def migrated(db: Database, directory: Path | None = None) -> int:
    """Run the migrations on a test's own database (from `directory` when given: an older install)."""
    with db.exclusive("a test world: its migration") as conn:
        return _runner.migrate(conn) if directory is None else _runner.migrate(conn, directory)


def on_conn[T](db: Database, call: Callable[..., T], *args: Any) -> T:
    """`call(conn, *args)` with the connection of a test's database, under its lock."""
    with db.exclusive("a test world: one call that takes the connection") as conn:
        return call(conn, *args)
