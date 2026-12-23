"""CL-963: with a full disk somebody who is signed in can keep looking, and nobody gets more."""

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

import pytest
from fastapi import FastAPI

from crewhub_loops.auth import service as auth
from crewhub_loops.timeutil import now_iso, to_iso, utcnow
from owner_id import OWNER_ID
from shared_app import served, shared_app


@pytest.fixture
def app(real_door: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    yield from shared_app(real_door, monkeypatch)


def look(app: FastAPI, monkeypatch: pytest.MonkeyPatch, *, days: float = 1, sql: str = "") -> int:
    """One look with a session last used two hours ago, while nothing can be written."""

    @contextmanager
    def full(*_: object, **__: object) -> Iterator[None]:
        raise sqlite3.OperationalError("database or disk is full")
        yield

    with served(app) as http:
        db = app.state.chl.db
        monkeypatch.setattr(app.state.chl.services["auth"], "_note_again_at", 0.0)
        before = to_iso(utcnow() - timedelta(hours=2))
        with db.write() as conn:
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    auth.token_hash("t"),
                    OWNER_ID,
                    now_iso(),
                    before,
                    to_iso(utcnow() + timedelta(days=days)),
                ),
            )
            if sql:
                conn.execute(sql)
        row = "SELECT * FROM sessions"
        there = [tuple(r) for r in db.query(row)]
        with monkeypatch.context() as disk:
            disk.setattr(db, "write", full)
            cookie = {"cookie": f"{auth.SESSION_COOKIE}=t"}
            codes = {http.get("/api/projects", headers=cookie).status_code for _ in range(3)}
        assert [tuple(r) for r in db.query(row)] == there  # it got no longer either
    assert len(codes) == 1
    return codes.pop()


def test_an_open_session_can_keep_looking(app: FastAPI, monkeypatch, caplog) -> None:
    caplog.set_level(logging.ERROR, logger=auth.__name__)
    assert look(app, monkeypatch) == 200
    assert caplog.text.count("could not be written") == 1  # it tries again after a minute


@pytest.mark.parametrize(
    ("days", "sql", "code"),
    [
        (-1, "", 401),
        (1, "DELETE FROM sessions", 401),
        (1, f"UPDATE users SET disabled = 1 WHERE principal_id = '{OWNER_ID}'", 403),
    ],
    ids=["expired", "ended", "switched off"],
)
def test_who_was_refused_stays_refused(
    app: FastAPI, monkeypatch, days: float, sql: str, code: int
) -> None:
    assert look(app, monkeypatch, days=days, sql=sql) == code


def test_a_session_that_cannot_be_read_is_never_let_in(app: FastAPI, monkeypatch) -> None:
    def broken(*_: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    with served(app):
        service = app.state.chl.services["auth"]
        monkeypatch.setattr(service.store, "get_session", broken)
        with pytest.raises(sqlite3.OperationalError):
            service.resolve_session("t")
