"""Private in-memory starting points for tests that exercise a real migration."""

import sqlite3
from functools import cache

from conftest import snapshots
from crewhub_loops.db.migrate import current_version, discover


@cache
def _prefix(version: int) -> bytes:
    """Only share immutable bytes from the real runner's clean repository chain."""
    names = tuple(path.name for number, path in discover() if number <= version)
    recorded, data = snapshots()[names]
    assert recorded == version
    return data


def restore_prefix(conn: sqlite3.Connection, version: int) -> int:
    """Restore a clean version before seeding. Populated upgrades always use the real runner."""
    assert not conn.in_transaction
    assert [(row[1], row[2]) for row in conn.execute("PRAGMA database_list")] == [("main", "")]
    assert current_version(conn) == 0
    assert conn.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone() is None
    conn.deserialize(_prefix(version))
    restored = current_version(conn)
    assert restored == version
    return restored
