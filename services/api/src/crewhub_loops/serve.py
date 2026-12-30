"""Entrypoint: one app, one uvicorn server, two prebound listeners (PLAN §3).

A Unix socket at `CHL_SOCKET_PATH` (0600) and TCP on `CHL_HOST`:`CHL_PORT` are bound here and
handed to `uvicorn.Server.run(sockets=[...])`, so both share one lifespan, one bus and one
database connection. (`--uds` plus `--port` would not give both: with `uds` set, uvicorn ignores
host and port; uvicorn's own `--uds` path also creates the socket 0666.)
"""

import asyncio
import logging
import os
import signal
import socket
import sqlite3
import stat
import sys
import threading
from collections.abc import Callable, Coroutine
from pathlib import Path
from types import FrameType
from typing import Any

import uvicorn
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from uvicorn.protocols.http.httptools_impl import HttpToolsProtocol

from crewhub_loops import (
    backup_gate,
    desktop_proof,
    disk_room,
    half_journal,
    has_run,
    migration_copy,
    owner_lock,
)
from crewhub_loops.api.bus import close_all
from crewhub_loops.api.stream import ABORT_KEY
from crewhub_loops.db.migrate import (
    MIGRATIONS_DIR,
    SchemaNewer,
    discover,
    guard_schema,
    newer_allowed,
)
from crewhub_loops.domain import journal_days, schedule
from crewhub_loops.fault_record import outside
from crewhub_loops.settings import Settings
from crewhub_loops.shutdown import STOP_S, ShutdownClock, close_process_pools

# Windows only (CL-457): Windows has no fcntl (no flock). Only the Unix socket's lock
# (`_take_lock`) uses it, and the sidecar binds no Unix socket on Windows (it serves TCP only).
if sys.platform != "win32":
    import fcntl

log = logging.getLogger("crewhub_loops.serve")


class SocketPathError(RuntimeError):
    """The socket path is unusable; the server refuses to start."""


Identity = tuple[int, int]  # (st_dev, st_ino) of the socket file we inspected or created


def _identity(path: Path) -> Identity | None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    return (st.st_dev, st.st_ino)


def unlink_if_same(path: Path, identity: Identity) -> bool:
    """Remove `path` only while it still is the file identified by `identity`.

    (A tiny window between the check and the unlink remains; the lifecycle lock closes it against
    every other instance of this server, and the shared uid is the trust boundary anyway.)
    """
    if _identity(path) != identity:
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def prepare_parent(directory: Path) -> None:
    """The socket directory must be a real directory owned by us and closed to group and world;
    a missing one is created 0700."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = os.lstat(directory)
    if not stat.S_ISDIR(st.st_mode):  # a symlink to a directory is refused too (lstat)
        raise SocketPathError(f"{directory} is not a real directory; refusing to start")
    if st.st_uid != os.getuid():
        raise SocketPathError(f"{directory} is not owned by this user; refusing to start")
    if st.st_mode & 0o022:
        raise SocketPathError(f"{directory} is writable by group or others; refusing to start")


def prepare_socket_path(path: Path) -> None:
    """Make `path` free for `bind`, or raise `SocketPathError` (call with the lock held).

    - missing: fine;
    - not a socket (file, directory, symlink): refuse, never delete it;
    - a socket that accepts a connection: another server owns it, refuse;
    - a socket nobody listens on: stale, unlink (only if it is still the inspected inode).
    """
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(st.st_mode):
        raise SocketPathError(f"{path} exists and is not a socket; refusing to start")
    inspected = (st.st_dev, st.st_ino)
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.settimeout(2.0)
        probe.connect(str(path))
    except ConnectionRefusedError:
        if not unlink_if_same(path, inspected):  # stale: nobody listens on the inspected file
            raise SocketPathError(f"{path} changed while it was inspected; refusing") from None
        return
    except OSError as exc:  # timeout, permission, …: not provably stale
        raise SocketPathError(
            f"cannot tell whether {path} is in use ({type(exc).__name__}); refusing"
        ) from exc
    finally:
        probe.close()
    raise SocketPathError(f"{path} is a live socket (another server is running); refusing to start")


class UnixListener:
    """The bound socket plus what keeps it ours: the lifecycle lock and the file's identity."""

    def __init__(self, sock: socket.socket, path: Path, lock_fd: int, identity: Identity) -> None:
        self.sock = sock
        self.path = path
        self._lock_fd: int | None = lock_fd
        self.identity = identity

    def close(self) -> None:
        """Close, remove the socket file only if it is still ours, release the lock."""
        self.sock.close()
        unlink_if_same(self.path, self.identity)
        if self._lock_fd is not None:
            os.close(self._lock_fd)  # closing drops the flock
            self._lock_fd = None


