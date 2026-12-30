"""CL-691: the three lists of owner-request operations are equal, or the API does not start. `check_operations` on a database in
memory made by the migrations: today's lists pass; one name taken out of each of the three in turn (the `Operation` list and `ADAPTERS`
patched here, the table row deleted) raises, and the one sentence names the list that lacks it. And a ROLLBACK onto a newer database
(the allowance of db/migrate.py set, as tests/test_schema_newer.py sets it): an operation only the table holds is warned of, not
refused; the table lacking one still stops the start."""

from typing import Literal, get_args

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import ALLOW_NEWER_ENV
from crewhub_loops.domain import owner_requests
from world_db import migrated, on_conn


@pytest.fixture
def db() -> Database:
    db = Database(":memory:")
    migrated(db)
    return db


def test_the_three_operation_lists_are_equal_or_the_check_names_the_one_that_differs(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = set(get_args(owner_requests.Operation))
    assert names == set(owner_requests.ADAPTERS) and len(names) == 6
    on_conn(
        db, owner_requests.check_operations
    )  # today: 6 = 6 = 6 (and the table's two retired rows, CL-737)

    gone = "project.checkout"
    fewer = tuple(sorted(names - {gone}))
    with monkeypatch.context() as patch:
        patch.setattr(owner_requests, "Operation", Literal[fewer])  # type: ignore[valid-type]
        with pytest.raises(owner_requests.OperationsDiffer) as refused:
            on_conn(db, owner_requests.check_operations)
    assert str(refused.value) == (
        "the owner-request operations differ:"
        " the Operation list (contracts/owner_requests.py) lacks project.checkout"
    )

    with monkeypatch.context() as patch:
        patch.delitem(owner_requests.ADAPTERS, gone)
        with pytest.raises(owner_requests.OperationsDiffer) as refused:
            on_conn(db, owner_requests.check_operations)
    assert str(refused.value) == (
        "the owner-request operations differ: ADAPTERS (domain/owner_requests.py) lacks project.checkout"
    )

    with db.write() as w:
        w.execute("DELETE FROM owner_request_operations WHERE id = ?", (gone,))
    with pytest.raises(owner_requests.OperationsDiffer) as refused:
        on_conn(db, owner_requests.check_operations)
    assert str(refused.value) == (
        "the owner-request operations differ: the table owner_request_operations lacks project.checkout"
    )


def test_a_rollback_onto_a_newer_database_starts_but_a_missing_row_still_stops_it(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    known = int(db.query_one("PRAGMA user_version")[0])
    with db.write() as w:
        w.execute("INSERT INTO owner_request_operations (id) VALUES ('future.op')")
    with db.exclusive("test: a PRAGMA is a setting of the connection") as raw:
        raw.execute(f"PRAGMA user_version = {known + 1}")  # a newer version added it

    monkeypatch.delenv(ALLOW_NEWER_ENV, raising=False)  # (a) no allowance: the three must be equal
    assert on_conn(db, owner_requests.operations_at_start) == (
        "the owner-request operations differ: the table owner_request_operations has too many:"
        " future.op",
        [],
    )

    monkeypatch.setenv(ALLOW_NEWER_ENV, "1")  # (b) the rollback allowance, a newer database
    assert on_conn(db, owner_requests.operations_at_start) == (None, ["future.op"])

    with db.write() as w:
        w.execute("DELETE FROM owner_request_operations WHERE id = 'agent.remove'")
    assert on_conn(db, owner_requests.operations_at_start) == (  # (c) and the table LACKS a name
        "the owner-request operations differ: the table owner_request_operations lacks agent.remove",
        ["future.op"],
    )
