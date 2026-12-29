"""CL-850 (part A): the world of the permission parity test, in memory through the real app.

One module-scoped app (`make_client`), one project every probe works in (`PROJECT`), and one
principal per catalogue caller kind. A probe is a function that sends ONE real request as a given
principal and returns the response; `refused` says whether the real guard refused the CALLER (401
or 403), as opposed to a request that passed the guards and then failed on its own validation or
state (400, 404, 409, 422), which is not a refusal of the caller.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import functools
import inspect
import io
import ipaddress
import os
import socket
import sqlite3
import stat as file_stat
import sys
import sysconfig
import threading
import time
import typing
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

import httpx
import pytest
from fastapi import BackgroundTasks, FastAPI, Request, Response
from fastapi.testclient import TestClient
from pydantic_core import to_jsonable_python

from crewhub_loops.api.main import create_app
from crewhub_loops.api.routers import tickets
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.auth.service import AuthService
from crewhub_loops.domain import restriction
from crewhub_loops.domain.agents import MEMBERS_ADD
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.links.service import get_service as get_links
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

CONFIG = Path(__file__).resolve().parents[3] / "config"
PROJECT = "acme-press"  # its designated lead (press-lead) is no operator
PROJECT_LEAD = "press-lead"
OPERATOR = "triage-lead"  # the operator flag; leads another project
MEMBER_AGENT = "catalog-lead"  # an ordinary agent, made a member of PROJECT
VAULT = "parity-vault"  # a test plugin that declares one secret: no files, no routes
OTHER_AGENT = "news-lead"  # an ordinary agent that is no member of PROJECT


def _agent(name: str, **kw: Any) -> Principal:
    return Principal(id=name, kind="agent", display_name=name, via="key", agent_role="lead", **kw)


# One principal per catalogue caller kind.
WHO: dict[str, Principal] = {
    "member": Principal(id="member-a", kind="user", display_name="A", via="session", role="member"),
    "admin": Principal(id=OWNER_ID, kind="user", display_name="O", via="session", role="admin"),
    "agent": _agent(MEMBER_AGENT),
    "designated_lead": _agent(PROJECT_LEAD),
    "operator": _agent(OPERATOR, operator=True),
    "router": Principal(
        id="postman", kind="agent", display_name="p", via="key", agent_role="router"
    ),
    "builder": Principal(
        id="build-reader",
        kind="agent",
        display_name="b",
        via="key",
        agent_role="probe",
        builder_reader=True,
    ),
    "reader": _agent("reader-x", reader=True),
    "admin_key": Principal(
        id="triage-lead",
        kind="agent",
        display_name="t",
        via="key",
        agent_role="lead",
        key_scope="admin",
    ),
    "service": Principal(
        id="team-probe", kind="agent", display_name="s", via="key", agent_role="probe"
    ),
}
OUTSIDER = _agent(OTHER_AGENT)
# the crewhub lead's own admin-scope key (the agent carries `is_crewhub_lead`, set in `make_client`)
CREWHUB_LEAD = Principal(
    id="tools-lead",
    kind="agent",
    display_name="t",
    via="key",
    agent_role="lead",
    key_scope="admin",
)
# a second human admin who is not the owner (the unfavourable state of every "the owner only" row)
ADMIN2 = Principal(id="admin-b", kind="user", display_name="B", via="session", role="admin")


# Test rule 2 for the world's whole life (the lead's line for CL-850 S0): nothing lands on disk and no
# thread starts, from the world's start through every row to its teardown. `Watch` records each try
# when it happens (also one the app then catches), with the code that made it:
# - on disk: an `open` in a writing mode, an `os.open` with a writing or creating flag (tempfile goes
#   through it), `os.mkdir` (`os.makedirs` and `Path.mkdir` go through it), and a sqlite3 connection to
#   anything but an in-memory database (`:memory:`, or a `file:` URI with `mode=memory` opened with
#   `uri=True`). A read-only open is allowed (the seed config, the plugin manifests).
# - a thread: every `threading.Thread.start`. Allowed, by the exact chain that starts it: ONE, the test
#   client's own portal (`starlette.testclient` through `anyio.from_thread.start_blocking_portal`), and
#   the event loop's worker pool when the FRAMEWORK runs a sync route or dependency in it
#   (`starlette.concurrency.run_in_threadpool` through `anyio.to_thread.run_sync`; a server does the
#   same). A thread the app's own code asks anyio (or anything else) for is recorded.
# Allowed on disk, by the exact function that makes it (`ALLOWED_DISK`), made for a test that asks for it,
# not by the world: pytest's own temporary folder of a test (`make_numbered_dir`, an empty folder) and
# conftest's opt-in private home of a test (`child_env.set_safe_defaults` through `private_home`, CL-836).
# - outgoing network made through Python's `socket` module, recorded AND refused before the real call:
#   - a connection: `socket.socket.connect` and `connect_ex` (an `ssl` socket uses both), and
#     `socket.create_connection` (sync httpx, `http.client` and `urllib` use it);
#   - a datagram with a destination: `socket.socket.sendto`, and `sendmsg` given an address;
#   - a name lookup: `socket.getaddrinfo` (asyncio, so anyio and async httpx, runs it on an executor
#     thread at call time), `gethostbyname`, `gethostbyname_ex` and `gethostbyaddr`.
#   Local (`local_address`) is a unix socket, by its family only; an Internet address only as a loopback
#   IP (127.0.0.0/8, ::1, and an IPv4-mapped loopback `::ffff:127.x.y.z`, which is this machine too); and
#   the name `localhost`, which the world answers itself as numeric loopback (127.0.0.1, ::1 for an IPv6
#   socket): the system resolver is never asked for it. Any other host name is refused at its lookup,
#   before the resolver runs (`socket.gaierror`); an IP literal needs no lookup (the resolver gets it with
#   `AI_NUMERICHOST`, which forbids one) and is judged where it is connected or sent to
#   (`ConnectionRefusedError`). An app that catches the refusal still leaves its record.
# - proxies: every environment key whose name, in any case, ends in `_proxy` (`proxy_keys`: what urllib's
#   `getproxies_environment`, and so httpx, reads, `no_proxy` included) is unset for the world's life, so
#   no HTTP client sends a request to a local proxy that would carry it outside; all are restored after.
# The test client needs no socket: it calls the app in the process.
# Not watched: child processes (conftest guards those per module), an anonymous memory file, and a
# network road that does not go through Python's `socket` module (a C extension's own socket, or an event
# loop that is not the standard library's: the test client's loop is plain asyncio).
ALLOWED_DISK = (
    ("/_pytest/pathlib.py", "make_numbered_dir"),
    ("/tests/child_env.py", "set_safe_defaults"),
)
_STDLIB = sysconfig.get_paths()["stdlib"]
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


@functools.cache
def _stdlib(
    filename: str, root: str = _STDLIB, resolve: Callable[[str], str] = os.path.realpath
) -> bool:
    """A framework symlink can give sysconfig and a frame different names for the same library."""
    if "site-packages" in filename or filename.startswith("<"):
        return False
    actual = resolve(filename)
    return actual.startswith(resolve(root) + os.sep) and "site-packages" not in actual


@dataclass
class Watch:
    found: list[str] = field(default_factory=list)
    wrappers: set[Any] = field(default_factory=set)
    portals: int = 0  # the test client's portal threads started (one is allowed)
    checks: list[tuple[str, Any]] = field(
        default_factory=list
    )  # check passes and their app (CL-876)

    def chain(self) -> list[tuple[str, str, int]]:
        """(file, function, line) of the frames outside the standard library, innermost first."""
        out = []
        frame = sys._getframe(1)
        while frame is not None:
            code = frame.f_code
            if code not in self.wrappers and not _stdlib(code.co_filename):
                out.append((code.co_filename, code.co_name, frame.f_lineno))
            frame = frame.f_back
        return out

    def note(self, what: str, chain: list[tuple[str, str, int]]) -> None:
        where = chain[0] if chain else ("?", "?", 0)
        if not any(where[0].endswith(f) and where[1] == fn for f, fn in ALLOWED_DISK):
            self.found.append(f"{what} (from {where[0].rsplit('/src/', 1)[-1]}:{where[2]})")

    def disk(self, what: str) -> None:
        self.note(what, self.chain())

    def network(self, what: str) -> None:
        """Recorded directly (no disk allowlist), from the app's or the test's own line when there is one."""
        chain = self.chain()
        ours = [f for f in chain if "/crewhub_loops/" in f[0] or "/tests/" in f[0]]
        where = ours[0] if ours else chain[0] if chain else ("?", "?", 0)
        label = (
            where[0]
            .rsplit("/site-packages/", 1)[-1]
            .rsplit("/src/", 1)[-1]
            .rsplit("/services/api/", 1)[-1]
        )
        self.found.append(f"{what}: outgoing network (from {label}:{where[2]})")

    def thread(self, thread: threading.Thread) -> None:
        chain = self.chain()
        portal = (
            len(chain) >= 2
            and chain[0][0].endswith("/anyio/from_thread.py")
            and chain[0][1] == "start_blocking_portal"
            and chain[1][0].endswith("/starlette/testclient.py")
        )
        if portal and self.portals == 0:
            self.portals += 1
            return
        pool = (
            len(chain) >= 3
            and chain[0][0].endswith("/anyio/_backends/_asyncio.py")
            and chain[0][1] == "run_sync_in_worker_thread"
            and chain[1][0].endswith("/anyio/to_thread.py")
            and chain[2][0].endswith("/starlette/concurrency.py")
            and chain[2][1] == "run_in_threadpool"
        )
        if pool:
            return
        where = chain[0] if chain else ("?", "?", 0)
        self.found.append(
            f"thread {thread.name!r} started (from {where[0].rsplit('/site-packages/', 1)[-1].rsplit('/src/', 1)[-1]}:{where[2]})"
        )


def proxy_keys() -> list[str]:
    """The environment's proxy keys, in any case (`Https_Proxy` too), as urllib reads them."""
    return sorted(name for name in os.environ if name.lower().endswith("_proxy"))