def _take_lock(path: Path) -> int:
    """`flock` on `<socket>.lock` in the same directory: one starting or running server per path.
    The lock file itself is never removed (removing it would reopen the race)."""
    lock_path = path.with_name(path.name + ".lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise SocketPathError(
            f"{lock_path} is locked: another server is starting or running on {path}"
        ) from None
    return fd


def bind_unix(path: Path) -> UnixListener:
    """Lock, validate, clear a stale socket, bind. The file is born 0600 (umask 0177 while binding;
    no pathname chmod afterwards, so nothing can be redirected by swapping the path)."""
    prepare_parent(path.parent)
    lock_fd = _take_lock(path)
    sock: socket.socket | None = None
    try:
        prepare_socket_path(path)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            sock.bind(str(path))
        finally:
            os.umask(old_umask)
        identity = _identity(path)
        if identity is None:
            raise SocketPathError(f"{path} vanished right after bind")
        sock.setblocking(False)
    except BaseException:
        if sock is not None:
            sock.close()
        os.close(lock_fd)
        raise
    return UnixListener(sock, path, lock_fd, identity)


def bind_tcp(host: str, port: int) -> socket.socket:
    outside()  # also the sharing port, which a request opens
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
    except BaseException:
        sock.close()
        raise
    sock.setblocking(False)
    return sock


# Bounded admission: uvicorn answers 503 beyond this many connections/tasks. At the stop signal
# the open event streams end at once (`Server.shutdown` below), so what shutdown waits for is the
# ordinary requests in flight: this long, then they are cancelled. compose's `stop_grace_period`
# for the api is 15 s, above this (CL-274).
LIMIT_CONCURRENCY = 256
GRACEFUL_SHUTDOWN_S = 3
# Uvicorn pauses for 0.1 s before its timed drain. Leave room for that pause
# and for lifespan cleanup inside the shared deadline (Compose allows 15 s).
HANDOFF_S = 0.5
# systemd and the launcher both pass on the same stop, at almost the same moment. A signal later
# than this, counted from when Python gets to it, is a new one: the server still finishes its own
# four seconds, as it always did, but after a SIGTERM it does not wait for a longer write.
SAME_STOP_S = 1.0


class AbortingHttpProtocol(HttpToolsProtocol):
    """uvicorn's httptools protocol, plus `scope[ABORT_KEY]`: the connection's `transport.abort`.

    ASGI has no way to drop a connection immediately (uvicorn only ever `close()`s, which waits for
    buffered output); the stream code uses this to cut off a client that stopped reading.
    """

    def on_message_begin(self) -> None:
        super().on_message_begin()
        self.scope[ABORT_KEY] = self.transport.abort  # type: ignore[literal-required]


def one_sentence_when_full(app: ASGIApp, settings: Settings) -> ASGIApp:
    """CL-963: a start that fails because the disk is full says that in one sentence, in place of
    the page of Python errors. Any other failure is said as it was."""

    async def lifespan(scope: Scope, receive: Receive, send: Send) -> None:
        failed: Message | None = None

        async def held(message: Message) -> None:
            nonlocal failed
            if message["type"] == "lifespan.startup.failed":
                failed = message
            else:
                await send(message)

        try:
            await app(scope, receive, held)
        except Exception as exc:
            if failed is not None:
                if disk_room.is_why(exc, folders := disk_room.of(settings)):
                    # a migration or a seed can be in already: nothing is said about that
                    said = disk_room.sentence(folders, unchanged=False)
                    log.error("%s (%s)", said, type(exc).__name__)
                    failed = {**failed, "message": ""}
                await send(failed)
            raise

    async def entry(scope: Scope, receive: Receive, send: Send) -> None:
        await (lifespan if scope["type"] == "lifespan" else app)(scope, receive, send)

    return entry


class AppFactory:
    """Keep the deadline local to the server and the app it starts."""

    def __init__(self, settings: Settings, found: journal_days.Found | None = None) -> None:
        self.shutdown = ShutdownClock()
        self.settings = settings
        self.found = found

    def __call__(self) -> ASGIApp:
        from crewhub_loops.api.main import create_app

        return one_sentence_when_full(
            create_app(shutdown=self.shutdown, found=self.found), self.settings
        )


