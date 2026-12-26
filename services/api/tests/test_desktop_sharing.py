"""CL-347: the desktop app shared over Tailscale, in memory (the sharing PORT: outside review round 1, P1). The guard with the owner's one name (in force only once an account exists), the owner's PUT (session, Origin, one fixed
name), PUBLIC_URL and the cookie following the name, the proof route answering a loopback Host only, a server having none of it."""

import asyncio
import logging
from collections.abc import Iterator
from contextvars import copy_context
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from crewhub_loops.api.main import create_app
from crewhub_loops.api.routers.auth import cookie_secure
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import desktop_sharing as ds
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"
NAME = "mac.tail1234.ts.net"
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
OTHER = Principal(id="bob", kind="user", display_name="Bob", via="session", role="admin")
AGENT = Principal(id="builder", kind="agent", display_name="builder", via="key", agent_role="probe")


def _client(tmp: Path, monkeypatch: pytest.MonkeyPatch, desktop: bool) -> Iterator[TestClient]:
    monkeypatch.setenv("CHL_AGENT_HOME", str(tmp))
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "uploads",
        config_dir=GENERIC,
        watchdog_mode="off",
        owner_user_id=OWNER_ID,
        owner_from_setup=desktop,
        allowed_hosts=["127.0.0.1", "localhost"],
        allowed_origins=["http://127.0.0.1:8000"],
    )
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8000") as c:
        yield c


@pytest.fixture
def desktop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    yield from _client(tmp_path, monkeypatch, True)


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    yield from _client(tmp_path, monkeypatch, False)


def _db(c: TestClient):  # noqa: ANN202
    return c.app.state.chl.db  # type: ignore[attr-defined]


def _account(c: TestClient, closed: bool = True) -> None:
    with _db(c).write() as conn:
        conn.execute(
            f"INSERT OR IGNORE INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?)",
            (now_iso(),),
        )
        conn.execute(
            f"INSERT OR IGNORE INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('setup_state', ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            ("closed" if closed else "open", now_iso()),
        )


def _store(c: TestClient, host: str = NAME) -> None:
    with _db(c).write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES (?, ?, ?)",
            (ds.META_KEY, host, now_iso()),
        )


class FakeSharing:
    """Stands in for the real second listener in the route tests (the real one has its own test below): records what the route asked for."""

    port = 8001

    def __init__(self) -> None:
        self.calls: list[bool] = []
        self.busy = False
        self.listening = False

    async def reconcile(self, want) -> None:  # noqa: ANN001
        wanted = bool(want())
        self.calls.append(wanted)
        if wanted and self.busy:
            raise OSError("in use")
        self.listening = wanted

    async def close(self) -> None:
        self.listening = False


def _fake(c: TestClient) -> FakeSharing:
    fake = FakeSharing()
    c.app.state.sharing = fake  # type: ignore[attr-defined]
    return fake


def _on_sharing_port(c: TestClient) -> TestClient:
    return TestClient(
        c.app, base_url="http://127.0.0.1:8001"
    )  # the main port is 8000: the sharing port is the next one


ORIGIN = {"origin": "http://127.0.0.1:8000"}


def _put(c: TestClient, host: str | None, headers: dict[str, str] | None = None):  # noqa: ANN202
    return c.put(
        "/api/desktop/sharing", json={"host": host}, headers=ORIGIN if headers is None else headers
    )


def _as(c: TestClient, who: Principal) -> None:
    c.app.dependency_overrides[current_principal] = lambda: who  # type: ignore[attr-defined]


def test_the_sharing_port_takes_the_shared_name_only_once_an_account_exists(
    desktop: TestClient,
) -> None:
    sharing = _on_sharing_port(desktop)
    host = {"host": NAME}
    _store(desktop)
    assert (
        sharing.get("/api/health", headers=host).status_code == 403
    )  # no account: setup is OPEN, the name is ignored
    _account(desktop, closed=False)
    assert (
        sharing.get("/api/health", headers=host).status_code == 403
    )  # an account but setup still open
    _account(desktop, closed=True)
    assert sharing.get("/api/health", headers=host).status_code == 200


