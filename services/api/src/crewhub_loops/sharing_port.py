"""CL-347: the SHARING PORT of the desktop app. A second listener of the same process, on 127.0.0.1
only, open ONLY while the owner shares the app over Tailscale (and an account exists).

Why a port of its own (the outside review, round 1, P1): `tailscale serve` passes the client's Host
header through, so a Host can never tell a tailnet client from the shell. What does tell them apart
is the
socket the request came in on (`scope["server"]`, set by the server from the listening socket,
not by the client). `tailscale serve` points ONLY at this port; on it the guard
(`api/security.py`)
demands the shared name as the Host, and the proof and setup routes do not exist. The main port
refuses the shared name and stays the only road of the window and of the proof.

It serves the SAME ASGI app object as the main server (one database, one bus, the same
middleware), with the lifespan off (the main server owns it) and no signal handlers (it owns
those too).
`close()` is immediate: the listener is closed, every open connection is aborted, every running
request is cancelled.
"""

import asyncio
import contextlib
import logging
import socket
import time
import weakref
from collections.abc import Callable, Iterator
from contextvars import Context

import uvicorn
from starlette.types import ASGIApp

from crewhub_loops.fault_record import outside
from crewhub_loops.serve import AbortingHttpProtocol, bind_tcp
from crewhub_loops.shutdown import DatabaseWorkers, run_daemon

log = logging.getLogger(__name__)
LIMIT_CONCURRENCY = 64
START_WAIT_S = 5.0  # a listener that has not started by then is given up (nothing is left open)
_OPEN: set["SharingPort"] = set()
_ALL: "weakref.WeakSet[SharingPort]" = (
    weakref.WeakSet()
)  # every instance, open or not: the engine stopping marks them ALL as closing


class SharingServer(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield  # the main server owns SIGTERM/SIGINT


class SharingPort:
    """`bind` and `make_server` are the seams of the tests: a fake server object drives the
    open/close logic in memory. The real ones are the defaults.

    CL-356: every change goes through `reconcile(want)`, one at a time (a lock), and `want` is
    asked AFTER the lock is held, so the last reconcile always matches the database at that
    moment, whatever order two requests arrived in. `shutdown()` (the engine stops) sets a
    closing flag and tears the listener down without waiting for the lock, so an open that is
    still starting is cut short, not waited for."""

    def __init__(
        self,
        app: ASGIApp,
        host: str,
        port: int,
        *,
        bind: Callable[[str, int], socket.socket] = bind_tcp,
        make_server: Callable[[uvicorn.Config], uvicorn.Server] = SharingServer,
        workers: DatabaseWorkers | None = None,
    ) -> None:
        self.app, self.host, self.port = app, host, port
        self._bind, self._make_server = bind, make_server
        self._workers = workers
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task[None] | None = None
        self._sock: socket.socket | None = None
        self._lock = asyncio.Lock()
        self._closing = False
        _ALL.add(self)

    @property
    def listening(self) -> bool:
        return self._task is not None and not self._task.done()

    async def reconcile(self, want: Callable[[], bool]) -> None:
        """Make the port match `want()`, read once the lock is held. OSError when the port is
        taken (nothing is left open)."""
        async with self._lock:
            if self._closing:
                await self._close()
                return
            if self._workers is None:
                wanted = await run_daemon(want)
            else:
                wanted = await self._workers.run_sync(want)
            if self._closing:  # the engine began to stop while the database was read
                await self._close()
                return
            if wanted:
                await self._open()
            else:
                await self._close()

    def mark_closing(self) -> None:
        """Synchronous: nothing opens again, and an open in flight is cut short at once."""
        self._closing = True
        self._abort(self._server, self._sock)

    async def finish_shutdown(self) -> None:
        async with self._lock:
            await self._close()

    async def shutdown(self) -> None:
        """The engine stops: `mark_closing`, then wait for the lock and clean up."""
        self.mark_closing()
        await self.finish_shutdown()

    async def _open(self) -> None:
        if self.listening:
            return
        if self._closing:
            return
        outside()
        sock = self._bind(self.host, self.port)
        if self._closing:  # stopped while binding: nothing is left open
            sock.close()
            return
        sock.listen(128)
        config = uvicorn.Config(
            self.app,
            http=AbortingHttpProtocol,
            host=self.host,
            port=self.port,
            proxy_headers=False,
            server_header=False,
            lifespan="off",
            access_log=False,
            limit_concurrency=LIMIT_CONCURRENCY,
            timeout_graceful_shutdown=1,
        )
        server = self._make_server(config)
        self._server, self._sock = server, sock
        # An empty context: the port serves every later request, so it carries nothing of this one
        task = asyncio.get_running_loop().create_task(
            server.serve(sockets=[sock]), context=Context()
        )
        self._task = task
        _OPEN.add(self)  # from here on `close_all` can reach it, started or not
        deadline = time.monotonic() + START_WAIT_S
        while not server.started and not task.done() and not self._closing:
            if time.monotonic() > deadline:
                break
            await asyncio.sleep(0.005)
        if self._closing:
            await self._close()
            return
        if not server.started:  # it died before it listened, or never did
            await self._close()
            raise OSError(f"the sharing port {self.port} could not be served")

    @staticmethod
    def _abort(server: uvicorn.Server | None, sock: socket.socket | None) -> None:
        """At once, and safe while the server is still starting: the socket is closed first (a
        start-up that has not made `server.servers` yet then fails at its `create_server`), then
        every listener, every open connection and every running request."""
        if server is None:
            return
        # `servers` exists only once Uvicorn's start-up has begun (it is made in `startup`):
        # a stop between the task's creation and its first step finds a server without it
        server.should_exit = True
        server.force_exit = True
        if sock is not None:
            sock.close()
        for listener in list(getattr(server, "servers", [])):
            listener.close()
        state = getattr(server, "server_state", None)
        for connection in list(getattr(state, "connections", [])):
            transport = getattr(connection, "transport", None)
            if transport is not None:
                transport.abort()
        for running in list(getattr(state, "tasks", [])):
            running.cancel()

    async def _close(self) -> None:
        outside()
        _OPEN.discard(self)
        server, task, sock = self._server, self._task, self._sock
        self._server = self._task = self._sock = None
        self._abort(server, sock)
        if task is not None:
            with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=3)


async def close_all() -> None:
    """The engine stops: EVERY instance is marked as closing, also one that is closed right
    now, so a late change (a shielded write that finishes during the shutdown) never opens a
    socket again. All are marked (and aborted) synchronously FIRST, then their cleanups are
    awaited: while one waits for its lock, no other can still bind."""
    ports = list(_ALL)
    for port in ports:
        port.mark_closing()
    for port in ports:
        await port.finish_shutdown()