async def close_sharing(
    shutdown: ShutdownClock, close: Callable[[], Coroutine[Any, Any, None]]
) -> None:
    """Bound the sharing drain, including a port waiting for an in-flight database read."""
    if shutdown.sharing_timed_out:
        return
    cleanup = asyncio.create_task(close())
    try:
        # wait_for waits for cancellation too. A sharing server can absorb that
        # cancellation, and a read already running in a worker may still use the DB.
        done, _ = await asyncio.wait((cleanup,), timeout=max(0.0, shutdown.remaining() - HANDOFF_S))
        if done:
            cleanup.result()
        else:
            shutdown.sharing_timed_out = True
            log.warning("Sharing shutdown timed out. Its database may still be in use.")
    finally:
        if not cleanup.done():
            cleanup.cancel()


class Server(uvicorn.Server):
    """uvicorn's server, plus: when it starts to shut down, every open event stream is ended first.

    uvicorn stops accepting at once and then WAITS for open requests, and an event stream never
    ends by itself, so without this the api refused every new call for the whole graceful time
    (CL-274). The lifespan shutdown is too late (it runs after the connections are gone) and
    `handle_exit` is a signal handler (it could land while the loop thread holds the bus lock),
    so the hook is `shutdown`, which runs in the loop."""

    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.shutdown_clock = (
            config.app.shutdown if isinstance(config.app, AppFactory) else ShutdownClock()
        )
        self.asked_at: float | None = None
        self.terminated = False

    copies: Path | None = None  # CL-926: where the copies of an update are

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        if self.started and self.copies:
            migration_copy.close_set(self.copies)

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        # CL-321: the engine stops signing the moment it is told to stop
        # (a signal handler: synchronous, before anything else)
        desktop_proof.clear_material()
        self.shutdown_clock.begin()
        now = self.shutdown_clock.now()
        if self.asked_at is None:
            self.asked_at = now
        elif now - self.asked_at > SAME_STOP_S:
            if not self.shutdown_clock.remaining():  # the stop hangs, in a plugin: at once
                signal.signal(sig, signal.SIG_DFL)
                signal.raise_signal(sig)
            return super().handle_exit(sig, frame)
        if sig == signal.SIGTERM:
            # Not to uvicorn: it would send it to itself while a write is open. `serve` does it.
            self.should_exit = self.terminated = True
        elif not self.should_exit:  # (twice would skip the end of the stop)
            super().handle_exit(sig, frame)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        # CL-321: FIRST, synchronously, before the listeners are released: a request
        # still open (its body withheld) can no longer be signed, so a program that takes
        # the freed port cannot relay a fresh challenge to it.
        desktop_proof.clear_material()
        self.shutdown_clock.begin()  # also covers exits without a signal, e.g. the parent watcher
        from crewhub_loops import sharing_port  # CL-347: the sharing port is closed first, at once

        await close_sharing(self.shutdown_clock, sharing_port.close_all)
        close_all()
        # Charge earlier work, including sharing, before giving uvicorn its whole seconds.
        configured = self.config.timeout_graceful_shutdown
        limit = GRACEFUL_SHUTDOWN_S if configured is None else configured
        self.config.timeout_graceful_shutdown = max(
            0, min(limit, int(self.shutdown_clock.remaining() - HANDOFF_S))
        )
        await super().shutdown(sockets)


def make_config(settings: Settings, found: journal_days.Found | None = None) -> uvicorn.Config:
    """`proxy_headers=False`: nginx is the only TCP client and forwarded headers are never
    trusted; the socket has no proxy at all. `found`: what this start saw before it migrated."""
    return uvicorn.Config(
        AppFactory(settings, found),
        factory=True,
        http=AbortingHttpProtocol,
        host=settings.host,
        port=settings.port,
        proxy_headers=False,
        server_header=False,
        lifespan="on",
        access_log=False,
        limit_concurrency=LIMIT_CONCURRENCY,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
    )


def serve(server: uvicorn.Server, unix: UnixListener, tcp_sock: socket.socket) -> None:
    """Run `server` on the two listeners; on the way out remove the socket file if it is ours."""
    try:
        server.run(sockets=[unix.sock, tcp_sock])
    finally:
        tcp_sock.close()
        unix.close()
        if isinstance(server, Server):
            lifespan = getattr(server, "lifespan", None)
            failed = lifespan is None or lifespan.error_occurred or lifespan.should_exit
            signal.signal(signal.SIGINT, signal.SIG_DFL)  # one more Ctrl-C ends any wait below
            end_itself(server.shutdown_clock, failed=failed, terminated=server.terminated)
    if isinstance(server, Server) and server.terminated:
        signal.raise_signal(signal.SIGTERM)  # so whoever started us sees how it ended