def loopback_ip(host: Any) -> bool:
    """127.0.0.0/8, ::1, or an IPv4-mapped loopback (`::ffff:127.0.0.1`: this machine as well)."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback
    return ip.is_loopback


def ip_literal(host: Any) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def local_address(family: int, address: Any) -> bool:
    """A unix socket (by its family), or an Internet address whose host is `localhost` or a loopback IP:
    the only places the world may connect or send to."""
    if family == getattr(socket, "AF_UNIX", None):
        return True
    if not (isinstance(address, tuple) and address and isinstance(address[0], str)):
        return False
    return address[0] == "localhost" or loopback_ip(address[0])


def numeric(family: int, address: Any) -> Any:
    """`localhost` as numeric loopback, so the system resolver is never asked for it."""
    if isinstance(address, tuple) and address and address[0] == "localhost":
        host = "::1" if family == socket.AF_INET6 else "127.0.0.1"
        return (host, *address[1:])
    return address


def in_memory_sqlite(database: Any, uri: bool) -> bool:
    """`:memory:`, or a `file:` URI opened with `uri=True` whose query's `mode` is exactly `memory`."""
    name = str(database)
    if name == ":memory:":
        return True
    parts = urllib.parse.urlsplit(name)
    return (
        uri
        and parts.scheme == "file"
        and urllib.parse.parse_qs(parts.query).get("mode") == ["memory"]
    )


