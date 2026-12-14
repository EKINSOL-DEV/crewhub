"""CL-536 slice 1: the DB-owner lock. One process owns the database of a state folder at a time,
whatever road started it.

Today's lock in `serve.py` is on the SOCKET path, so two servers with different socket paths (a
container and a service) could open the same SQLite file at once. This is a kernel lock on the
STATE folder:

- the file is `<state>/.owner.lock`, taken with `flock(LOCK_EX | LOCK_NB)`. It is a KERNEL lock:
  when the owner dies, by a crash or a kill, the kernel drops it, so nothing stale is left that
  could stop the next start. The file is never removed and no pid or marker file is ever believed
  on its own: the lock is the only truth. The record inside is only the sentence a refused second
  owner prints (written after the lock is held, read only while somebody else holds it);
- the folder is opened by descriptor without following a link and must be ours and NOT group- or
  world-writable (or sticky): otherwise another user could unlink the lock file under its holder
  and a second server would lock a new inode. The file is born 0600, regular, ours, one link;
- the marker `<state>/.owner-lock-v1` is written once, after the lock is held. It says a
  lock-taking server has used this folder, which lets a later service adopt it (an older image
  never writes it);
- the SERVICE road (`CHL_SERVICE_PROFILE=1`) never takes the lock by name: its launcher takes it
  (`launcher_take`) and the server inherits the open descriptor (`CHL_OWNER_LOCK_FD`), so one
  process holds one open file description. The server accepts the descriptor only if it ALREADY
  holds the lock (a second open of the file cannot lock it) and the owner record names this very
  process and install. The container road takes the lock itself;
- a command-line tool that writes the database in the service profile (`hold_for_tool`) takes the
  lock too, for its whole run, so it cannot run beside the API.

An old image knows nothing of these two files and ignores them (it only reads `crewhub.db*`).
"""

import json
import os
import socket
import stat
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from crewhub_loops import __version__
from crewhub_loops.settings import Settings

if sys.platform != "win32":
    import fcntl

LOCK_NAME = ".owner.lock"
MARKER_NAME = ".owner-lock-v1"
RECORD_MAX = 4096
ROAD_SERVICE = "service"
ROAD_CONTAINER = "container"  # every server that is not the service profile (the compose stack)
ROAD_TOOL = "tool"  # a command-line tool that writes the database (service profile only)


class OwnerLockError(RuntimeError):
    """The database cannot be owned by this process; the message is the one sentence to print."""


@dataclass
class OwnerLock:
    fd: int
    path: Path

    def release(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)  # closing the last descriptor of the open file drops the flock
            self.fd = -1


def _describe(raw: bytes) -> str:
    """Who the lock file says holds it: used only while somebody else holds the lock."""
    try:
        rec = json.loads(raw.decode("utf-8"))
        road = (
            rec["road"] if rec["road"] in (ROAD_SERVICE, ROAD_CONTAINER, ROAD_TOOL) else "unknown"
        )
        pid, host, since = int(rec["pid"]), str(rec["host"])[:64], str(rec["since"])[:32]
        release = str(rec.get("release", ""))[:40] or "unknown release"
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        return "another process (it did not say who it is)"
    return (
        f"the {road} server, release {release}, pid {pid} on host {host}"
        f" (a pid inside its container, if it is one), since {since}"
    )


def _open_folder(state_dir: Path) -> int:
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        dfd = os.open(state_dir, flags)
    except OSError as exc:
        raise OwnerLockError(
            f"{state_dir} is not a real folder ({type(exc).__name__}): refusing to start"
        ) from None
    st = os.fstat(dfd)
    if st.st_uid != os.getuid():
        os.close(dfd)
        raise OwnerLockError(f"{state_dir} is not owned by this user: refusing to start")
    if st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX:
        os.close(dfd)
        raise OwnerLockError(
            f"{state_dir} is writable by group or others (and not sticky): another user could"
            " remove the lock file. Run chmod go-w on it: refusing to start"
        )
    return dfd