# Counted from the end of the stop's own 4 s. A job that does not listen keeps the time it always
# had; only then does the process end itself. An open write gets a little more, and
# after that the process waits for it. Compose ends the process after 15 s.
JOBS_S = 0.5
OPEN_WRITE_S = 0.8
STILL_WAITING_S = 5.0


def _jobs() -> list[threading.Thread]:
    """The threads that Python itself waits for at its exit."""
    main = threading.main_thread()
    return [t for t in threading.enumerate() if not t.daemon and t is not main]


def end_itself(
    clock: ShutdownClock,
    *,
    failed: bool,
    terminated: bool = False,
    leave: Callable[[int], Any] = os._exit,
) -> None:
    """End the process when a job that did not listen to the stop would keep it alive.

    Python waits at its exit for every thread that is not a daemon, so it stayed until Docker
    killed it (exit 137). Outside a container the stop signal ends the process (`terminated`), as
    uvicorn does it, but only here: with the database held. Process 1 ignores that signal.

    Only after the stop's last lines, and whichever way the process ends, only while holding the
    database: a write of ANY thread that is open is never cut off here (Python does not wait for
    the watchdog or a plugin's timer), and what was committed is already in the file. The owner lock
    is not released: it goes with the process, so no other server starts beside the job. An error
    stays visible: its text is logged and it keeps its exit code."""
    hold = clock.hold_database
    if hold is None:
        return  # the stop did not finish: Python's own exit
    error = sys.exc_info()[1]
    close_process_pools()
    for job in _jobs():
        job.join(max(0.0, clock.begin() + JOBS_S - clock.now()))
    until = clock.begin() + OPEN_WRITE_S
    while not hold(until - clock.now()):
        if clock.now() < until - 0.1:  # it did not wait
            return  # this thread's own, of a cancelled request: nobody can finish it any more
        log.warning(
            "The database is still in use %.0f s after the stop signal: the process waits for it",
            clock.now() - clock.begin() + STOP_S,
        )
        until = clock.now() + STILL_WAITING_S
    jobs = _jobs()
    if not jobs:
        return  # Python's own exit; the database stays held
    if isinstance(error, Exception):
        log.error("The server ended with an error", exc_info=error)
    log.warning("The process ends itself: %d job(s) did not stop", len(jobs))
    logging.shutdown()  # every line above is out before the process is gone
    if terminated and isinstance(error, KeyboardInterrupt | None):
        signal.raise_signal(signal.SIGTERM)
    leave(_exit_code(error, failed=failed))


def _exit_code(error: BaseException | None, *, failed: bool) -> int:
    if isinstance(error, SystemExit) and isinstance(error.code, int) and error.code:
        return error.code
    # Ctrl-C is a stop that was asked for, like SIGTERM: not an error to restart after.
    asked = error is None or isinstance(error, KeyboardInterrupt)
    return int(failed or not asked)


def refuse_newer_database(settings: Settings) -> int | None:
    """CL-292: look at the database file READ-ONLY (`mode=ro`: never created, no statement that
    writes) and stop with ONE sentence and exit code 3 when it is newer than this program, before
    anything is bound. What is true of the files: the look never changes the database's content,
    but on a WAL database SQLite may create or update the `-shm` side file even for a reader (the
    docs say so); `Database()` repeats the check before its first write."""
    path = settings.db_path
    if not path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
        try:
            have = int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error as exc:
        # A look that FAILS (the file briefly locked, unreadable) must not turn a healthy start into
        # a refusal, and must not pass in silence either: it is logged, and the start goes on to
        # `Database()`, which checks the same number BEFORE its first write (`check_opened`) and
        # refuses there. So skipping this look can never let a write through.
        log.warning(
            "could not look at the database before starting (%s): the schema is checked again"
            " before the first write",
            type(exc).__name__,
        )
        return None
    try:
        guard_schema(have, len(discover()), allowed=newer_allowed(settings.allow_newer_schema))
    except SchemaNewer as exc:
        log.error("%s", exc)
        sys.exit(3)
    return have


EXIT_REFUSED = 6  # another owner holds the database, or a migration has no backup proof


def migrate_only(
    settings: Settings, directory: Path = MIGRATIONS_DIR, *, anew: bool = False
) -> int:
    """`--migrate-only` (CL-536): run the pending migrations behind the same gate and return. It
    binds NO socket and NO port; the lock is already held by `main`. For the updater, between the
    backup and the switch of the release, and for `begin_anew`."""
    db = has_run.open_database(settings, anew=anew)
    try:
        with db.exclusive("one-shot migrate behind the backup gate: no other thread") as conn:
            done = backup_gate.migrate(conn, settings, directory)
        journal_days.command_begins(db)  # the next start then knows whose change it was
        return done
    finally:
        journal_days.command_ends(db)
        db.close()