def _watched(watch: Watch, mp: pytest.MonkeyPatch) -> None:
    real_open, real_os_open, real_mkdir = builtins.open, os.open, os.mkdir
    real_connect, real_start = sqlite3.connect, threading.Thread.start
    real_sock_connect, real_sock_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_create_connection = socket.create_connection
    real_sendto, real_sendmsg = socket.socket.sendto, socket.socket.sendmsg
    real_getaddrinfo, real_gethostbyname = socket.getaddrinfo, socket.gethostbyname
    real_gethostbyname_ex = socket.gethostbyname_ex

    def outside(what: str, address: Any, lookup: bool = False) -> NoReturn:
        watch.network(f"{what}({address!r})")
        text = f"the parity world refuses outgoing network: {address!r}"
        if lookup:
            raise socket.gaierror(socket.EAI_NONAME, text)
        raise ConnectionRefusedError(text)

    def w_open(file: Any, mode: str = "r", *a: Any, **k: Any) -> Any:
        if not isinstance(file, int) and any(c in mode for c in "wax+"):
            watch.disk(f"open({file}, {mode!r})")
        return real_open(file, mode, *a, **k)

    def w_os_open(path: Any, flags: int, *a: Any, **k: Any) -> Any:
        if flags & _WRITE_FLAGS:
            watch.disk(f"os.open({path}) for writing")
        return real_os_open(path, flags, *a, **k)

    def w_mkdir(path: Any, *a: Any, **k: Any) -> Any:
        watch.disk(f"mkdir({path})")
        return real_mkdir(path, *a, **k)

    def w_connect(database: Any, *a: Any, **k: Any) -> Any:
        if not in_memory_sqlite(database, bool(k.get("uri", False))):
            watch.disk(f"sqlite3.connect({str(database)!r})")
        return real_connect(database, *a, **k)

    def w_start(thread: threading.Thread) -> None:
        watch.thread(thread)
        real_start(thread)

    def w_sock_connect(sock: socket.socket, address: Any) -> None:
        if not local_address(sock.family, address):
            outside("socket.connect", address)
        real_sock_connect(sock, numeric(sock.family, address))

    def w_sock_connect_ex(sock: socket.socket, address: Any) -> int:
        if not local_address(sock.family, address):
            outside("socket.connect_ex", address)
        return real_sock_connect_ex(sock, numeric(sock.family, address))

    def w_create_connection(address: Any, *a: Any, **k: Any) -> socket.socket:
        if not local_address(socket.AF_INET, address):
            outside("socket.create_connection", address)
        return real_create_connection(numeric(socket.AF_INET, address), *a, **k)

    def w_sendto(sock: socket.socket, data: Any, *a: Any) -> int:
        address = a[-1] if a else None  # sendto(data, address) or sendto(data, flags, address)
        if not local_address(sock.family, address):
            outside("socket.sendto", address)
        return real_sendto(sock, data, *a[:-1], numeric(sock.family, address))

    def w_sendmsg(sock: socket.socket, buffers: Any, *a: Any) -> int:
        if len(a) < 3 or a[2] is None:  # no destination: a connected socket, judged at its connect
            return real_sendmsg(sock, buffers, *a)
        if not local_address(sock.family, a[2]):
            outside("socket.sendmsg", a[2])
        return real_sendmsg(sock, buffers, a[0], a[1], numeric(sock.family, a[2]), *a[3:])

    def lookup_host(what: str, host: Any, family: int = 0) -> Any:
        """The host the real resolver may be given: `None`, numeric loopback for `localhost`, or an IP
        literal (no lookup for one); any other name is recorded and refused before the resolver runs."""
        name = host.decode() if isinstance(host, bytes) else host
        if name is None or ip_literal(name):
            return name
        if name == "localhost":
            return "::1" if family == socket.AF_INET6 else "127.0.0.1"
        outside(what, name, lookup=True)

    def w_getaddrinfo(
        host: Any, port: Any, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0
    ) -> Any:
        name = lookup_host("socket.getaddrinfo", host, family)
        return real_getaddrinfo(name, port, family, type, proto, flags | socket.AI_NUMERICHOST)

    def w_gethostbyname(host: Any) -> str:
        name = lookup_host("socket.gethostbyname", host, socket.AF_INET)
        return real_gethostbyname(name)

    def w_gethostbyname_ex(host: Any) -> Any:
        name = lookup_host("socket.gethostbyname_ex", host, socket.AF_INET)
        return real_gethostbyname_ex(name)

    def w_gethostbyaddr(host: Any) -> Any:
        if not loopback_ip(host):  # a reverse lookup of any other address goes to the network
            outside("socket.gethostbyaddr", host, lookup=True)
        return (host, [], [host])  # answered here: the system resolver is not asked

    watch.wrappers.update(
        f.__code__
        for f in (
            w_open,
            w_os_open,
            w_mkdir,
            w_connect,
            w_start,
            w_sock_connect,
            w_sock_connect_ex,
            w_create_connection,
            w_sendto,
            w_sendmsg,
            w_getaddrinfo,
            w_gethostbyname,
            w_gethostbyname_ex,
            w_gethostbyaddr,
            lookup_host,
            outside,
        )
        + (Watch.chain, Watch.note, Watch.disk, Watch.network, Watch.thread)
    )
    mp.setattr(builtins, "open", w_open)
    mp.setattr(io, "open", w_open)
    mp.setattr(os, "open", w_os_open)
    mp.setattr(os, "mkdir", w_mkdir)
    mp.setattr(sqlite3, "connect", w_connect)
    mp.setattr(threading.Thread, "start", w_start)
    mp.setattr(socket.socket, "connect", w_sock_connect)
    mp.setattr(socket.socket, "connect_ex", w_sock_connect_ex)
    mp.setattr(socket, "create_connection", w_create_connection)
    mp.setattr(socket.socket, "sendto", w_sendto)
    mp.setattr(socket.socket, "sendmsg", w_sendmsg)
    mp.setattr(socket, "getaddrinfo", w_getaddrinfo)
    mp.setattr(socket, "gethostbyname", w_gethostbyname)
    mp.setattr(socket, "gethostbyname_ex", w_gethostbyname_ex)
    mp.setattr(socket, "gethostbyaddr", w_gethostbyaddr)
    for name in proxy_keys():
        mp.delenv(name, raising=False)


