"""CL-289: the REAL migration chain, from an empty database to the head, once. It is also the proof that the template the
other tests copy (tests/conftest.py) is exactly what the migration files make."""

import sqlite3
from contextlib import closing

from conftest import fresh_chain, migrate, snapshots, template
from crewhub_loops.db.migrate import MIGRATIONS_DIR, discover


def schema(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return [
        tuple(r)
        for r in conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name")
    ]


def test_the_chain_applies_from_scratch_and_the_copied_template_is_the_same() -> None:
    migrations = discover(MIGRATIONS_DIR)
    head = max(n for n, _ in migrations)
    # The worker already ran the entire chain twice from empty databases. Compare its
    # one-transaction install with the independent one-file-at-a-time upgrade.
    installed, batch = fresh_chain()
    upgraded, image = snapshots()[tuple(path.name for _, path in migrations)]
    assert installed == upgraded == head
    with (
        closing(sqlite3.connect(":memory:")) as incremental,
        closing(sqlite3.connect(":memory:", isolation_level=None)) as copied,
    ):
        incremental.deserialize(image)
        assert migrate(copied) == head
        assert schema(batch) == schema(incremental) == schema(copied)
        for conn in (batch, incremental, copied):
            assert conn.execute("PRAGMA user_version").fetchone()[0] == head


def test_the_history_field_names_in_the_code_are_the_database_names() -> None:
    """CL-649: `contracts.common.HistoryField` (what `Tx.add_history` takes) is exactly the rows of `ticket_history_fields`
    (106), and `ticket_history.field` is a foreign key to that table (107): a name the code may write is a name the database
    accepts, and back. (Before 107 this read the CHECK list of `field`; test_migration_106.py holds that list to the rows.)"""
    from crewhub_loops.contracts.common import HISTORY_FIELDS

    names = [str(r[0]) for r in template().execute("SELECT id FROM ticket_history_fields")]
    assert len(names) == len(set(names)) == len(HISTORY_FIELDS) == len(set(HISTORY_FIELDS))
    assert set(names) == set(HISTORY_FIELDS)
    keys = {r[3]: r[2] for r in template().execute("PRAGMA foreign_key_list(ticket_history)")}
    assert keys["field"] == "ticket_history_fields"