def test_every_other_host_and_origin_is_refused_on_the_sharing_port(desktop: TestClient) -> None:
    sharing = _on_sharing_port(desktop)
    host = {"host": NAME}
    _store(desktop)
    _account(desktop)
    for spoof in (
        "127.0.0.1:8001",
        "127.0.0.1:8000",
        "other.tail1234.ts.net",
    ):  # a client can send any Host
        assert sharing.get("/api/health", headers={"host": spoof}).status_code == 403, spoof
    ok = {"host": NAME, "origin": f"https://{NAME}"}
    login = {"id": OWNER_ID, "password": "x" * 12}
    assert sharing.post("/api/auth/login", json=login, headers=ok).status_code != 403
    assert (
        sharing.post(
            "/api/auth/login", json=login, headers={**host, "origin": ORIGIN["origin"]}
        ).status_code
        == 403
    )


def test_the_proof_and_setup_routes_do_not_exist_on_the_sharing_port(desktop: TestClient) -> None:
    sharing = _on_sharing_port(desktop)
    host = {"host": NAME}
    _store(desktop)
    _account(desktop)
    for path in (
        "/api/desktop/proof",
        "/api/setup/admin",
        "/api/setup/lead",
        "/api/desktop/assistant/setup",  # CL-398: the app's own start is loopback only
        "/api/desktop/lead",  # CL-421: the wizard's lead is loopback only too
        "/api/desktop/lead/plan",
    ):
        assert sharing.post(path, headers=host, json={}).status_code == 404, path
    for got in (
        sharing.get("/api/desktop/assistant", headers=host),
        sharing.post("/api/desktop/assistant/setup", headers=host, json={}),
    ):  # CL-398 (the outside review): the specified answer is 404 not_desktop
        assert (got.status_code, got.json()["error"]["code"]) == (404, "not_desktop")
    for path in ("/api/setup/status", "/API/Setup/status"):
        assert sharing.get(path, headers=host).status_code == 404, path


def test_the_main_port_refuses_the_shared_name_whatever_is_shared(desktop: TestClient) -> None:
    host = {"host": NAME}
    _store(desktop)
    _account(desktop)
    assert desktop.get("/api/health", headers=host).status_code == 403
    assert (
        desktop.get("/api/health", headers={**host, "origin": f"https://{NAME}"}).status_code == 403
    )
    assert desktop.get("/api/health").status_code == 200
    assert desktop.get("/api/setup/status").status_code == 200  # the window's road is untouched


def test_the_read_and_the_write_are_the_owners_session_with_an_origin(desktop: TestClient) -> None:
    fake = _fake(desktop)
    _as(desktop, OWNER)
    _account(desktop, closed=False)
    assert (
        _put(desktop, NAME).status_code == 409
    )  # before the first account is done: refused, nothing stored
    _account(desktop)
    assert desktop.get("/api/desktop/sharing").json() == {
        "host": None,
        "active": False,
        "port": 8001,
        "listening": False,
    }
    for who in (AGENT, OTHER):  # P2: the read AND the write
        _as(desktop, who)
        assert desktop.get("/api/desktop/sharing").status_code == 403
        assert _put(desktop, NAME).status_code == 403
    _as(desktop, OWNER)
    assert _put(desktop, NAME, headers={}).status_code == 403  # no Origin
    assert (
        ds.stored(_db(desktop)) is None and fake.calls == []
    )  # nothing refused above stored a name or opened a port


def test_a_name_of_any_other_shape_is_refused_and_nothing_is_stored_or_opened(
    desktop: TestClient,
) -> None:
    fake = _fake(desktop)
    _as(desktop, OWNER)
    _account(desktop)
    bad_names = (
        "evil.com",
        "*.ts.net",
        "a.ts.net",
        f"{NAME}:443",
        f"https://{NAME}",
        f"{NAME}/x",
        NAME.upper(),
    )
    bad_names += (f"{NAME}.", f"{NAME}\n", "a.b.c.ts.net", "-a.b.ts.net", "127.0.0.1")
    for bad in bad_names:
        assert _put(desktop, bad).status_code in (400, 422), bad
    assert ds.stored(_db(desktop)) is None and fake.calls == []