def app_tasks(client: TestClient) -> list[str]:
    """The tasks of the app's own code still scheduled on the client's event loop: a plugin timer is a
    task that sleeps and then runs its callback on an executor thread, so it is caught before it runs."""

    async def scheduled() -> list[str]:
        names = []
        for task in asyncio.all_tasks():
            code = getattr(task.get_coro(), "cr_code", None)
            if code is not None and "/crewhub_loops/" in code.co_filename:
                names.append(code.co_qualname)
        return sorted(names)

    return list(client.portal.call(scheduled))  # type: ignore[union-attr]


class _ExportStream(io.BytesIO):
    """Without memfd, keep the ZIP available after the writer closes its handle."""

    def __init__(self) -> None:
        super().__init__()
        self.created = time.time()

    def info(self) -> os.stat_result:
        return os.stat_result(
            (file_stat.S_IFREG | 0o600, 0, 0, 1, 0, 0, len(self.getvalue()), 0, self.created, 0)
        )


class _ExportOS:
    """Adapt only the export writer's fdopen. Attachment descriptors still go through os."""

    def __getattr__(self, attr: str) -> Any:
        return getattr(os, attr)

    def fdopen(self, fd: int | _ExportStream, mode: str, **kw: Any) -> Any:
        if isinstance(fd, _ExportStream):
            assert mode == "w+b" and not kw
            return contextlib.nullcontext(fd)
        return os.fdopen(fd, mode, **kw)


