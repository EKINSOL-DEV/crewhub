"""Where the project roles stand in a test. An empty database starts with them ON, so that is what a test
gets that says nothing. Two ways to say something else:

* a test about the roles being OFF calls `roles_off` (or `roles_off_during`);
* a test FILE about an installation from BEFORE the roles (the first filling, the marker, the switch) says so by
  name, with the reason: `BEFORE_THE_ROLES = "..."`. It also stands in `FILES_FROM_BEFORE`, so a new one is seen."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import project_access

FILES_FROM_BEFORE = frozenset(
    {
        "test_permission_parity",
        "test_real_door_first_filling",
        "test_real_door_roles_off",
        "test_real_door_roles_on",
    }
)


def roles_off(db: Database) -> None:
    """The switch, as the owner's Off stores it. The first roles stay, as after a real Off."""
    with db.write() as conn:
        found = conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")
        assert found.rowcount == 1, "this database did not start with the roles on"
    assert project_access.position_or_none(db) == "off"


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


@contextmanager
def before_the_roles(module: Any) -> Iterator[None]:
    """Every app that is built meanwhile starts on a database that is not empty: something stands in it, and is taken
    away again after the start. So the server itself leaves the roles off, as for each installation that was
    there already. It fails when they are not off."""
    from crewhub_loops.auth import setup

    name = module.__name__
    assert module.BEFORE_THE_ROLES.strip(), f"{name}: say why it is about an older installation"
    assert name in FILES_FROM_BEFORE, f"{name}: put it in roles_stand.FILES_FROM_BEFORE"
    start = setup.seed_all

    def of_an_older_installation(db: Database, *args: Any, **kwargs: Any) -> Any:
        key = "it-ran-here-before"
        with db.write() as conn:
            conn.execute(
                "INSERT INTO global_features (key, value, updated_at, updated_by)"
                " VALUES (?, 'true', '2026-01-01T00:00:00Z', 'system')",
                (key,),
            )
        started = start(db, *args, **kwargs)
        with db.write() as conn:
            conn.execute("DELETE FROM global_features WHERE key = ?", (key,))
        if started.mode == "marked":  # its first start was an earlier one
            return started
        stand = (project_access.is_seeded(db), project_access.position_or_none(db))
        assert stand == (False, "off"), f"{name}: the roles are not off after this start: {stand}"
        return started

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(setup, "seed_all", of_an_older_installation)
        yield
