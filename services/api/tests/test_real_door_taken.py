"""What only takes access away is done when its history cannot be written, and says so once it is kept. Without room nothing is done, and it says that.

The full disk is a real one, in milliseconds and without another program: `/dev/full` of Linux, where the kernel refuses every write ("No space left on device")."""

import json
import logging
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_admin, external_limits, taking_away
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from test_real_door_roles_roads import ok
from test_real_door_roles_roads import on as on
from test_real_door_roles_roads import owner as owner
from test_still import AGENT, _principal, fingerprint, switch
from test_still import mate as mate

ANN = "/api/users/web-ann"
HEADER = "x-crewhub-not-in-history"
STILL_IN = "The agent is still in the project. If it must stop at once, switch the agent off."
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
def answers(on: Any, owner: Any) -> None:
    """The roles are on, and a fault is an answer here, as for a browser."""
    owner._transport.raise_server_exceptions = False


@pytest.fixture
def key(real_door: Any, owner: Any, mate: Any) -> Brake:
    url = f"{AGENT}/keys/{fingerprint(real_door, 'web-mate')}/revoke"
    ended = lambda: mate.get("/api/auth/me").status_code == 401  # noqa: E731
    return lambda: owner.post(url), ended, "keys.revoke of web-mate"


@pytest.fixture
def agent_off(real_door: Any, owner: Any, mate: Any) -> Brake:
    ended = lambda: mate.get("/api/auth/me").status_code == 403  # noqa: E731
    return lambda: switch(real_door, owner, "web-mate", True), ended, "web-mate, disabled"


@pytest.fixture
def account(real_door: Any, owner: Any) -> Brake:
    person = real_door.session("web-ann")
    ended = lambda: person.get("/api/auth/me").status_code == 401  # noqa: E731
    return lambda: owner.patch(ANN, json={"disabled": True}), ended, "web-ann, disabled"


@pytest.fixture
def restricted(real_door: Any, owner: Any) -> Brake:
    real_door.session("web-ann", "member")
    url = f"{ANN}/restriction"
    seen = ok(owner.post(url + "/preview"))["hash"]
    events = "SELECT 1 FROM restriction_events WHERE principal_id = 'web-ann' AND event = 'set'"
    ended = lambda: bool(real_door.db.query(events))  # noqa: E731
    return lambda: owner.post(url, json={"hash": seen}), ended, "of web-ann"


def bot(door: Any) -> None:
    agent_admin.create_agent(
        door.db,
        None,
        actor_id=OWNER_ID,
        owner_user_id=OWNER_ID,
        authorization=_principal(),
        name="web-bot",
        display_name="Bot",
        herdr_session="",
        role="lead",
        external=True,
    )
    with write_tx(door.db) as tx:
        had = external_limits.limits_of(tx, "web-bot")
        external_limits.store(tx, "web-bot", had, 10, ["loop-lead"], [])


@pytest.fixture
def limits(real_door: Any, owner: Any) -> Brake:
    bot(real_door)
    now = "SELECT revision r FROM agents WHERE principal_id = 'web-bot'"

    def act() -> Any:
        body = {"perHour": 5, "wakes": [], "revision": real_door.db.query_one(now)["r"]}
        return owner.put("/api/agents/web-bot/external-limits", json=body)

    def ended() -> bool:
        with real_door.db.reading() as reader:
            return external_limits.limits_of(reader, "web-bot").wakes == ()

    return act, ended, "agents.external_limits of web-bot"


@pytest.fixture
def role(real_door: Any, owner: Any, mate: Any) -> Brake:
    url = "/api/projects/crewhub-loops/access/web-mate/roles"

    def change(what: str) -> Any:
        body = {"change": what, "role": "planner"}
        seen = ok(owner.post(url + "/preview", json=body))["hash"]
        return owner.post(url, json={**body, "hash": seen})

    ok(change("give"))
    live = "SELECT 1 FROM project_roles WHERE principal_id = 'web-mate' AND role = 'planner' AND to_rev IS NULL"
    return lambda: change("take"), lambda: not real_door.db.query(live), "planner of crewhub-loops"


@pytest.fixture
def out(real_door: Any, owner: Any, mate: Any) -> Brake:
    member = "SELECT 1 FROM agent_projects WHERE agent_id = 'web-mate'"
    gone = lambda: not real_door.db.query(member)  # noqa: E731
    return lambda: owner.delete(f"{AGENT}/projects/crewhub-loops"), gone, ""


BRAKES = ["key", "role", "agent_off", "account", "restricted", "limits"]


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
@pytest.mark.parametrize("name", [*BRAKES, "out"])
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
    assert error["message"].endswith(STAYS) and STILL_IN not in error["message"]
    assert HEADER not in answer.headers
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


@pytest.mark.parametrize("name", BRAKES)
def test_an_event_that_refreshes_a_page_is_missed_only_in_the_log(
    real_door: Any, name: str, request: Any, caplog: Any
) -> None:
    act, ended, _ = request.getfixturevalue(name)
    with broken(real_door, "events"):
        answer = act()
    assert answer.is_success, answer.text
    assert ended() and HEADER not in answer.headers
    assert (said(caplog) == []) == (name in ("key", "account"))  # those announce nothing


@pytest.mark.parametrize("name", ["agent_off", "restricted", "limits"])
def test_a_frozen_account_is_still_refused(real_door: Any, name: str, request: Any) -> None:
    act, ended, _ = request.getfixturevalue(name)
    with real_door.db.write() as conn:
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('identity_freeze', ?, ?)",
            (json.dumps({"ids": [OWNER_ID]}), now_iso()),
        )
    assert act().json()["error"]["code"] == "identity_frozen" and not ended()


def test_who_approved_intake_is_not_ended_without_the_line_that_closes_it(
    real_door: Any, account: Brake
) -> None:
    """`intake_reopened` reads that line: without it requesters would still read the whole ticket."""
    act, ended, _ = account
    with real_door.db.write() as conn:
        conn.execute(
            "INSERT INTO plugin_permission_receipts (project_id, receipt_id, plugin_id, channel, revision, decision, actor_id, saved_at, scope)"
            " SELECT id, 'intake:beta:1', 'intake', 'beta', 1, 'approve', 'web-ann', ?, '{}' FROM projects WHERE slug = 'crewhub-loops'",
            (now_iso(),),
        )
    with broken(real_door, "audit_entries"):
        assert act().json()["error"]["code"] == "fault_nothing_saved"
    assert not ended()


def test_an_agent_is_not_out_of_a_project_without_the_line_that_ends_its_old_ties(
    real_door: Any, owner: Any, mate: Any
) -> None:
    """`stood_then.removed_since` reads that line: an old assignment would still let it in."""
    with broken(real_door, "audit_entries"):
        answer = owner.delete(f"{AGENT}/projects/crewhub-loops")
    error = answer.json()["error"]
    assert (error["code"], error["detail"]) == ("fault_nothing_saved", {"reason": "access_stays"})
    assert error["message"].endswith(f"tell an admin of crewhub. {STILL_IN}")
    assert real_door.db.query("SELECT 1 FROM agent_projects WHERE agent_id = 'web-mate'")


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
    assert STILL_IN not in answer.json()["error"]["message"]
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