def test_the_right_name_opens_the_port_and_off_closes_it_in_the_same_request(
    desktop: TestClient,
) -> None:
    fake = _fake(desktop)
    _as(desktop, OWNER)
    _account(desktop)
    done = _put(desktop, NAME)
    assert done.status_code == 200 and done.json() == {
        "host": NAME,
        "active": True,
        "port": 8001,
        "listening": True,
    }
    assert fake.calls == [True]
    assert _put(desktop, None).json() == {
        "host": None,
        "active": False,
        "port": 8001,
        "listening": False,
    }
    assert fake.calls == [True, False]
    rows = _db(desktop).query(
        "SELECT outcome FROM audit_entries WHERE action = 'desktop.sharing' ORDER BY id"
    )
    assert [r["outcome"] for r in rows] == ["shared", "stopped"]


def test_a_taken_sharing_port_leaves_sharing_off_and_nothing_stored(desktop: TestClient) -> None:
    fake = _fake(desktop)
    _as(desktop, OWNER)
    _account(desktop)
    fake.busy = True  # the sharing port is taken by another program: sharing is NOT left half on
    assert _put(desktop, NAME).status_code == 409 and ds.stored(_db(desktop)) is None


def test_public_url_and_the_cookie_follow_the_name_and_the_port(desktop: TestClient) -> None:
    state = desktop.app.state.chl  # type: ignore[attr-defined]
    _account(desktop)
    assert state.public_url() == state.settings.public_url
    _store(desktop)
    assert state.public_url() == f"https://{NAME}"
    _account(desktop, closed=False)
    assert state.public_url() == state.settings.public_url  # setup open: ignored
    _account(desktop)

    def request(server_port: int, host: str, proto: str | None = None) -> Request:
        headers = [(b"host", host.encode())] + (
            [(b"x-forwarded-proto", proto.encode())] if proto else []
        )
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/",
            "scheme": "http",
            "headers": headers,
            "app": desktop.app,
            "query_string": b"",
            "server": ("127.0.0.1", server_port),
        }
        return Request(scope)

    assert (
        cookie_secure(request(8001, NAME), "auto") is True
    )  # the sharing port can only be reached through `tailscale serve`: https
    assert (
        cookie_secure(request(8000, "127.0.0.1:8000"), "auto") is False
    )  # the main port keeps its plain, host-only cookie
    assert cookie_secure(request(8000, NAME), "auto") is False  # a Host says nothing; the port does
    assert cookie_secure(request(8000, "127.0.0.1:8000", "https"), "auto") is True
    with _db(desktop).write() as conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (ds.META_KEY,))
    assert state.public_url() == state.settings.public_url


def test_a_server_has_no_sharing_route_no_sharing_port_and_ignores_the_row(
    server: TestClient,
) -> None:
    _account(server)
    _store(server)
    server.app.dependency_overrides[current_principal] = lambda: OWNER  # type: ignore[attr-defined]
    assert (
        server.put(
            "/api/desktop/sharing", json={"host": NAME}, headers={"origin": "http://127.0.0.1:8000"}
        ).status_code
        == 404
    )
    assert server.get("/api/desktop/sharing").status_code == 404
    assert server.get("/api/health", headers={"host": NAME}).status_code == 403
    assert _on_sharing_port(server).get("/api/health", headers={"host": NAME}).status_code == 403
    assert server.app.state.sharing is None  # type: ignore[attr-defined]
    state = server.app.state.chl  # type: ignore[attr-defined]
    assert state.public_url() == state.settings.public_url


class FakeServer:
    """A uvicorn.Server stand-in: the real listener is proved by the Mac lab (m16); here the open/close LOGIC runs in memory.
    With a `gate` it is still STARTING (no `servers` yet, not `started`) until the gate is set, like uvicorn before `create_server`
    has returned; a socket closed meanwhile makes its start-up fail, as `create_server(sock=...)` does."""

    def __init__(self, die_before_start: bool = False, gate: asyncio.Event | None = None) -> None:
        self.started = False
        self.should_exit = self.force_exit = False
        self.die, self.gate = die_before_start, gate
        self.aborted: list[str] = []
        self.listeners_closed = 0
        self.cancelled = 0
        outer = self

        class Listener:
            def close(self) -> None:
                outer.listeners_closed += 1

        class Transport:
            def abort(self) -> None:
                outer.aborted.append("conn")

        class Task:
            def cancel(self) -> None:
                outer.cancelled += 1

        self._listener = (
            Listener()
        )  # `servers` does not exist yet: uvicorn makes it in `startup`, as the real one does
        self.server_state = SimpleNamespace(
            connections=[SimpleNamespace(transport=Transport())], tasks=[Task()]
        )

    async def serve(self, sockets=None) -> None:  # noqa: ANN001
        self.context = copy_context()  # what every request on this port starts with
        if self.die:
            return
        while self.gate is not None and not self.gate.is_set() and not self.should_exit:
            await asyncio.sleep(0)
        if sockets and sockets[0].closed:
            raise OSError("the socket was closed before the server listened")
        self.servers = [self._listener]
        self.started = True
        while not self.should_exit:
            await asyncio.sleep(0)