class MemoryExports:
    """The reports export's folder in memory: each zip is a memfd or a seekable memory stream, the
    response is made from its bytes and its removal closes it. Only the file, its response and its
    clean-up are replaced: the route's membership check and the second one in `build_to_file` run."""

    def __init__(self, root: Path) -> None:
        self.path = root / ".tmp" / "exports"  # a name only: nothing is made there
        self.fd: int | None = None
        self.files: dict[str, int | _ExportStream] = {}

    def names(self) -> list[str]:
        return list(self.files)

    def lstat(self, name: str) -> os.stat_result:
        fd = self.files[name]
        return fd.info() if isinstance(fd, _ExportStream) else os.fstat(fd)

    def unlink(self, name: str) -> None:
        fd = self.files.pop(name)
        if isinstance(fd, _ExportStream):
            fd.close()
        else:
            os.close(fd)

    def create(self, name: str) -> int | _ExportStream:
        if not hasattr(os, "memfd_create"):
            stream = _ExportStream()
            self.files[name] = stream
            return stream
        fd = os.memfd_create(name)
        self.files[name] = fd
        return os.dup(fd)  # the builder closes its copy; the file stays until removed

    def close(self) -> None:
        return None

    def discard(self, path: Path) -> None:
        if path.name in self.files:
            self.unlink(path.name)

    def response(self, path: Path, **kw: Any) -> Response:
        fd = self.files[path.name]
        if isinstance(fd, _ExportStream):
            return Response(fd.getvalue(), **kw)
        os.lseek(fd, 0, os.SEEK_SET)
        chunks = []
        while chunk := os.read(fd, 1 << 16):
            chunks.append(chunk)
        return Response(b"".join(chunks), **kw)


