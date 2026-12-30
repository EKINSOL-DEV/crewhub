"""CL-963: who signs out while nothing can be written is out all the same, and hears what is not
saved."""

import asyncio
import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api import main
from crewhub_loops.api import stream as stream_module
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import events as events_router
from crewhub_loops.auth import ended_sessions
from crewhub_loops.auth import service as auth
from crewhub_loops.auth.agents import FREEZE_KEY
from crewhub_loops.auth.cli_logins import CliLogins, session_alive
from crewhub_loops.db.connection import WriteDropped, commit_guard
from crewhub_loops.domain import pane_service
from crewhub_loops.timeutil import now_iso, to_iso, utcnow
from owner_id import OWNER_ID
from shared_app import served, shared_app

COOKIE = {"cookie": f"{auth.SESSION_COOKIE}=t"}
HASH = auth.token_hash("t")


@pytest.fixture
def app(real_door: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    ended_sessions.removed(ended_sessions.waiting())
    yield from shared_app(real_door, monkeypatch)
    ended_sessions.removed(ended_sessions.waiting())


@contextmanager
def full_disk(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    @contextmanager
    def full(*_: object, **__: object) -> Iterator[None]:
        raise sqlite3.OperationalError("database or disk is full")
        yield

    with monkeypatch.context() as disk:
        disk.setattr(app.state.chl.db, "write", full)
        yield


def signed_in(app: FastAPI) -> None:
    app.state.chl.services["auth"]._note_again_at = 0.0
    with app.state.chl.db.write() as conn:
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (HASH, OWNER_ID, now_iso(), now_iso(), to_iso(utcnow() + timedelta(days=1))),
        )


def sign_out(http: TestClient, app: FastAPI):  # noqa: ANN201
    origin = app.state.chl.settings.allowed_origins[0]
    return http.post("/api/auth/logout", headers=COOKIE | {"origin": origin})


def rows(app: FastAPI) -> int:
    return len(app.state.chl.db.query("SELECT 1 FROM sessions WHERE token_hash = ?", (HASH,)))


def test_out_at_once_and_the_row_goes_when_there_is_room(app: FastAPI, monkeypatch) -> None:
    with served(app) as http:
        signed_in(app)
        with full_disk(app, monkeypatch):
            answer = sign_out(http, app)
            assert answer.status_code == 503
            assert answer.json()["error"]["detail"] == {"reason": "signed_out_not_saved"}
            assert f'{auth.SESSION_COOKIE}=""' in answer.headers["set-cookie"]
            assert http.get("/api/projects", headers=COOKIE).status_code == 401
        assert rows(app) == 1
        app.state.chl.services["auth"]._note_again_at = 0.0  # a minute later
        assert http.get("/api/projects", headers=COOKIE).status_code == 401
        assert (rows(app), ended_sessions.waiting()) == (0, [])


def test_every_road_that_judges_a_session_refuses_it(app: FastAPI, monkeypatch) -> None:
    with served(app) as http:
        signed_in(app)
        db, service = app.state.chl.db, app.state.chl.services["auth"]
        terminal = pane_service.channel(app.state.chl).session_alive

        def roads() -> list[bool]:
            with db.exclusive("a test reads as the routes do") as conn:
                by_connection = session_alive(conn, HASH, OWNER_ID)  # terminals, Confirm
            return [
                service.resolve_session("t") is not None,  # the open stream asks this too
                by_connection is not None,
                terminal(HASH),
            ]

        assert roads() == [True] * 3
        with full_disk(app, monkeypatch):
            sign_out(http, app)
            assert roads() == [False] * 3
        # room again, the row not removed yet: no new password from this session either
        user = service.store.get_user(OWNER_ID)
        changed = service.store.update_user(
            OWNER_ID,
            password_hash="x",
            expected_cred_version=user.cred_version,
            require_session=HASH,
        )
        assert changed is None


def test_a_new_password_that_is_not_saved_ends_nothing(app: FastAPI, monkeypatch) -> None:
    with served(app) as http:
        signed_in(app)
        service = app.state.chl.services["auth"]
        before = service.store.get_user(OWNER_ID)
        monkeypatch.setattr(service, "verify_password", lambda *_: True)
        monkeypatch.setattr(service, "hash_password", lambda _: "x")
        with full_disk(app, monkeypatch), pytest.raises(sqlite3.OperationalError):
            service.change_own_password(OWNER_ID, "a", "b" * 12, session_hash=HASH, user_agent=None)
        assert service.store.get_user(OWNER_ID) == before
        assert http.get("/api/projects", headers=COOKIE).status_code == 200


def test_the_memory_has_a_limit(monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    monkeypatch.setattr(ended_sessions, "_ended", set())
    monkeypatch.setattr(ended_sessions, "MAX", 2)
    for one in "abc":
        ended_sessions.remember(one)
    assert sorted(ended_sessions.waiting()) == ["a", "b"] and "not remembered" in caplog.text


def test_at_the_limit_signing_out_still_ends_its_own_session(app: FastAPI, monkeypatch) -> None:
    with served(app) as http:
        signed_in(app)
        monkeypatch.setattr(ended_sessions, "MAX", 1)
        ended_sessions.remember("another one")
        # room again, but within the minute in which nothing is tried
        app.state.chl.services["auth"]._note_again_at = time.monotonic() + 60
        assert sign_out(http, app).status_code == 204
        assert (rows(app), ended_sessions.waiting()) == (0, [])


def test_a_write_that_was_dropped_forgets_nothing(app: FastAPI) -> None:
    def drop(_: sqlite3.Connection) -> None:
        raise WriteDropped

    with served(app):
        signed_in(app)
        service = app.state.chl.services["auth"]
        guard = commit_guard.set(drop)
        try:
            assert service.logout("t") is False
        finally:
            commit_guard.reset(guard)
        assert (rows(app), ended_sessions.waiting()) == (1, [HASH])
        assert service.store.get_session(HASH) is None


def test_the_row_goes_without_anybody_signing_in(app: FastAPI, monkeypatch) -> None:
    async def a_few_beats() -> None:
        sweeper = asyncio.ensure_future(main._pane_sweeper(app.state.chl))
        for _ in range(200):
            await asyncio.sleep(0.001)
            if not ended_sessions.waiting():
                break
        sweeper.cancel()

    monkeypatch.setattr(main, "PANE_SWEEP_S", 0.0)
    with served(app) as http:
        signed_in(app)
        ended_sessions.remember(HASH)
        http.portal.call(a_few_beats)
        assert (rows(app), ended_sessions.waiting()) == (0, [])


def test_an_open_stream_of_notices_ends(app: FastAPI, monkeypatch) -> None:
    said: list[str] = []
    real = events_router.stream_events
    monkeypatch.setattr(stream_module, "TIMING", stream_module.Timing(max_age=2.0, revalidate=0.0))

    def signed_out_meanwhile(*args: Any, revalidate: Any = None, **kwargs: Any) -> Any:
        def look() -> None:
            with full_disk(app, monkeypatch):
                app.state.chl.services["auth"].logout("t")
                try:
                    revalidate()
                except ApiError as refused:
                    said.append(refused.code)
                    raise

        return real(*args, revalidate=look, **kwargs)

    monkeypatch.setattr(events_router, "stream_events", signed_out_meanwhile)
    with served(app) as http:
        signed_in(app)
        stream = http.get("/api/events/stream", params={"after": 0}, headers=COOKIE)
        assert (stream.status_code, said) == (200, ["unauthenticated"])


def test_a_terminal_login_ends_with_the_browser_that_made_it(app: FastAPI, monkeypatch) -> None:
    with served(app) as http:
        signed_in(app)
        logins = CliLogins(app.state.chl.db)
        _, code, _ = logins.create_code(OWNER_ID, HASH, OWNER_ID)
        _, token, _ = logins.redeem(code, "laptop", OWNER_ID)
        me = {"authorization": f"Bearer {token}"}
        assert http.get("/api/cli-logins/me", headers=me).status_code == 200
        with full_disk(app, monkeypatch):
            sign_out(http, app)
        assert rows(app) == 1  # room again, the row not removed yet
        assert http.get("/api/cli-logins/me", headers=me).status_code == 401


@contextmanager
def moving(app: FastAPI) -> Iterator[None]:
    """The person's identity is being moved: their reads go on, and what those write is dropped."""

    def freeze(*sql: Any) -> None:
        guard = commit_guard.set(None)  # the move itself is not a request
        try:
            with app.state.chl.db.write() as conn:
                conn.execute(*sql)
        finally:
            commit_guard.reset(guard)

    ids = json.dumps({"ids": [OWNER_ID]})
    freeze("INSERT INTO meta VALUES (?, ?, ?)", (FREEZE_KEY, ids, now_iso()))
    try:
        yield
    finally:
        freeze("DELETE FROM meta WHERE key = ?", (FREEZE_KEY,))


def test_out_during_and_after_the_move_of_an_identity(app: FastAPI, monkeypatch) -> None:
    said: list[str] = []
    real = events_router.stream_events
    monkeypatch.setattr(stream_module, "TIMING", stream_module.Timing(max_age=0.3, revalidate=0.0))

    def signed_out_and_moved_meanwhile(*args: Any, revalidate: Any = None, **kwargs: Any) -> Any:
        def look() -> None:
            service = app.state.chl.services["auth"]
            with full_disk(app, monkeypatch):
                assert service.logout("t") is False
            service._note_again_at = 0.0  # a minute later there is room again
            with moving(app):
                for _ in range(2):  # the look that drops its write, and the one after it
                    try:
                        revalidate()
                        said.append("still in")
                    except ApiError as refused:
                        said.append(refused.code)
            raise ApiError("unauthenticated", "the test ends the stream")

        return real(*args, revalidate=look, **kwargs)

    monkeypatch.setattr(events_router, "stream_events", signed_out_and_moved_meanwhile)
    with served(app) as http:
        signed_in(app)
        http.get("/api/events/stream", params={"after": 0}, headers=COOKIE)
        assert said == ["unauthenticated"] * 2
        assert (rows(app), ended_sessions.waiting()) == (1, [HASH])  # the drop was real
        with moving(app):
            assert http.get("/api/projects", headers=COOKIE).status_code == 401
        assert http.get("/api/projects", headers=COOKIE).status_code == 401
        assert (rows(app), ended_sessions.waiting()) == (0, [])
