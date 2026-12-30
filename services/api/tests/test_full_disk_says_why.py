"""CL-963: a change that fails because the disk is full says so, and says "nothing was saved" only when that is certain."""

import errno
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import install_error_handlers
from crewhub_loops.api.main import _RequestWorkers
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.tx import write_tx
from owner_id import OWNER_ID
from shared_app import served, shared_app


def really_full() -> sqlite3.Error:
    """The error of SQLite itself, with its own code."""
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA max_page_count = 1")
    try:
        conn.execute("CREATE TABLE t (a)")
    except sqlite3.OperationalError as error:
        return error
    finally:
        conn.close()
    raise AssertionError("not full")


def answer(work: Callable[[Database], None]) -> tuple[int, str, str]:
    db = Database(":memory:")
    with db.exclusive("a test makes its own table") as conn:
        conn.execute("CREATE TABLE notes (id INTEGER)")
    app = FastAPI()
    app.state.chl = SimpleNamespace(db=db)
    install_error_handlers(app)
    app.add_middleware(_RequestWorkers)
    app.add_api_route("/api/x", lambda: work(db), methods=["POST"])
    said = TestClient(app, raise_server_exceptions=False).post("/api/x")
    db.close()
    error = said.json()["error"]
    return said.status_code, error["code"], error["message"]


def inside(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (1)")
        raise really_full()


def after(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (1)")
    raise OSError(errno.ENOSPC, "No space left on device")


class Commits(sqlite3.Connection):
    """A real full disk says it at the COMMIT: SQLite then took the whole transaction back itself."""

    full = False

    def execute(self, sql: str, *more: Any) -> sqlite3.Cursor:
        if sql == "COMMIT" and Commits.full:
            super().execute("ROLLBACK")
            raise really_full()
        return super().execute(sql, *more)


def at_the_commit(db: Database) -> None:
    Commits.full = True
    try:
        with db.write() as conn:
            conn.execute("INSERT INTO notes VALUES (1)")
    finally:
        Commits.full = False


def saved_before(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (0)")
    at_the_commit(db)


def test_a_commit_without_room_saved_nothing_but_an_earlier_one_did(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{"factory": Commits} | k))
    assert answer(at_the_commit)[:2] == (507, "disk_full")
    assert answer(saved_before)[:2] == (507, "disk_full_maybe_saved")


def test_the_temporary_database_never_goes_to_a_file() -> None:
    """In a file it can say "full" at a COMMIT that did save the change: "nothing was saved" is then not true."""
    db = Database(":memory:")
    cache, limit = (db.query_one(f"PRAGMA temp.{name}")[0] for name in ("cache_size", "max_page_count"))  # fmt: skip
    db.close()
    assert cache > limit > 0


def test_it_says_why_and_whether_something_was_saved() -> None:
    status, code, message = answer(inside)
    assert (status, code) == (507, "disk_full")
    assert "no room left" in message and "nothing was saved" in message
    status, code, message = answer(after)
    assert (status, code) == (507, "disk_full_maybe_saved")
    assert "no room left" in message and "nothing was saved" not in message


def test_the_full_memory_of_the_write_journal_is_not_called_a_full_disk(monkeypatch) -> None:
    from crewhub_loops.domain import write_journal

    monkeypatch.setattr(write_journal, "is_full", lambda *_: True)

    class Journal:
        write_journal_on = True

    def work(db: Database) -> None:
        error = really_full()
        monkeypatch.setattr(write_journal, "_fail", lambda *_: None)
        with db.write():
            write_journal.make_room(Journal(), error)  # type: ignore[arg-type]
            raise error

    assert answer(work)[:2] == (500, "fault_nothing_saved")


@pytest.fixture
def app(real_door: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    yield from shared_app(real_door, monkeypatch)


def test_signing_in_says_it_only_after_the_right_password(app: FastAPI, monkeypatch) -> None:
    @contextmanager
    def full(*_: object, **__: object) -> Iterator[None]:
        raise really_full()
        yield

    with served(app) as http:
        service = app.state.chl.services["auth"]
        with write_tx(app.state.chl.db) as tx:
            tx.execute(
                "UPDATE users SET password_hash = ? WHERE principal_id = ?",
                (service._hash("a right password"), OWNER_ID),
            )
        monkeypatch.setattr(app.state.chl.db, "write", full)
        http._transport.raise_server_exceptions = False
        codes = [
            http.post("/api/auth/login", json={"id": OWNER_ID, "password": word}).json()["error"][
                "code"
            ]
            for word in ("a wrong password", "a right password")
        ]
        monkeypatch.undo()
    assert codes == ["bad_credentials", "disk_full_sign_in"]