# The app's own workers, timers and files (test rule 2), each replaced for the world's life:
# - not started: the permission observer (its database and thread; it also takes no events), the
#   write-boundary record's thread, the uploads janitor's thread, the pane sweeper, and every plugin
#   timer (registered, never scheduled: conftest's `_register_plugin_timers_only`, as the door world);
# - in memory: the device-cookie key and the plugin-secrets key (generated here once per world, never
#   a real key), the reports export (`MemoryExports`);
# - not made: the upload store's folders, and a stored file's removal (a probe seeds its attachment row).
@contextlib.contextmanager
def in_memory(watch: Watch) -> Iterator[None]:
    from conftest import _register_plugin_timers_only
    from crewhub_loops.api import main
    from crewhub_loops.api.routers import events, reports
    from crewhub_loops.auth import setup as auth_setup
    from crewhub_loops.auth.permission_observer import Observer
    from crewhub_loops.auth.role_counts import RoleCounts
    from crewhub_loops.auth.write_boundary_record import Recorder
    from crewhub_loops.domain import report_export
    from crewhub_loops.plugins import secrets as plugin_secrets
    from crewhub_loops.uploads import store
    from crewhub_loops.uploads.janitor import Janitor

    async def no_sweep(state: Any) -> None:
        return None

    device_key = os.urandom(32)
    secrets_key = plugin_secrets.Key(os.urandom(32))
    exports: dict[str, MemoryExports] = {}

    def exports_dir(root: Path, *, create: bool) -> MemoryExports:
        return exports.setdefault(str(root), MemoryExports(root))

    def discard(path: Path) -> None:
        for folder in exports.values():
            folder.discard(path)

    real_stat = os.stat

    def stat(path: Any, *a: Any, **k: Any) -> os.stat_result:
        """`build_to_file` reads the size of its export by its path: an in-memory one answers."""
        for folder in exports.values():
            if folder.files and str(path).startswith(str(folder.path)):
                name = os.path.basename(str(path))
                if name in folder.files:
                    return folder.lstat(name)
        return real_stat(path, *a, **k)

    def file_response(path: Path, **kw: Any) -> Response:
        background = kw.pop("background", None)
        for folder in exports.values():
            if path.name in folder.files:
                return folder.response(path, background=background, **kw)
        raise AssertionError(f"no export {path.name} in memory")

    with pytest.MonkeyPatch.context() as mp:
        _watched(watch, mp)
        for worker in (Observer, Recorder, RoleCounts, Janitor):
            mp.setattr(worker, "start", lambda self: None)
        mp.setattr(Observer, "submit", lambda self, event: None)
        mp.setattr(main, "start_plugin_timers", _register_plugin_timers_only)
        mp.setattr(main, "_pane_sweeper", no_sweep)
        mp.setattr(main, "_database_file_timer", no_sweep)
        for module in (auth_setup, events):
            mp.setattr(module, "load_or_create_key", lambda state_dir: device_key)
        mp.setattr(plugin_secrets, "read_key_file", lambda path: ("ready", secrets_key))
        mp.setattr(store, "ensure_root", lambda root: None)
        mp.setattr(store, "remove", lambda root, key: None)
        mp.setattr(report_export, "_open_exports_dir", exports_dir)
        if not hasattr(os, "memfd_create"):
            mp.setattr(report_export, "os", _ExportOS())
        mp.setattr(report_export, "discard", discard)
        mp.setattr(reports, "FileResponse", file_response)
        mp.setattr(os, "stat", stat)
        yield


# CL-876, the start's route checks run once instead of twice: `create_app` runs their whole sequence
# (`main.assert_route_checks`), and the lifespan runs it again on the final route lists, with the
# plugins' routes in, right before they are frozen (`freeze_routes`). For the world's own app the
# `create_app` pass is skipped and the freeze pass runs, so every check still runs once on the app the
# rows use. Only around the world's start (`make_client`), undone before the client is yielded, and
# one-shot: a second `create_app` in that window runs its pass. `watch.checks` records each pass with
# its app, and `make_client` asserts the skip and the freeze pass on the world's app. The app is
# unchanged; every other test that builds one runs both passes, among them
# `test_route_kinds.py::test_todays_app_starts_and_freezes_every_routing_collection` (both passes on
# today's app with its plugins) and `test_route_pattern_overlap.py`, which proves the `create_app` pass
# refuses.
FREEZE_ONLY = [("create_app: skipped", True), ("freeze_routes: ran", True)]


def one_check_pass(watch: Watch, mp: pytest.MonkeyPatch) -> None:
    from crewhub_loops.api import main

    real_checks = main.assert_route_checks

    def checks(app: FastAPI) -> None:
        caller = sys._getframe(1).f_code.co_name
        if caller == "create_app" and not watch.checks:
            watch.checks.append(("create_app: skipped", app))
            return
        real_checks(app)
        watch.checks.append((f"{caller}: ran", app))

    mp.setattr(main, "assert_route_checks", checks)