def main() -> None:
    args = sys.argv[1:]
    if args not in ([], ["--migrate-only"], ["--migrate-only", "--migrate-damaged"]):
        print(
            "usage: python -m crewhub_loops.serve [--migrate-only [--migrate-damaged]]",
            file=sys.stderr,
        )
        sys.exit(2)
    if args:  # Ctrl-C ends it at once, also in the middle of a long check: nothing is half done
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    settings = Settings()
    servers: list[Server] = []
    try:
        _start(settings, args, servers)
    except (OSError, sqlite3.Error) as exc:
        folders = disk_room.of(settings)
        if not disk_room.is_why(exc, folders) or any(server.started for server in servers):
            raise
        # `--migrate-only` can have migrated before the disk was full
        said = disk_room.sentence(folders, unchanged=not args)
        log.error("%s (%s)", said, type(exc).__name__)
        sys.exit(1)


def _start(settings: Settings, args: list[str], servers: list[Server]) -> None:
    """`servers` gets the server, for who must know whether it had started."""
    try:  # CL-962: before the lock, which writes in the folder, and before any other line
        has_run.look(settings)
    except has_run.NotThere as exc:
        has_run.tell(settings, exc, typed=bool(args) or sys.stderr.isatty())  # args: a command
        sys.exit(has_run.EXIT_NOT_THERE)
    copies = migration_copy.wanted(settings)
    if copies and args and settings.db_path.is_file():
        try:
            due = migration_copy.is_due(settings)
        except backup_gate.BackupGateRefused as exc:
            log.error("%s", exc)
            sys.exit(EXIT_REFUSED)
        if not due:
            refuse_newer_database(settings)
            return  # nothing to migrate: also beside a running server, which holds the lock
    if settings.migration_copy == "off":
        log.info("migrations: CHL_MIGRATION_COPY=off: no copy of the database before a migration")
    try:
        # before anything reads or migrates the database; held until this process ends
        lock = owner_lock.take_for(settings)
    except owner_lock.OwnerLockError as exc:
        log.error("%s", exc)
        sys.exit(EXIT_REFUSED)
    started = False
    try:
        try:
            half_journal.take_back(settings)  # CL-962: before anything opens the database to write
        except backup_gate.BackupGateRefused as exc:
            log.error("%s", exc)
            sys.exit(EXIT_REFUSED)
        have, found = refuse_newer_database(settings), None
        try:
            if have is not None:
                backup_gate.check(settings, have, len(discover()))  # say why BEFORE anything binds
            if copies:  # CL-926: also before anything binds
                found = migration_copy.run(settings, lock, damaged_ok="--migrate-damaged" in args)
            if args:
                if sys.platform == "darwin" and settings.service_profile:
                    from crewhub_loops import service_handoff  # noqa: PLC0415 - Mac updates only

                    try:
                        service_handoff.wait_for_launchd(settings)
                    except service_handoff.HandoffError:
                        log.error(
                            "Could not confirm shutdown of this install's macOS agents. "
                            "After rollback, run `crewhub service restart`."
                        )
                        sys.exit(EXIT_REFUSED)
                migrate_only(settings)
                started = True
                return
        except backup_gate.BackupGateRefused as exc:
            log.error("%s", exc)
            sys.exit(EXIT_REFUSED)
        except has_run.NotThere as exc:  # it went away after the look
            log.error("%s", exc)
            sys.exit(has_run.EXIT_NOT_THERE)
        try:
            unix = bind_unix(settings.socket_path)
        except SocketPathError as exc:
            log.error("%s", exc)
            sys.exit(1)
        try:
            tcp_sock = bind_tcp(settings.host, settings.port)
        except OSError:
            unix.close()
            raise
        zone, source = schedule.install_zone_and_source()
        # CL-716: the zone Scheduled and the report archive count their days in, said once at start
        log.info(
            "the install's time zone: %s (%s); Scheduled and the report archive count days in it",
            zone,
            source,
        )
        server = Server(make_config(settings, found))
        servers.append(server)
        server.copies = settings.state_dir / "backup"  # also when this start makes none
        serve(server, unix, tcp_sock)
        started = server.started
    finally:
        if copies and not started:
            migration_copy.say_copies(settings)
        if lock is not None:
            lock.release()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
