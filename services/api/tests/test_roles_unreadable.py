"""CL-853: an admin is told that the project roles cannot be read, also when nobody writes."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.routers import health
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import held_roles
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.settings import Settings
from test_held_roles import db  # noqa: F401 - the fixture: project `pr_1`, led by `leader`

ADMIN = Principal("boss", "user", "x", "session", role="admin")
OTHERS = (
    None,
    Principal("sam", "user", "x", "session", role="member"),
    Principal("leader", "agent", "x", "key", agent_role="lead"),
)


@pytest.fixture(autouse=True)
def nothing_failed() -> Iterator[None]:
    held_roles._failed.clear()
    yield
    held_roles._failed.clear()


def put(db: Database, position: str) -> None:  # noqa: F811
    value = {"on": "true", "log": '"log"', "off": "false"}[position]
    with db.write() as conn:
        conn.execute(
            "INSERT INTO global_features (key,value,updated_at,updated_by)"
            " VALUES ('roles_enforced',?,'t','boss')"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (value,),
        )


def broken(db: Database, on: bool) -> None:  # noqa: F811
    names = ("project_roles", "gone") if on else ("gone", "project_roles")
    with db.exclusive("a test breaks the rows of the roles") as conn:
        conn.execute("PRAGMA legacy_alter_table = ON")
        conn.execute(f"ALTER TABLE {names[0]} RENAME TO {names[1]}")


def told(db: Database, watch: held_roles.RoleWatch, who: Any, monkeypatch: Any) -> Any:  # noqa: F811
    for probe in ("_connects", "_socket_ok"):
        monkeypatch.setattr(health, probe, lambda *a: True)
    settings = Settings(db_path=Path(":memory:"))
    state: Any = SimpleNamespace(settings=settings, db=db, services={"role_watch": watch})
    request: Any = SimpleNamespace(state=SimpleNamespace(principal=who))
    return health.health(request, state).get("rolesUnreadable")


def test_only_an_admin_is_told_and_it_goes_away_by_itself(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran = [0.0]
    watch = held_roles.RoleWatch(db, running=lambda: ran[0])
    put(db, "on")
    watch.tick()
    assert told(db, watch, ADMIN, monkeypatch) is None
    broken(db, True)
    ran[0] = 59
    watch.tick()
    assert told(db, watch, ADMIN, monkeypatch) is None  # not tried yet
    ran[0] = 60
    watch.tick()  # nobody wrote or asked anything
    found = told(db, watch, ADMIN, monkeypatch)
    assert set(found) == {"since", "position"} and found["position"] == "on"
    assert [told(db, watch, who, monkeypatch) for who in OTHERS] == [None] * 3
    put(db, "log")
    ran[0] = 120
    watch.tick()
    assert told(db, watch, ADMIN, monkeypatch) == {**found, "position": "log"}  # the same moment
    put(db, "off")
    assert told(db, watch, ADMIN, monkeypatch) is None
    put(db, "on")
    broken(db, False)
    ran[0] = 180
    watch.tick()
    assert told(db, watch, ADMIN, monkeypatch) is None


def test_the_roles_of_one_account_that_failed_are_tried_again(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(db, "on")
    watch, real = held_roles.RoleWatch(db), held_roles._held

    def odd(reader: Any, who: str, project: str) -> Any:
        if who == "mate":
            raise KeyError("a row nobody knows")
        return real(reader, who, project)

    with monkeypatch.context() as patch:
        patch.setattr(held_roles, "_held", odd)
        watch.look()
        assert watch.unreadable() is None  # nobody needed them
        with db.reading() as window:
            assert held_roles.held_roles(window, "mate", "pr_1") == ()
        watch.look()
        assert watch.unreadable() is not None
    watch.look()
    assert watch.unreadable() is None and not held_roles._failed


def test_a_fault_elsewhere_says_nothing_about_the_roles(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(db, "on")
    watch = held_roles.RoleWatch(db)
    with monkeypatch.context() as patch:
        patch.setattr(held_roles.project_access, "position", lambda _: 1 / 0)
        watch.look()
    assert watch.unreadable() is None
    broken(db, True)
    watch.look()
    before = watch.unreadable()
    with monkeypatch.context() as patch:
        patch.setattr(held_roles.project_access, "position", lambda _: 1 / 0)
        watch.look()
    assert before is not None and watch.unreadable() == before


def test_a_switch_that_cannot_be_read_is_told_to_an_admin_and_once_to_the_log(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    watch = held_roles.RoleWatch(db)
    for _ in range(2):
        put(db, "on")
        with db.write() as conn:
            conn.execute("UPDATE global_features SET value='1' WHERE key='roles_enforced'")
        for _ in range(3):
            watch.look()
        found = told(db, watch, ADMIN, monkeypatch)
        assert set(found) == {"since", "position"} and found["position"] == "unreadable"
        assert [told(db, watch, who, monkeypatch) for who in OTHERS] == [None] * 3
        put(db, "off")
        for _ in range(3):
            watch.look()
        assert told(db, watch, ADMIN, monkeypatch) is None
    lost = "It cannot be read whether the project roles are on (an unknown value)"
    again = "It can be read again whether the project roles are on"
    assert [r.getMessage() for r in caplog.records] == [lost, again] * 2
    assert {r.levelname for r in caplog.records} == {"ERROR"}


def test_the_health_of_an_admin_answers_while_the_switch_cannot_be_read(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for probe in ("_connects", "_socket_ok"):
        monkeypatch.setattr(health, probe, lambda *a: True)
    services = {"role_watch": held_roles.RoleWatch(db)}
    settings = Settings(db_path=Path(":memory:"))
    state: Any = SimpleNamespace(settings=settings, db=db, services=services)
    request: Any = SimpleNamespace(state=SimpleNamespace(principal=ADMIN))
    put(db, "on")
    assert not health.health(request, state)["writeJournal"].get("days")
    with db.write() as conn:
        conn.execute("UPDATE global_features SET value='1' WHERE key='roles_enforced'")
    body = health.health(request, state)
    assert body["rolesUnreadable"]["position"] == "unreadable"
    assert body["writeJournal"]["days"]  # nobody can read that the roles are on, so they stay


def test_the_health_of_an_admin_answers_when_the_days_of_the_journal_cannot_be_read(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_read(*_: object, **__: object) -> Any:
        raise sqlite3.DatabaseError("malformed")

    for probe in ("_connects", "_socket_ok"):
        monkeypatch.setattr(health, probe, lambda *a: True)
    for read in ("query", "query_one"):
        monkeypatch.setattr(Database, read, broken_read)
    services = {"role_watch": held_roles.RoleWatch(db)}
    settings = Settings(db_path=Path(":memory:"))
    state: Any = SimpleNamespace(settings=settings, db=db, services=services)
    request: Any = SimpleNamespace(state=SimpleNamespace(principal=ADMIN))
    body = health.health(request, state)
    assert body["ok"] is False
    assert body["writeJournal"].get("days") is None


def test_a_person_needs_nothing_that_is_only_about_agents(db: Database) -> None:  # noqa: F811
    with db.exclusive("a test breaks what is only about agents") as conn:
        conn.execute("PRAGMA legacy_alter_table = ON")
        for table in ("agent_projects", "agent_rights"):
            conn.execute(f"ALTER TABLE {table} RENAME TO gone_{table}")
    with write_tx(db) as tx:
        assert held_roles.kinds(tx, "boss", "pr_1") == ("admin",)
        assert held_roles.kinds(tx, "sam", "pr_1")
        with pytest.raises(Exception, match="no such table"):
            held_roles.kinds(tx, "mate", "pr_1")
    # the fault of that one account is kept and tried again, also from this first question
    assert set(held_roles._failed) == {("mate", "pr_1")}
    put(db, "on")
    watch = held_roles.RoleWatch(db)
    watch._places = lambda: [("pr_1", {"boss"})]  # type: ignore[method-assign]
    watch.look()
    assert watch.unreadable() is not None
