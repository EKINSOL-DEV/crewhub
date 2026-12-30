"""CL-878: the ONE test file allowed to name `Database._shared_conn` (`tests/test_database_door.py`
enforces it). The deliberate case is a second thread that reaches the shared connection without the
lock, to see the plugin authorizer's second net: a second connection would never meet the installed
authorizer (it belongs to ONE connection), so the case needs the real one."""

import sqlite3

from crewhub_loops.db.connection import Database


def unlocked(db: Database) -> sqlite3.Connection:
    return db._shared_conn  # noqa: SLF001 - the point of this file