class FakeSocket:
    def __init__(self) -> None:
        self.closed = False

    def listen(self, backlog: int) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def _port(servers: list[FakeServer], socks: list[FakeSocket], *, gated: bool = False):  # noqa: ANN202
    """A SharingPort over fakes; `servers`/`socks` collect what it made; with `gated` every server starts only when `gate` is set."""
    from crewhub_loops.sharing_port import SharingPort

    gate = asyncio.Event()

    def make(config):  # noqa: ANN001, ANN202
        servers.append(FakeServer(gate=gate if gated else None))
        return servers[-1]

    def bind(host, port):  # noqa: ANN001, ANN202
        socks.append(FakeSocket())
        return socks[-1]

    return SharingPort(None, "127.0.0.1", 8001, bind=bind, make_server=make), gate


async def _ticks(n: int = 5) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


def test_the_sharing_port_opens_serves_and_closes_at_once() -> None:
    from crewhub_loops import sharing_port

    async def run() -> None:
        servers: list[FakeServer] = []
        socks: list[FakeSocket] = []
        sharing, _gate = _port(servers, socks)
        assert not sharing.listening and not sharing_port._OPEN  # noqa: SLF001
        await sharing.reconcile(lambda: True)
        assert sharing.listening and servers[0].started and sharing in sharing_port._OPEN  # noqa: SLF001
        await sharing.reconcile(lambda: True)  # twice: one server
        assert len(servers) == 1
        await sharing.reconcile(
            lambda: False
        )  # at once: the listener closed, the open connection aborted, the running request cancelled
        assert not sharing.listening and not sharing_port._OPEN  # noqa: SLF001
        assert servers[0].should_exit and servers[0].force_exit and socks[0].closed
        assert (servers[0].listeners_closed, servers[0].aborted, servers[0].cancelled) == (
            1,
            ["conn"],
            1,
        )
        await sharing.reconcile(lambda: True)  # and it opens again
        assert sharing.listening and len(servers) == 2
        await sharing.reconcile(lambda: False)
        assert not sharing.listening

    asyncio.run(run())


def test_the_sharing_port_belongs_to_no_request() -> None:
    """It is opened by one request and serves every later one: it carries nothing of the first."""
    from crewhub_loops.db.connection import still_holds

    async def run() -> None:
        servers: list[FakeServer] = []
        sharing, _gate = _port(servers, [])
        token = still_holds.set(SimpleNamespace())  # type: ignore[arg-type]
        try:
            await sharing.reconcile(lambda: True)
        finally:
            still_holds.reset(token)
        await sharing.reconcile(lambda: False)
        assert len(servers[0].context) == 0

    asyncio.run(run())


def test_a_taken_sharing_port_or_a_server_that_dies_leaves_nothing_open() -> None:
    from crewhub_loops import sharing_port
    from crewhub_loops.sharing_port import SharingPort

    def taken(host, port):  # noqa: ANN001, ANN202
        raise OSError("in use")

    async def run() -> None:
        busy = SharingPort(None, "127.0.0.1", 8001, bind=taken)
        with pytest.raises(OSError):
            await busy.reconcile(lambda: True)
        assert not busy.listening
        sock = FakeSocket()
        dying = SharingPort(
            None,
            "127.0.0.1",
            8001,
            bind=lambda h, p: sock,
            make_server=lambda c: FakeServer(die_before_start=True),
        )
        with pytest.raises(OSError):
            await dying.reconcile(lambda: True)
        assert not dying.listening and not sharing_port._OPEN  # noqa: SLF001
        assert sock.closed
        await sharing_port.close_all()

    asyncio.run(run())