def make_client(tmp: Path, watch: Watch | None = None) -> Iterator[TestClient]:
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "uploads",
        config_dir=CONFIG,
        plugin_secrets_key_file=tmp / "plugin-secrets.key",  # never made: `in_memory` gives the key
        watchdog_mode="off",
    )
    with contextlib.ExitStack() as running:
        # the start only: undone before the client is yielded
        with pytest.MonkeyPatch.context() as mp:
            if watch is not None:
                one_check_pass(watch, mp)
            app = create_app(settings)
            c = running.enter_context(
                TestClient(
                    app, base_url="http://localhost", headers={"origin": settings.public_url}
                )
            )
        if watch is not None:
            assert [(what, got is app) for what, got in watch.checks] == FREEZE_ONLY, watch.checks
        with app.state.chl.db.write() as conn:  # an ordinary member agent of PROJECT
            conn.execute(
                "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at)"
                f" SELECT '{MEMBER_AGENT}', id, '{OWNER_ID}', '2026-10-10T00:00:00Z'"
                f" FROM projects WHERE slug = '{PROJECT}'"
            )
        with write_tx(
            app.state.chl.db
        ) as tx:  # and what the roles give a new member, when they are there
            press = tx.query_one("SELECT id FROM projects WHERE slug = ?", (PROJECT,))
            assert press is not None
            restriction.roles_given(
                tx, MEMBER_AGENT, str(press["id"]), actor_id=OWNER_ID, action=MEMBERS_ADD
            )
        from crewhub_loops.domain import features

        state = app.state.chl

        # Ticket links resolve through the local database. Keep that real lookup and avoid
        # building a network connection pool and loading trust roots for each local link.
        def refuse_link_request(request: httpx.Request) -> NoReturn:
            if watch is not None:
                watch.network("link fetch")
            raise AssertionError("A local ticket link tried to use HTTP")

        get_links(state).fetcher.transport = httpx.MockTransport(refuse_link_request)
        # The deploy feature is on because ready-for-deploy checks it before the caller.
        features.set_feature(
            state.db, state.bus, PROJECT, "deploy", True, revision=0, actor_id=OWNER_ID
        )
        with app.state.chl.db.write() as conn:
            conn.execute("UPDATE agents SET is_crewhub_lead = 1 WHERE principal_id = 'tools-lead'")
        from crewhub_loops.plugins.loader import Installed, PluginManifest

        manifest = PluginManifest(
            id=VAULT, version="0.1.0", title="Vault", sdk=2, secrets=["token"]
        )
        state.services["plugins"].installed[VAULT] = Installed(manifest, Path("."))  # type: ignore[attr-defined]
        yield c  # the second admin and the rule's label are made by the first request that needs them
        if watch is not None:  # the module's end, before the app shuts down
            watch.found.extend(f"task {name} still scheduled" for name in app_tasks(c))


def as_(client: TestClient, who: Principal) -> None:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who


def refused(response: Any) -> bool:
    """The real guard refused the CALLER: 401 or 403."""
    return bool(response.status_code in (401, 403))


GIVEN: dict[type, str] = {
    Principal: "principal",
    AppState: "state",
    AuthService: "service",
    BackgroundTasks: "background",
    Request: "request",
}


@functools.cache
def _parameters(route: Callable[..., Any]) -> dict[str, Any]:
    """What a route's own function asks for, by name: a word of `GIVEN`, the type of its body, or
    None for a piece of its path. What has a default keeps it."""
    assert not inspect.iscoroutinefunction(route), route
    out: dict[str, Any] = {}
    for name, given in inspect.signature(route, eval_str=True).parameters.items():
        kind = typing.get_args(given.annotation)[0:1] or (given.annotation,)
        if kind[0] in GIVEN:
            out[name] = GIVEN[kind[0]]
        elif name == "body":
            out[name] = given.annotation
        elif given.default is inspect.Parameter.empty:
            out[name] = None
    return out


