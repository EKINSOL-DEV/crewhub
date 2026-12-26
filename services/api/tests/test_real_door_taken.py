"""What only takes access away is done when its history cannot be written, and says so once it is kept. Without room nothing is done, and it says that.

The full disk is a real one, in milliseconds and without another program: `/dev/full` of Linux, where the kernel refuses every write ("No space left on device")."""

import logging
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import taking_away
from crewhub_loops.domain.tx import Tx, write_tx
from owner_id import OWNER_ID
from test_real_door_roles_roads import ok
from test_real_door_roles_roads import owner as owner
from test_still import AGENT, fingerprint
from test_still import mate as mate

HEADER = "x-crewhub-not-in-history"
STAYS = "The access has not ended. Stopping crewhub is the sure brake until there is room again."

type Brake = tuple[Callable[[], Any], Callable[[], bool], str]


@contextmanager
def broken(door: Any, *tables: str) -> Iterator[None]:
    with door.db.write() as conn:
        for table in tables:
            conn.execute(
                f"CREATE TEMP TRIGGER no_{table} BEFORE INSERT ON main.{table}"
                " BEGIN SELECT RAISE(ABORT, 'broken'); END"
            )
    try:
        yield
    finally:
        with door.db.write() as conn:
            for table in tables:
                conn.execute(f"DROP TRIGGER no_{table}")


@contextmanager
def full(door: Any, folder: Path) -> Iterator[None]:
    """The save itself finds no room: every history line goes to a second file of the same database too, and the disk of that file is `/dev/full`."""
    file = folder / "on-a-full-disk.db"
    with door.db.exclusive("a test adds a file on a full disk") as conn:
        conn.execute("ATTACH ? AS disk", (str(file),))
        conn.execute("PRAGMA disk.journal_mode = WAL")
        conn.execute("CREATE TABLE disk.on_disk (line INTEGER)")
        conn.execute("PRAGMA disk.wal_checkpoint(TRUNCATE)")
        conn.execute(
            "CREATE TEMP TRIGGER to_disk AFTER INSERT ON main.audit_entries BEGIN INSERT INTO on_disk VALUES (NEW.id); END"
        )
    (log,) = [int(fd) for fd in os.listdir("/proc/self/fd") if opened(fd) == f"{file}-wal"]
    kept, no_room = os.dup(log), os.open("/dev/full", os.O_RDWR)
    os.dup2(no_room, log)
    try:
        yield
    finally:
        os.dup2(kept, log)
        os.close(kept)
        os.close(no_room)
        with door.db.exclusive("a test removes its file again") as conn:
            conn.execute("DROP TRIGGER to_disk")
            conn.execute("DETACH disk")


def opened(fd: str) -> str:
    try:
        return os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        return ""


def said(caplog: Any) -> list[str]:
    """The lines about it, each of them an error."""
    lines = [r for r in caplog.records if r.getMessage().startswith("Not ")]
    assert all(r.levelno == logging.ERROR for r in lines)
    return [caplog.handler.format(r) for r in lines]


@pytest.fixture(autouse=True)
def answers(owner: Any) -> None:
    """A fault is an answer here, as for a browser."""
    owner._transport.raise_server_exceptions = False


@pytest.fixture
def key(real_door: Any, owner: Any, mate: Any) -> Brake:
    url = f"{AGENT}/keys/{fingerprint(real_door, 'web-mate')}/revoke"
    ended = lambda: mate.get("/api/auth/me").status_code == 401  # noqa: E731
    return lambda: owner.post(url), ended, "keys.revoke of web-mate"


BRAKES = ["key"]


@pytest.mark.parametrize("name", BRAKES)
def test_it_is_done_and_says_that_it_is_not_in_the_history(
    real_door: Any, name: str, request: Any, mate: Any, caplog: Any
) -> None:
    act, ended, what = request.getfixturevalue(name)
    secret = fingerprint(real_door, "web-mate")
    assert not ended()
    with broken(real_door, "audit_entries"):
        answer = act()
        assert answer.is_success, answer.text
        assert ended() and answer.headers[HEADER] == "1"
    (line,) = said(caplog)
    assert OWNER_ID in line and what in line and "Traceback" not in line
    assert not any(word in caplog.text for word in (secret, mate.headers["authorization"][7:]))


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="only Linux has /dev/full")
@pytest.mark.parametrize("name", BRAKES)
def test_without_room_nothing_is_done_and_it_says_so(
    real_door: Any, name: str, request: Any, mate: Any, caplog: Any, tmp_path: Path
) -> None:
    act, ended, _ = request.getfixturevalue(name)
    secret = fingerprint(real_door, "web-mate")
    with full(real_door, tmp_path):
        answer = act()
    error = answer.json()["error"]
    assert (answer.status_code, error["code"], error["detail"]) == (
        507,
        "disk_full",
        {"reason": "access_stays"},
    )
    assert error["message"].endswith(STAYS) and HEADER not in answer.headers
    assert not ended()
    assert said(caplog) == [] and secret not in caplog.text


@pytest.mark.parametrize("name", BRAKES)
def test_with_its_history_it_says_nothing_more(
    real_door: Any, name: str, request: Any, caplog: Any
) -> None:
    act, ended, _ = request.getfixturevalue(name)
    answer = act()
    assert answer.is_success and ended() and HEADER not in answer.headers
    assert said(caplog) == []


def test_another_fault_does_not_say_that_there_is_no_room(
    real_door: Any, key: Brake, monkeypatch: Any
) -> None:
    from crewhub_loops.auth import agents

    monkeypatch.setattr(agents, "revoke_keys_in_tx", lambda *_, **__: 1 / 0)
    error = key[0]().json()["error"]
    assert (error["code"], error["detail"]) == ("fault_nothing_saved", None)
    assert STAYS not in error["message"]


def test_what_gives_access_still_needs_its_history(real_door: Any, owner: Any, mate: Any) -> None:
    ok(owner.delete(f"{AGENT}/projects/crewhub-loops"))
    with broken(real_door, "audit_entries"):
        answer = owner.put(f"{AGENT}/projects/crewhub-loops")
    assert answer.status_code == 500 and HEADER not in answer.headers
    assert not real_door.db.query("SELECT 1 FROM agent_projects WHERE agent_id = 'web-mate'")


def test_a_line_that_took_the_whole_change_with_it_is_a_fault() -> None:
    """Then SQLite ended the save itself. The error stays its own: it says that there is no room."""
    db = Database(":memory:")
    with db.exclusive("a test makes its own tables") as conn:
        conn.execute("CREATE TABLE changes (a TEXT)")
        conn.execute("CREATE TABLE lines (a TEXT)")
    db.pragma(f"max_page_count = {db.pragma('page_count')}")

    def line(tx: Any) -> None:
        tx.execute("INSERT INTO lines VALUES (?)", ("x" * 9000,))

    with pytest.raises(sqlite3.OperationalError, match="full"), db.write() as conn:
        tx = Tx(conn)
        tx.execute("INSERT INTO changes VALUES ('ended')")
        taking_away.aside(tx, lambda: line(tx), who="ada", what="a test", needed=False)
    assert not db.query("SELECT 1 FROM changes")
    db.close()


def test_the_log_says_an_error_for_a_history_line_and_for_an_event(
    real_door: Any, caplog: Any
) -> None:
    with write_tx(real_door.db) as tx:
        for history in (True, False):
            taking_away.aside(
                tx, lambda: 1 / 0, who="ada", what="a test", needed=False, history=history
            )
        assert said(caplog) == []  # not before it is saved
    first, second = said(caplog)
    assert "Not in the history: " in first and "Not announced: " in second