def test_switching_off_while_the_port_is_still_starting_closes_it() -> None:
    """CL-356: the off request meets an open that has not got its servers yet (uvicorn before `create_server` returned)."""
    from crewhub_loops import sharing_port

    async def run() -> None:
        servers: list[FakeServer] = []
        socks: list[FakeSocket] = []
        sharing, gate = _port(servers, socks, gated=True)
        state = {"on": True}
        opening = asyncio.create_task(sharing.reconcile(lambda state=state: state["on"]))
        await _ticks()
        assert (
            servers and not servers[0].started and not hasattr(servers[0], "servers")
        )  # still starting
        state["on"] = False  # the owner switches it off now
        closing = asyncio.create_task(sharing.reconcile(lambda state=state: state["on"]))
        await _ticks()
        assert not closing.done()  # serialized: it waits for the open that is in flight
        gate.set()
        await asyncio.gather(opening, closing)
        assert not sharing.listening and not sharing_port._OPEN  # noqa: SLF001
        assert socks[0].closed and set(servers[0].aborted) == {"conn"} and servers[0].should_exit

    asyncio.run(run())


def test_two_requests_in_either_order_leave_the_port_as_the_last_state_says() -> None:
    """CL-356: A (on) is opening, B (off) arrives; and the other way round. The state B and A read AFTER they hold the lock decides, never the order of arrival."""
    from crewhub_loops import sharing_port

    async def run() -> None:
        for first, second in ((True, False), (False, True)):
            servers: list[FakeServer] = []
            socks: list[FakeSocket] = []
            sharing, gate = _port(servers, socks, gated=True)
            state = {"on": first}
            a = asyncio.create_task(sharing.reconcile(lambda state=state: state["on"]))
            await _ticks()
            state["on"] = second  # the later PUT has stored its state
            b = asyncio.create_task(sharing.reconcile(lambda state=state: state["on"]))
            gate.set()
            await asyncio.gather(a, b)
            assert sharing.listening is second, (first, second)
            assert (sharing in sharing_port._OPEN) is second  # noqa: SLF001
            await sharing.shutdown()
            assert not sharing.listening

    asyncio.run(run())


def test_the_engine_stopping_cuts_a_start_short_and_nothing_opens_again() -> None:
    from crewhub_loops import sharing_port

    async def run() -> None:
        servers: list[FakeServer] = []
        socks: list[FakeSocket] = []
        sharing, _gate = _port(
            servers, socks, gated=True
        )  # the gate is never set: the start would hang
        opening = asyncio.create_task(sharing.reconcile(lambda: True))
        await _ticks()
        assert servers and not servers[0].started
        await (
            sharing_port.close_all()
        )  # what serve.Server.shutdown calls: it does not wait for the start
        await opening  # no error: the open was cut short
        assert not sharing.listening and not sharing_port._OPEN  # noqa: SLF001
        assert socks[0].closed and set(servers[0].aborted) == {"conn"}
        await sharing.reconcile(lambda: True)  # a late request after the stop
        assert len(servers) == 1 and not sharing.listening

    asyncio.run(run())


def test_a_stop_before_uvicorn_made_its_servers_is_safe() -> None:
    """CL-356 (outside review round 1, P2): a real Uvicorn server has no `servers` before its start-up begins; _abort() must not raise."""
    from crewhub_loops.sharing_port import SharingPort

    bare = SimpleNamespace(should_exit=False, force_exit=False)  # no servers, no server_state
    sock = FakeSocket()
    SharingPort._abort(bare, sock)  # noqa: SLF001
    assert bare.should_exit and bare.force_exit and sock.closed
    SharingPort._abort(None, sock)  # noqa: SLF001


def test_a_stop_during_the_database_read_or_the_bind_opens_nothing() -> None:
    from crewhub_loops.sharing_port import SharingPort

    async def run() -> None:
        servers: list[FakeServer] = []
        socks: list[FakeSocket] = []
        sharing, _gate = _port(servers, socks)

        def want() -> bool:  # the engine begins to stop while the database is read
            sharing._closing = True  # noqa: SLF001
            return True

        await sharing.reconcile(want)
        assert not servers and not socks and not sharing.listening

        late = SharingPort(
            None,
            "127.0.0.1",
            8001,
            bind=lambda h, p: _stopped_while_binding(late),
            make_server=lambda c: pytest.fail("no server"),
        )
        await late.reconcile(
            lambda: True
        )  # the stop came while binding: the socket is closed, no server is made
        assert not late.listening and bound_socks[0].closed

    def _stopped_while_binding(port: SharingPort) -> FakeSocket:
        port._closing = True  # noqa: SLF001
        bound_socks.append(FakeSocket())
        return bound_socks[-1]

    bound_socks: list[FakeSocket] = []
    asyncio.run(run())