@dataclass
class World:
    client: TestClient
    mode: str = "log"  # the agent write boundary mode now set in the app
    versions: dict[str, int] = field(
        default_factory=dict
    )  # the version each ticket has (speeds the setup)
    features_on: set[tuple[str, str]] = field(
        default_factory=set
    )  # (project, feature) switched on by a probe's setup, so it is switched once
    report_projects: dict[tuple[str, str], str] = field(default_factory=dict)
    watch: Watch = field(default_factory=Watch)  # what the world tried on disk or as a thread
    seeded: set[str] = field(
        default_factory=set
    )  # the world's seeds made so far, each by the first request that needs it (not at the start)

    def send(self, who: Principal, method: str, url: str, **kw: Any) -> Any:
        if who.id == ADMIN2.id and "admin2" not in self.seeded:
            made = self.admin(
                "POST", "/api/users", json={"id": ADMIN2.id, "displayName": "B", "role": "admin"}
            )
            assert made.status_code == 201, made.text
            self.seeded.add("admin2")
        as_(self.client, who)
        return self.client.request(method, url, **kw)

    def admin(self, method: str, url: str, **kw: Any) -> Any:
        return self.send(WHO["admin"], method, url, **kw)

    def label(self, name: str) -> None:
        """A global label, made once."""
        if f"label:{name}" not in self.seeded:
            made = self.admin("POST", "/api/labels", json={"name": name, "color": "coral"})
            assert made.status_code == 201, made.text
            self.seeded.add(f"label:{name}")

    def made(
        self, route: Callable[..., Any], *path: str, json: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Something a question needs first, made by the admin: the route's own function with its own
        body, without the web layer around it; a refusal of it raises. Only for what is no question
        itself: a question is always a request (`send`)."""
        assert isinstance(self.client.app, FastAPI)
        state = self.client.app.state.chl
        # the request: a route judges an agent by it, and this is the admin
        bare = {"type": "http", "method": "POST", "path": "/", "headers": []}
        ready = {
            "principal": lambda: WHO["admin"],
            "state": lambda: state,
            "service": lambda: state.services["auth"],
            "background": BackgroundTasks,
            "request": lambda: Request(bare),
        }
        pieces, kw = iter(path), {}
        for name, kind in _parameters(route).items():
            if kind is None:
                kw[name] = next(pieces)
            else:
                kw[name] = ready[kind]() if isinstance(kind, str) else kind.model_validate(json)
        assert next(pieces, None) is None and (json is None or "body" in kw), route
        answer = route(**kw)
        assert all(not k.tasks for k in kw.values() if isinstance(k, BackgroundTasks))
        return dict(to_jsonable_python(answer, by_alias=True))

    def ticket(self, **extra: Any) -> str:
        made = self.made(tickets.create_ticket, json={"project": PROJECT, "title": "P", **extra})
        key = str(made["ticket"]["key"])
        self.versions[key] = int(made["ticket"]["version"])
        return key

    def version(self, key: str) -> int:
        if key not in self.versions:
            db = self.client.app.state.chl.db  # type: ignore[attr-defined]
            row = db.query_one("SELECT version FROM tickets WHERE key = ?", (key,))
            self.versions[key] = int(row["version"])
        return self.versions[key]

    def changed(self, key: str) -> None:
        """A request outside this class changed the ticket: its version is read again."""
        self.versions.pop(key, None)

    def move(self, key: str, status: str, who: Principal | None = None, **extra: Any) -> Any:
        got = self.send(
            who or WHO["admin"],
            "POST",
            f"/api/tickets/{key}/move",
            json={"status": status, "afterId": None, "version": self.version(key), **extra},
        )
        if got.status_code == 200:
            self.versions[key] = int(got.json()["ticket"]["version"])
        return got

    def moved(self, key: str, status: str) -> str:
        """The admin's move before the question."""
        given = {"status": status, "afterId": None, "version": self.version(key)}
        made = self.made(tickets.move_ticket, key, json=given)
        self.versions[key] = int(made["ticket"]["version"])
        return key

    def patched(self, key: str, **fields: Any) -> dict[str, Any]:
        """The admin's change before the question; the ticket as it is after it."""
        given = {"version": self.version(key), **fields}
        ticket = self.made(tickets.patch_ticket, key, json=given)["ticket"]
        self.versions[key] = int(ticket["version"])
        return dict(ticket)

    def planned(self) -> str:
        return self.moved(self.ticket(), "planned")

    def in_progress(self) -> str:
        return self.moved(self.planned(), "in_progress")

    def done(self) -> str:
        return self.moved(self.in_progress(), "done")

    def patch(self, key: str, who: Principal, **fields: Any) -> Any:
        got = self.send(
            who,
            "PATCH",
            f"/api/tickets/{key}",
            json={"version": self.version(key), **fields},
        )
        if got.status_code == 200:
            self.versions[key] = int(got.json()["ticket"]["version"])
        return got


Probe = Callable[[World, Principal, str | None], Any]  # the state: a favourable name, or None
