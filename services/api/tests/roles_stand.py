"""For a test about the project roles being OFF: it says so itself. An empty database starts with them on."""

from collections.abc import Iterator
from contextlib import contextmanager

from crewhub_loops.db.connection import Database


def roles_off(db: Database) -> None:
    """The switch, as the owner's Off stores it. The first roles stay, as after a real Off."""
    with db.write() as conn:
        found = conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")
        assert found.rowcount == 1, "this database did not start with the roles on"


@contextmanager
def roles_off_during(db: Database) -> Iterator[None]:
    """For a database that other tests use after this one: it gets back what it had."""
    with db.reading() as reader:
        row = reader.query_one("SELECT value FROM global_features WHERE key='roles_enforced'")
    roles_off(db)
    assert row is not None
    yield
    with db.write() as conn:
        conn.execute(
            "UPDATE global_features SET value=? WHERE key='roles_enforced'", (row["value"],)
        )