def test_a_cancelled_request_still_commits_and_reconciles_as_one_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finish the cancelled off-write after a later on-write. The port must follow the database."""
    from crewhub_loops.api.routers.desktop_sharing import _change, _unsplit
    from crewhub_loops.db.connection import Database
    from world_db import migrated

    db = Database(":memory:")
    migrated(db)
    state = SimpleNamespace(db=db, bus=None, settings=SimpleNamespace(port=8000))
    client = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(chl=state)))
    _account(client)
    _store(client)

    async def run() -> None:
        entered = asyncio.get_running_loop().create_future()
        release = asyncio.Event()

        async def in_memory(fn, *args, **kwargs):
            if fn is ds.set_host and kwargs["host"] is None:
                entered.set_result(asyncio.current_task())
                await release.wait()
            return fn(*args, **kwargs)

        monkeypatch.setattr(db.workers, "run_sync", in_memory)
        port = FakeSharing()
        port.listening = True
        off = asyncio.create_task(_unsplit(_change(state, port, OWNER_ID, OWNER_ID, None)))
        await asyncio.wait((off, entered), return_when=asyncio.FIRST_COMPLETED)
        assert entered.done()
        write = entered.result()
        off.cancel()
        with pytest.raises(asyncio.CancelledError):
            await off
        assert not write.done()
        await port.close()
        await _unsplit(_change(state, port, OWNER_ID, OWNER_ID, NAME))
        assert port.listening and ds.stored(db) == NAME
        release.set()
        await write
        assert ds.stored(db) is None and not port.listening
        assert port.calls == [True, False]

    try:
        asyncio.run(run())
    finally:
        db.close()


def test_the_engine_stopping_marks_a_port_that_is_closed_right_now_too() -> None:
    """CL-358 (the outside review): a shielded on-write that finishes during the shutdown must not open a socket on a port that was closed when the engine began to stop."""
    from crewhub_loops import sharing_port

    async def run() -> None:
        servers: list[FakeServer] = []
        socks: list[FakeSocket] = []
        sharing, _gate = _port(servers, socks)
        await sharing.reconcile(lambda: True)
        await sharing.reconcile(lambda: False)  # closed now: not in _OPEN
        never, _g = _port(servers, socks)  # and one that was never opened
        assert not sharing_port._OPEN  # noqa: SLF001
        await sharing_port.close_all()  # what serve.Server.shutdown calls
        made = len(servers)
        await sharing.reconcile(lambda: True)  # the late on-write finishes after the stop
        await never.reconcile(lambda: True)
        assert len(servers) == made and not sharing.listening and not never.listening

    asyncio.run(run())


def test_the_error_of_a_step_nobody_awaits_any_more_gets_one_log_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    from crewhub_loops.api.routers.desktop_sharing import _unsplit

    go = asyncio.Event()

    async def failing() -> None:
        await go.wait()
        raise OSError("the secret detail is not logged")

    async def run() -> None:
        caller = asyncio.ensure_future(_unsplit(failing()))  # type: ignore[arg-type]
        await asyncio.sleep(0)
        caller.cancel()  # the request is cancelled; the step goes on
        with pytest.raises(asyncio.CancelledError):
            await caller
        go.set()
        for _ in range(5):
            await asyncio.sleep(0)
        # a step that is awaited and fails reports to its caller, not to the log
        with pytest.raises(OSError):
            await _unsplit(failing())  # type: ignore[arg-type]

    with caplog.at_level(logging.WARNING):
        asyncio.run(run())
    lines = [r.getMessage() for r in caplog.records if "sharing:" in r.getMessage()]
    assert lines == ["sharing: a change whose request was cancelled failed (OSError)"]


def test_close_all_marks_every_port_before_it_waits_for_any_of_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hold both reads until the first cleanup starts. All ports must be marked by then."""
    import weakref

    from crewhub_loops import sharing_port

    async def run() -> None:
        servers: list[FakeServer] = []
        socks: list[FakeSocket] = []
        monkeypatch.setattr(sharing_port, "_ALL", weakref.WeakSet())
        first, _g1 = _port(servers, socks)
        second, _g2 = _port(servers, socks)
        release = asyncio.Event()
        both_reading = asyncio.Event()
        started = 0

        async def read(fn):
            nonlocal started
            started += 1
            if started == 2:
                both_reading.set()
            await release.wait()
            return fn()

        finish = sharing_port.SharingPort.finish_shutdown

        async def finish_after_marking(port):
            assert first._closing and second._closing
            release.set()
            await finish(port)

        monkeypatch.setattr(sharing_port, "run_daemon", read)
        monkeypatch.setattr(sharing_port.SharingPort, "finish_shutdown", finish_after_marking)
        tasks = [asyncio.create_task(port.reconcile(lambda: True)) for port in (first, second)]
        await both_reading.wait()
        await sharing_port.close_all()
        assert release.is_set()
        await asyncio.gather(*tasks)
        assert not servers and not first.listening and not second.listening

    asyncio.run(run())