def _write_record(fd: int, road: str, release_id: str, install_id: str) -> None:
    rec = {
        "v": 1,
        "road": road,
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "release": release_id or __version__,
        "install": install_id,
        "since": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    os.ftruncate(fd, 0)
    os.pwrite(fd, json.dumps(rec).encode(), 0)
    os.fsync(fd)


def _write_marker(dfd: int, state_dir: Path) -> None:
    try:
        mflags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        mfd = os.open(MARKER_NAME, mflags, 0o600, dir_fd=dfd)
    except FileExistsError:
        return
    except OSError as exc:
        raise OwnerLockError(
            f"{state_dir / MARKER_NAME} cannot be written ({type(exc).__name__}): refusing to start"
        ) from None
    try:
        os.write(mfd, b"1\n")
    finally:
        os.close(mfd)


def _accept_inherited(
    fd: int, st: os.stat_result, inherited_fd: int, release_id: str, install_id: str
) -> None:
    """The launcher's descriptor is accepted only if it IS this folder's lock file, it ALREADY
    holds the lock, and the owner record it wrote names this process, or its direct parent (the
    updater that holds the lock and started `serve --migrate-only` as its child), and this
    install."""
    try:
        same = os.fstat(inherited_fd)
    except OSError:
        raise OwnerLockError(
            "the inherited owner lock is not an open descriptor: refusing to start"
        ) from None
    if (same.st_dev, same.st_ino) != (st.st_dev, st.st_ino):
        raise OwnerLockError(
            "the inherited owner lock is not this state folder's lock file: refusing to start"
        )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a second open: this must FAIL
    except OSError:
        pass
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        raise OwnerLockError(
            "the inherited owner lock is not held by anybody (a forged descriptor):"
            " refusing to start"
        )
    try:
        fcntl.flock(inherited_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the same description: fine
        rec = json.loads(os.pread(inherited_fd, RECORD_MAX, 0).decode("utf-8"))
        ok = (
            rec["road"] == ROAD_SERVICE
            and rec["pid"] in (os.getpid(), os.getppid())
            and bool(install_id)
            and rec["install"] == install_id
        )
    except (OSError, ValueError, KeyError, TypeError, UnicodeDecodeError):
        ok = False
    if not ok:
        raise OwnerLockError(
            "the inherited owner lock does not belong to this process and install:"
            " refusing to start"
        )


def launcher_take(state_dir: Path, *, release_id: str, install_id: str) -> OwnerLock | None:
    """The service launcher's side: take the lock by name and write the record for the process it
    is about to `exec` (same pid). The server then accepts the inherited descriptor."""
    lock = take(state_dir, road=ROAD_SERVICE, release_id=release_id, install_id=install_id)
    if lock is not None:
        os.set_inheritable(lock.fd, True)
    return lock


def take(
    state_dir: Path,
    *,
    road: str,
    release_id: str = "",
    install_id: str = "",
    inherited_fd: int = -1,
) -> OwnerLock | None:
    """Own the database of `state_dir`, or raise `OwnerLockError` naming the other owner.
    Returns None where there is no flock (Windows)."""
    if sys.platform == "win32":
        return None
    dfd = _open_folder(state_dir)
    try:
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            fd = os.open(LOCK_NAME, flags, 0o600, dir_fd=dfd)
        except OSError as exc:
            raise OwnerLockError(
                f"{state_dir / LOCK_NAME} cannot be opened ({type(exc).__name__}):"
                " refusing to start"
            ) from None
        try:
            st = os.fstat(fd)
            private = stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
            if not private or st.st_mode & 0o077:
                raise OwnerLockError(
                    f"{state_dir / LOCK_NAME} is not a private file of this user: refusing to start"
                )
            if inherited_fd >= 0:  # the service road: the launcher already holds the lock
                _accept_inherited(fd, st, inherited_fd, release_id, install_id)
                os.close(fd)
                fd = inherited_fd
            else:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    holder = _describe(os.pread(fd, RECORD_MAX, 0))
                    raise OwnerLockError(
                        f"another owner holds the database in {state_dir}: {holder}."
                        " Stop it first; two servers must never open one database."
                    ) from None
                _write_record(fd, road, release_id, install_id)
            os.set_inheritable(fd, False)
            _write_marker(dfd, state_dir)
        except BaseException:
            if fd != inherited_fd:
                os.close(fd)
            raise
        return OwnerLock(fd, state_dir / LOCK_NAME)
    finally:
        os.close(dfd)


_tool_lock: OwnerLock | None = None


def hold_for_tool(settings: Settings) -> None:
    """Service profile only: a command-line tool that writes the database takes the lock for its
    whole run (released when the process ends), so it never runs beside the API. Elsewhere it
    does nothing."""
    global _tool_lock
    if settings.service_profile and _tool_lock is None:
        _tool_lock = take(settings.state_dir, road=ROAD_TOOL, release_id=settings.release_id)


def take_for(settings: Settings) -> OwnerLock | None:
    """The lock for this process's profile. The service profile must be handed the lock by its
    launcher; the container road takes it itself."""
    if settings.service_profile:
        if settings.owner_lock_fd < 0:
            raise OwnerLockError(
                "the service profile starts only from its launcher, which hands over the owner"
                " lock (crewhub service start): refusing to start"
            )
        return take(
            settings.state_dir,
            road=ROAD_SERVICE,
            release_id=settings.release_id,
            install_id=settings.install_id,
            inherited_fd=settings.owner_lock_fd,
        )
    return take(
        settings.state_dir,
        road=ROAD_CONTAINER,
        release_id=settings.release_id,
        install_id=settings.install_id,
    )