def test_a_password_typed_in_the_id_field_of_a_failed_login_reaches_no_log_file(
    server: TestClient, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """CL-439 (the coordinator): the login id is NEVER logged, not even hashed: "a failed login" and nothing else. A person who types the password into the id field must find it in NO log, at any level (a future level
    change cannot reopen it): a file handler on the root logger at DEBUG collects every record of every logger while the level is INFO and then DEBUG."""
    typed = (
        "Correct-Horse-Battery-9!",
        "x" * 30 + "-Correct-Horse-Battery",
    )  # an ordinary id, and a long one
    logfile = tmp_path / "everything.log"
    root = logging.getLogger()
    handler = logging.FileHandler(logfile)
    handler.setLevel(logging.DEBUG)
    before = root.level
    root.addHandler(handler)
    try:
        for level in (logging.INFO, logging.DEBUG):
            root.setLevel(level)
            with caplog.at_level(level):
                for secret in typed:
                    sent = server.post(
                        "/api/auth/login",
                        json={"id": secret, "password": "not-the-password"},
                        headers={"origin": "http://127.0.0.1:8000"},
                    )
                    assert sent.status_code in (401, 429), sent.status_code
    finally:
        handler.flush()
        root.removeHandler(handler)
        handler.close()
        root.setLevel(before)
    written = logfile.read_text()
    assert "auth: a failed login" in written  # the event is still said
    for secret in typed:
        assert secret not in written and secret not in caplog.text
        assert secret[:12] not in written  # not even a piece of it
    for other in tmp_path.rglob("*.log*"):
        assert typed[0] not in other.read_text(errors="replace"), other


def test_a_damaged_password_hash_logs_a_failed_login_and_not_the_account_id(
    server: TestClient,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-439 (outside review round 1): the branch of an unusable hash (the Argon2 verify raises something that is neither a mismatch nor an invalid hash) writes "a failed login" and NOT the account's id."""
    import argon2

    account = "damaged-hash-owner-7"
    with _db(server).write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', 'Damaged', ?)",
            (account, now_iso()),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, password_hash, updated_at) VALUES (?, 'member', ?, ?)",
            (account, "$argon2id$v=19$m=8,t=1,p=1$c2FsdHNhbHQ$aGFzaGhhc2g", now_iso()),
        )

    def broken(*_a: object, **_k: object) -> bool:
        raise RuntimeError("the hasher failed in a way that is not a mismatch")

    monkeypatch.setattr(argon2.PasswordHasher, "verify", broken)
    logfile = tmp_path / "damaged.log"
    root = logging.getLogger()
    handler = logging.FileHandler(logfile)
    handler.setLevel(logging.DEBUG)
    before = root.level
    root.addHandler(handler)
    try:
        for level in (logging.INFO, logging.DEBUG):
            root.setLevel(level)
            with caplog.at_level(level):
                sent = server.post(
                    "/api/auth/login",
                    json={"id": account, "password": "whatever-it-is"},
                    headers={"origin": "http://127.0.0.1:8000"},
                )
                assert sent.status_code in (401, 429), sent.status_code
    finally:
        handler.flush()
        root.removeHandler(handler)
        handler.close()
        root.setLevel(before)
    written = logfile.read_text()
    assert "auth: a failed login" in written
    assert account not in written and account not in caplog.text
