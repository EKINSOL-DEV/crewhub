#!/usr/bin/env python3
"""The launcher of the crewhub SERVICE (CL-536 slice 3). Installed as `XD/bin/crewhub-launch`, OUTSIDE every release, with its
siblings `service_backup.py`, `service_jobs.py`, `service_ports.py` and `service_release.py` beside it. Every unit's ExecStart is this program.

THREAT MODEL. A process of the same user that can write under `XD` is OUTSIDE the boundary: it can replace `crewhub-launch` itself.
The checks below (read-only release folders under a 0700 `XD/releases`, the release proven twice, the interpreter started from the
proven folder) are best-effort hygiene against a crash or a half-staged or swapped folder (an updater that died in the middle, a folder
restored from another release). They are not a security claim, and the outside review is not asked to treat them as one.

ORDINARY mode (no argument at all; `--candidate` or anything else is a usage error, exit 2) runs these steps in order and stops,
exit 6 and one sentence, at the first that fails:

  1. refuse while an update is in progress (`XS/update/IN-PROGRESS`);
  2. read the manifest `XC/service.json` (install id, port, the release the pointer should name `release`, and `next` while an update
     is being committed) and run the FULL port guard (`service_ports.ports_ok`: policy for main and sharing, the Tailscale Serve
     mapping fail-closed, nobody listening; a mapping to the sharing port is the owner's own);
  3. read the pointer `XD/current` ONCE, resolve it to a folder directly under `XD/releases/`, and prove the release: the folder is
     read-only and ours, RELEASE names this version and commit (the folder name is the version) and that is the manifest's `release` or
     `next`, `WEB-BUILT` is there, its venv was made for this very release (lock, id, tree hash) and its installed program is file for
     file the release's source (`service_release.venv_ok`). The folder is opened and kept open from here;
     Then, when there is no database: ask the release whether crewhub ran here before (CL-962). If so nothing is made: exit 7, and the service tries again;
  4. take the DB-owner lock of the state folder (exclusive flock on `XS/state/.owner.lock`, the record naming this install and this
     pid). An existing database without the marker `.owner-lock-v1` is REFUSED ("run crewhub migrate --adopt once as the owner"): this
     program never adopts a database and never writes the marker (the installer or that command does);
  5. the backup gate: when a migration is pending (the database's schema < the release's newest migration), make and VERIFY the
     archive and a one-run proof (`service_backup`); no verified backup, no start. The release's own python does this, as a child: this
     program opens no database, because the SQLite of its own python can refuse one that is closed (a Mac).
     When its look at the database does not start, is killed or does not answer in time: exit 7 here too, because that can pass by itself.
     When the backup fails it is always 6: each try can leave half a copy behind, and a full disk is worse than one start by hand;
  6. prove the release AGAIN and check the folder at the pointer's path is still the one that was opened, then start the release's own
     python (`-I -m crewhub_loops.serve`) as a child with a clean environment and the lock descriptor inherited (the server accepts it
     because the record names its parent: this launcher), its stdout and stderr read as bytes through the release's own log scrubber
     (imported through the open folder on Linux) before they reach ours.

CANDIDATE mode (`--candidate <tag>+<commit> --migrate-only`, started ONLY by the updater, slice 5) migrates the new release before the
pointer moves, and never listens. It runs only if ALL hold: `XS/update/IN-PROGRESS` exists and holds a journal id; the one-shot token
`XS/update/candidate-token` (0600, ours, CLAIMED by an atomic rename and deleted: a second candidate with it is refused) carries that
id, the updater's pid (which must be this process's parent and alive), this release id, the release's tree hash and the proof file; the
journal's last line for that id says phase `migrating`; the manifest's `next` is this release id; the release folder's RELEASE names
exactly this id, its recomputed tree hash equals both the token's and the one recorded at staging, and its venv (re-hashed in full) is
the one made for it; and the owner lock arrives as an inherited descriptor (`CHL_OWNER_LOCK_FD`) that ALREADY holds the lock and whose
record names the updater. It then runs the server with `--migrate-only` as a child behind the same scrubber (the record's pid is
changed to this launcher's, the server's parent), waits, and exits with its code.

Any other failure of this program (an OS error, anything unexpected) is ONE sentence without a path, exit 6.
The process environment of the server is built here from scratch; nothing the caller exported reaches it. Standard library only.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True  # CL-491: the siblings below are imported from XD/bin; no __pycache__ there, which the uninstall does not know (it would keep XD)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import service_backup  # noqa: E402
import service_jobs  # noqa: E402
import service_ports  # noqa: E402
import service_release  # noqa: E402

EXIT_USAGE, EXIT_REFUSED = 2, 6
LOCK_NAME, MARKER_NAME = ".owner.lock", ".owner-lock-v1"
INSTALL_RE = re.compile(r"[0-9a-f]{16,64}")
MIGRATION_RE = re.compile(r"\d{3}_.+\.sql")
RELEASE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\+[0-9a-f]{40}")
MIGRATIONS = ("services", "api", "src", "crewhub_loops", "db", "migrations")
SOCKET_PATH_LIMIT = 100  # AF_UNIX paths are short (104 on macOS)


class Refused(RuntimeError):
    """A step failed; the message is the one sentence printed."""

    code = EXIT_REFUSED


def say(message: str) -> None:
    try:
        print(f"crewhub-launch: {message}", file=sys.stderr, flush=True)
    except OSError:
        pass  # nowhere to say it: the exit code still tells


# ---------------------------------------------------------------------------------------------------- layout and manifest
def layout() -> tuple[Path, Path, Path]:
    home = os.environ.get("HOME", "")
    if not home.startswith("/"):
        raise Refused("HOME is not an absolute folder")
    xd = Path(__file__).resolve().parent.parent
    return xd, Path(home) / ".config" / "crewhub-loops", Path(home) / ".local" / "state" / "crewhub-loops"


def read_private_json(path: Path, what: str) -> dict:
    """A small JSON file that is ours and 0600 or tighter (any group or other bit refuses)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise Refused(f"{what} cannot be opened") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 65536:
            raise Refused(f"{what} is not a private plain file of this user")
        data = json.loads(os.read(fd, 65537))
    except (ValueError, OSError):
        raise Refused(f"{what} is not valid") from None
    finally:
        os.close(fd)
    if not isinstance(data, dict):
        raise Refused(f"{what} is not valid")
    return data


def load_manifest(xc: Path) -> dict:
    data = read_private_json(xc / "service.json", "the service manifest")
    install, port, expected = data.get("install_id"), data.get("port"), data.get("release")
    if data.get("v") != 1 or not isinstance(install, str) or not INSTALL_RE.fullmatch(install) or not isinstance(port, int):
        raise Refused("the service manifest is not valid")
    for key in ("release", "next"):
        value = data.get(key)
        if value is not None and not (isinstance(value, str) and RELEASE_ID_RE.fullmatch(value)):
            raise Refused(f"the service manifest's {key} is not a release id")
    if not isinstance(expected, str):
        raise Refused("the service manifest names no release")
    return data


def resolve_pointer(xd: Path) -> Path:
    """`XD/current` read ONCE: the folder it names must be directly under `XD/releases/`."""
    try:
        target = os.readlink(xd / "current")
    except OSError:
        raise Refused("there is no release pointer (XD/current)") from None
    release = Path(os.path.normpath(os.path.join(xd, target)))
    if release.parent != Path(os.path.normpath(xd / "releases")) or not service_release.VERSION_RE.fullmatch(release.name):
        raise Refused("the release pointer does not name a folder directly under releases/")
    return release


def prove_release(xd: Path, release: Path, *, deep: bool = False) -> int:
    """The release is what its environment was made for, read-only, and under a private `releases/` folder. Returns an open
    descriptor of the release folder (the caller closes it)."""
    try:
        parent = os.lstat(xd / "releases")
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o077:
            raise Refused("the releases folder is not a private folder of this user")
        rfd = os.open(release, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise Refused("the release folder is missing, or is a link") from None
    try:
        marker = os.lstat(release / "WEB-BUILT")
        if not stat.S_ISREG(marker.st_mode):
            raise Refused("the release has no WEB-BUILT marker")
        if not service_release.is_frozen(release):
            raise Refused("the release folder is not read-only and ours: it was not staged, or was changed")
        service_release.release_id(release)
        service_release.venv_ok(release, deep=deep)
    except OSError:
        os.close(rfd)
        raise Refused("the release folder is incomplete") from None
    except (Refused, service_release.ReleaseRefused) as exc:
        os.close(rfd)
        raise (exc if isinstance(exc, Refused) else Refused(str(exc))) from None
    return rfd


def same_folder(release: Path, rfd: int) -> bool:
    try:
        a, b = os.lstat(release), os.fstat(rfd)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino) and stat.S_ISDIR(a.st_mode)


def migrations_known(release: Path) -> int:
    folder = release.joinpath(*MIGRATIONS)
    try:
        return sum(1 for n in os.listdir(folder) if MIGRATION_RE.fullmatch(n))
    except OSError:
        raise Refused("the release's migrations cannot be listed") from None


# ---------------------------------------------------------------------------------------------------- the DB-owner lock
def _record(fd: int) -> dict:
    try:
        rec = json.loads(os.pread(fd, 4096, 0).decode("utf-8"))
        return rec if isinstance(rec, dict) else {}
    except (ValueError, OSError):
        return {}


def _describe(rec: dict) -> str:
    try:
        return f"the {str(rec['road'])[:12]} server, release {str(rec.get('release', '?'))[:40]}, pid {int(rec['pid'])}, since {str(rec['since'])[:32]}"
    except (KeyError, ValueError, TypeError):
        return "another process (it did not say who it is)"


def _open_state(state: Path) -> int:
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        dfd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise Refused("the state folder is not a real folder") from None
    info = os.fstat(dfd)
    if info.st_uid != os.getuid() or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
        os.close(dfd)
        raise Refused("the state folder is not ours, or others can write in it")
    return dfd


def _open_lock_file(dfd: int) -> tuple[int, os.stat_result]:
    try:
        fd = os.open(LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
    except OSError:
        raise Refused("the owner lock file cannot be opened") from None
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077:
        os.close(fd)
        raise Refused("the owner lock file is not a private file of this user")
    return fd, info


def _exists(dfd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=dfd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return True  # cannot tell: treat as there (the stricter reading)


def refuse_unmarked_database(dfd: int) -> None:
    """The adoption rule (plan section 4): a database that was last used by a server that does not take the owner lock cannot be
    protected from it. This program never adopts one and NEVER writes the marker; the installer (a fresh folder) or
    `crewhub migrate --adopt` (an existing one, slice 4) does."""
    has_db = any(_exists(dfd, name) for name in ("crewhub.db", "crewhub.db-journal", "crewhub.db-wal", "crewhub.db-shm"))
    if has_db and not _exists(dfd, MARKER_NAME):
        raise Refused("this state folder holds a database that was not made under the owner lock: run crewhub migrate --adopt once as the owner")


def take_lock(state: Path, install_id: str, release_id: str) -> int:
    """The same lock `crewhub_loops.owner_lock` takes (slice 1), taken here by the launcher: exclusive, kernel, with the record."""
    dfd = _open_state(state)
    try:
        fd, _ = _open_lock_file(dfd)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            holder = _describe(_record(fd))
            os.close(fd)
            raise Refused(f"another owner holds the database: {holder}. Stop it first; two servers must never open one database.") from None
        try:
            refuse_unmarked_database(dfd)
        except Refused:
            os.close(fd)
            raise
        rec = {
            "v": 1, "road": "service", "pid": os.getpid(), "host": socket.gethostname(), "release": release_id,
            "install": install_id, "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }  # fmt: skip
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps(rec).encode(), 0)
        os.fsync(fd)
        os.set_inheritable(fd, True)  # the server is handed this very descriptor
        return fd
    finally:
        os.close(dfd)


def accept_inherited_lock(state: Path, install_id: str, fd: int, holder_pid: int) -> None:
    """Candidate mode: the descriptor must be this folder's lock file, ALREADY held (a second open cannot lock it), its record must
    name this install and `holder_pid` (the updater), and the folder must pass the adoption rule. Then the record names THIS process
    (the server's parent), since the candidate runs behind the scrubber."""
    dfd = _open_state(state)
    try:
        named, info = _open_lock_file(dfd)
        try:
            refuse_unmarked_database(dfd)
        except Refused:
            os.close(named)
            raise
    finally:
        os.close(dfd)
    try:
        try:
            same = os.fstat(fd)
        except OSError:
            raise Refused("the inherited owner lock is not an open descriptor") from None
        if (same.st_dev, same.st_ino) != (info.st_dev, info.st_ino):
            raise Refused("the inherited owner lock is not this state folder's lock file")
        try:
            fcntl.flock(named, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            pass
        else:
            raise Refused("the inherited owner lock is not held by anybody")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # on the holder's own open file description this succeeds; on any other it fails
        except OSError:
            raise Refused("the inherited descriptor is not the one that holds the owner lock") from None
        rec = _record(fd)
        if rec.get("road") != "service" or rec.get("install") != install_id or rec.get("pid") != holder_pid:
            raise Refused("the inherited owner lock does not belong to the updater of this install")
        rec["pid"] = os.getpid()
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps(rec).encode(), 0)
        os.fsync(fd)
    finally:
        os.close(named)


# ---------------------------------------------------------------------------------------------------- the server's environment
def server_env(xd: Path, xc: Path, xs: Path, release: Path, install_id: str, rid: str, port: int, lock_fd: int, proof: Path | None) -> dict[str, str]:
    home = os.environ["HOME"]
    run = xs / "run"
    run.mkdir(mode=0o700, exist_ok=True)
    try:
        os.unlink(run / "keys-ready")  # THIS run's readiness: a file of an earlier run must not admit a job (the API writes it again when its keys exist)
    except FileNotFoundError:
        pass
    sock = run / "api.sock"
    if len(str(sock)) >= SOCKET_PATH_LIMIT:
        raise Refused("the socket path is too long for a unix socket: use a shorter home folder")
    key = xc / "secrets" / "plugin-secrets.key"
    try:
        kinfo = os.lstat(key)
    except OSError:
        raise Refused("the plugin secrets key file is missing") from None
    if not stat.S_ISREG(kinfo.st_mode) or kinfo.st_uid != os.getuid() or kinfo.st_mode & 0o077 or kinfo.st_size != 32:
        raise Refused("the plugin secrets key is not a private 32-byte file of this user")
    config = release / "config" / "generic"
    env = {
        "PATH": f"{home}/.local/bin:/usr/local/bin:/usr/bin:/bin", "HOME": home, "LANG": "C.UTF-8",
        "CHL_SERVICE_PROFILE": "1", "CHL_OWNER_LOCK_FD": str(lock_fd), "CHL_INSTALL_ID": install_id, "CHL_RELEASE_ID": rid,
        "CHL_STATE_DIR": str(xs / "state"), "CHL_UPLOADS_DIR": str(xs / "uploads"), "CHL_SOCKET_PATH": str(sock),
        "CHL_CONFIG_DIR": str(config), "CHL_SKILLS_DIR": str(release / "skills"), "CHL_PLUGINS_DIR": str(release / "plugins"),
        "CHL_WEB_DIR": str(release / "apps" / "web" / "dist"), "CHL_PLUGIN_SECRETS_KEY_FILE": str(key),
        "CHL_HOST": "127.0.0.1", "CHL_PORT": str(port), "CHL_PUBLIC_URL": f"http://127.0.0.1:{port}",
        "CHL_ALLOWED_HOSTS": "127.0.0.1,localhost", "CHL_ALLOWED_ORIGINS": f"http://127.0.0.1:{port}",
        "CHL_COOKIE_SECURE": "auto", "CHL_DISPATCH_INITIAL": "gated", "CHL_AGENT_HOME": home,
        # slice 6: where this install's program and configuration are (the service-only routes read them) and the file the jobs' state is written to
        "CHL_SERVICE_DIR": str(xd), "CHL_SERVICE_RELEASE_DIR": str(release), "CHL_SERVICE_CONFIG_DIR": str(xc), "CHL_JOBS_STATUS_FILE": str(run / "jobs-status.json"),
        "CHL_HAS_RUN_FILE": str(xc / service_release.HAS_RUN),  # CL-962: the note that crewhub ran here, outside the data
    }  # fmt: skip
    if sys.platform == "darwin":
        env["CHL_DECODE_WATCHDOG"] = "1"  # macOS accepts no memory limit for the decode worker (CL-297 S2b)
    if proof is not None:
        env["CHL_BACKUP_PROOF_FILE"] = str(proof)
    (xs / "uploads").mkdir(mode=0o700, exist_ok=True)
    return env


def not_loaded(exc: Exception, version: tuple[int, ...]) -> str:
    """Why nothing was started, and what to do. Of the error only its kind: its text can hold a path."""
    kind = type(exc).__name__
    if version < (3, 11):
        return (
            f"Python {version[0]}.{version[1]} cannot load the release's log scrubber ({kind}), so nothing was started."
            " Install Python 3.11 or newer, so that python3 is that one, and try again"
        )
    return f"the release's log scrubber cannot be loaded ({kind}), so nothing was started. Try again once. If it comes back, report it with this line"


def load_scrubber(release: Path, rfd: int):  # noqa: ANN201
    """The release's own scrubber, imported through the open release folder where the system allows (Linux /proc/self/fd)."""
    via_fd = Path(f"/proc/self/fd/{rfd}/services/api/src")
    sys.path.insert(0, str(via_fd if via_fd.is_dir() else release / "services" / "api" / "src"))
    try:
        from crewhub_loops import logscrub
    except Exception as exc:  # noqa: BLE001 - a python that cannot load it must not run the server unscrubbed
        raise Refused(not_loaded(exc, sys.version_info[:3])) from None
    return logscrub


def run_child(cmd: list[str], env: dict[str, str], cwd: Path, lock_fd: int, logscrub) -> int:  # noqa: ANN001
    """The server behind the scrubber; a SIGTERM/SIGINT is forwarded; a requested stop that ends cleanly is exit 0."""
    child = subprocess.Popen(
        cmd, env=env, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        pass_fds=(lock_fd,), close_fds=True,
    )  # fmt: skip
    assert child.stdout is not None and child.stderr is not None
    asked: list[int] = []

    def stop(signum: int, _frame: object) -> None:
        asked.append(signum)
        if child.poll() is None:
            child.send_signal(signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    pumps = []
    dups: list[int] = []
    try:
        # pump alone owns the fds it is given: all four dups first, so the Popen pipes close their own numbers
        for source in (child.stdout.fileno(), 1, child.stderr.fileno(), 2):
            dups.append(os.dup(source))
        first, dups[:] = dups[:2], dups[2:]  # handed over: pump closes them, also when it fails
        pumps = logscrub.pump(*first)
        second, dups[:] = dups[:2], []
        pumps += logscrub.pump(*second)
    except Exception:  # noqa: BLE001 - never run unscrubbed: stop the child and say so
        for fd in dups:  # the dups pump was never given
            with contextlib.suppress(OSError):
                os.close(fd)
        child.kill()
        child.wait()
        raise Refused("the log scrubber could not be started") from None
    code = child.wait()
    for thread in pumps:
        thread.join(timeout=5)
    if asked and code in (0, -signal.SIGTERM, -signal.SIGINT):
        return 0  # we were asked to stop and the server did (uvicorn re-raises the signal after a clean shutdown): a clean stop
    return 128 - code if code < 0 else code  # a server killed by a signal nobody asked for is a failure (128 + the signal)


# ---------------------------------------------------------------------------------------------------- ordinary mode
LOOK_S = 600  # reading one number; after a crash SQLite first reads the whole -wal
ARCHIVE_S = 24 * 3600  # the largest archive there can be (two parts of `service_backup.MAX_PART`) goes over the disk some ten times: that fits at 16 MB/s
NO_START = "no verified backup, no migration, no start"


def _unanswered(why: str, *, later: bool = False) -> Refused:
    """`later`: it can pass by itself, so the service tries again. After a 6 systemd never does."""
    refused = Refused(f"crewhub's own Python could not look at the database or copy it ({why}); {NO_START}")
    if later:
        refused.code = service_release.NOT_THERE
    return refused


def run_helper(release: Path, limit: float, *words: str) -> str:
    """`service_backup.py` beside this file, on the python of the release that was proven: what it wrote. It gets no descriptor but its own three, so never the owner
    lock. It is never left behind: a stop of this program kills it, and its standard input ends with this program, whatever ended that."""
    running: list[subprocess.Popen[str]] = []
    asked: list[int] = []

    def stop(signum: int, _frame: object) -> None:
        asked.append(signum)
        for child in running:
            child.kill()

    before = {signum: signal.signal(signum, stop) for signum in (signal.SIGTERM, signal.SIGINT)}
    theirs, ours = os.pipe()
    out, why, later = "", None, words[0] == "look"  # never a backup: each try can leave half a copy behind
    try:
        child = subprocess.Popen(
            [str(release / ".venv" / "bin" / "python"), "-I", "-B", str(Path(__file__).resolve().parent / "service_backup.py"), *words],
            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.environ["HOME"], "LANG": "C.UTF-8"}, cwd="/",
            stdin=theirs, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )  # fmt: skip
        running.append(child)
        if asked:  # the stop came while it was being started
            child.kill()
        out, _ = child.communicate(timeout=limit)
        if child.returncode != 0:
            why, later = f"it ended with exit {child.returncode}", later and child.returncode == -signal.SIGKILL  # the system's own way when memory is short
    except subprocess.TimeoutExpired:
        why = "it did not answer in time"
        running[0].kill()
        with contextlib.suppress(subprocess.TimeoutExpired):  # a disk that hangs can hold it
            running[0].wait(timeout=5)
    except OSError:
        why = "it does not start"
    except ValueError:
        why, later = "its answer cannot be read", False
    finally:
        os.close(theirs)
        os.close(ours)
        for signum, handler in before.items():
            signal.signal(signum, handler)
    if asked:
        os.kill(os.getpid(), asked[0])  # the stop that was asked for, as if nothing had been in between
        raise Refused("the start was stopped")
    if why:
        raise _unanswered(why, later=later)
    return out


def ask_helper(release: Path, limit: float, *words: str) -> dict:
    """Its answer is data: everything in it is checked here or by the caller."""
    try:
        found = json.loads(run_helper(release, limit, *words))
    except ValueError:
        found = None
    if not isinstance(found, dict) or not isinstance(found.get("said"), list):
        raise _unanswered("its answer cannot be read")
    for line in found["said"]:
        print(line, flush=True)
    if isinstance(found.get("refused"), str):
        raise Refused(f"{found['refused']}; {NO_START}")
    if "error" in found:
        kind = str(found["error"])
        raise _unanswered(kind if kind.isidentifier() else "its answer cannot be read")
    return found


def backup_gate(xs: Path, release: Path, install_id: str) -> Path | None:
    known = migrations_known(release)
    have = ask_helper(release, LOOK_S, "look", str(xs / "state" / "crewhub.db")).get("have", "")
    if have is None:
        return None  # no database yet
    if type(have) is not int:
        raise _unanswered("its answer cannot be read")
    if have == 0 or have >= known:
        return None  # nothing in it yet, or nothing pending (a newer database is the server's own refusal)
    version, commit = service_release.read_release_file(release)
    name = ask_helper(release, ARCHIVE_S, "archive", str(xs), version, commit, install_id).get("proof")
    if not isinstance(name, str) or not service_backup.PROOF_RE.fullmatch(name):
        raise _unanswered("its answer cannot be read")
    proof = xs / "backup" / name
    try:
        info = os.lstat(proof)
    except OSError:
        raise _unanswered("the proof it names is not there") from None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
        raise _unanswered("the proof it names is not a private plain file of this user")
    return proof


def it_ran_here(xc: Path, xs: Path, release: Path) -> int:
    """CL-962: 0: go on. 7: crewhub ran here before and its database is not there, or that cannot be told (a disk that is not connected yet). Nothing is made then,
    and the service tries again: 6 would stop it for good. A database that is there is not asked about here: the server looks at it itself."""
    try:
        info = os.stat(xs / "state" / "crewhub.db")
        if stat.S_ISREG(info.st_mode) and info.st_size > 0:
            return 0
    except OSError:
        pass  # not there, or it cannot be told: the release's own question says which
    try:
        code, said = service_release.ask_whether_it_ran(os.environ["HOME"], xc, xs, release)
    except subprocess.TimeoutExpired:
        code, said = service_release.NOT_THERE, "crewhub cannot see whether its database is there: the disk does not answer"
    if code == service_release.NOT_THERE:
        if said:  # nothing: the log said it less than an hour ago
            say(said)
    elif code:
        raise Refused(f"the question whether crewhub ran here before did not end well (exit {code})")
    return code


def run_ordinary() -> int:
    xd, xc, xs = layout()
    if os.path.lexists(xs / "update" / "IN-PROGRESS"):
        raise Refused("an update is in progress or was interrupted: finish it with this:\n    crewhub service update")
    manifest = load_manifest(xc)
    install_id, port = manifest["install_id"], manifest["port"]
    release = resolve_pointer(xd)
    rfd = prove_release(xd, release)
    rfd2 = -1
    try:
        rid = service_release.release_id(release)
        if rid not in (manifest["release"], manifest.get("next")):
            raise Refused("the pointer names another release than the manifest expects")
        logscrub = load_scrubber(release, rfd)
        code = it_ran_here(xc, xs, release)  # CL-962: before the lock, which makes the state folder
        if code:
            return code
        lock_fd = take_lock(xs / "state", install_id, rid)  # before the ports: a second start must meet the OWNER, not a busy port
        problems = service_ports.ports_ok(port, bind="both", allow_sharing_target=True)
        if problems:
            raise Refused(problems[0])
        proof = backup_gate(xs, release, install_id)
        env = server_env(xd, xc, xs, release, install_id, rid, port, lock_fd, proof)
        rfd2 = prove_release(xd, release)  # the proof AGAIN, as the last step before the start, on a freshly opened folder
        if not same_folder(release, rfd2) or service_release.release_id(release) != rid:
            raise Refused("the release folder changed while the service was starting")
        python = release / ".venv" / "bin" / "python"
        reporter = service_jobs.Reporter(xs / "run" / "jobs-status.json")  # the three jobs' state, in the words the status page reads
        reporter.start()
        try:
            return run_child([str(python), "-I", "-m", "crewhub_loops.serve"], env, xs, lock_fd, logscrub)
        finally:
            reporter.stop_event.set()
    finally:
        os.close(rfd)
        if rfd2 >= 0:
            os.close(rfd2)


# ---------------------------------------------------------------------------------------------------- candidate mode
def claim_token(update: Path) -> dict:
    """The one-shot token: claimed by an atomic rename (a second candidate finds nothing), read, and deleted."""
    token_path, claimed = update / "candidate-token", update / f"candidate-token.claimed-{os.getpid()}"
    try:
        os.rename(token_path, claimed)
    except OSError:
        raise Refused("there is no candidate token to claim (it is single-use)") from None
    try:
        return read_private_json(claimed, "the candidate token")
    finally:
        try:
            os.unlink(claimed)
        except OSError:
            pass


def run_candidate(rid_arg: str) -> int:
    if not RELEASE_ID_RE.fullmatch(rid_arg):
        raise EOFError  # usage
    tag = rid_arg.split("+", 1)[0]
    xd, xc, xs = layout()
    update = xs / "update"
    try:
        journal_id = (update / "IN-PROGRESS").read_text().strip()
    except OSError:
        raise Refused("no update is in progress: the candidate mode is the updater's only") from None
    token = claim_token(update)
    updater = token.get("updater_pid")
    if token.get("v") != 1 or token.get("journal_id") != journal_id or not journal_id or token.get("release_id") != rid_arg:
        raise Refused("the candidate token is not for this update and release")
    if not isinstance(updater, int) or updater != os.getppid():
        raise Refused("the candidate was not started by the updater named in its token")
    try:
        os.kill(updater, 0)
    except OSError:
        raise Refused("the updater named in the candidate token is gone") from None
    phase = None
    try:
        for line in (update / "journal").read_text().splitlines():
            entry = json.loads(line)
            if isinstance(entry, dict) and entry.get("id") == journal_id:
                phase = entry.get("phase")
    except (OSError, ValueError):
        raise Refused("the update journal cannot be read") from None
    if phase != "migrating":
        raise Refused("the update is not in its migrating phase")
    manifest = load_manifest(xc)
    install_id, port = manifest["install_id"], manifest["port"]
    if manifest.get("next") != rid_arg:
        raise Refused("the manifest does not name this release as the one being committed")
    problems = service_ports.policy_problems(port)
    if problems:
        raise Refused(problems[0])
    release = xd / "releases" / tag
    rfd = prove_release(xd, release, deep=True)  # the venv re-hashed in full: nothing the proof does not bind
    try:
        if service_release.release_id(release) != rid_arg:
            raise Refused("the release folder is not the one named")
        have, recorded = service_release.tree_hash(release), service_release.recorded_tree_hash(release)
        if not (have == recorded == token.get("tree_sha256")):
            raise Refused("the release folder is not what was verified when it was staged")
        try:
            lock_fd = int(os.environ.get("CHL_OWNER_LOCK_FD", ""))
        except ValueError:
            raise Refused("the candidate needs the updater's owner lock as an inherited descriptor") from None
        accept_inherited_lock(xs / "state", install_id, lock_fd, updater)
        proof_name = token.get("proof")
        if not isinstance(proof_name, str) or not service_backup.PROOF_RE.fullmatch(proof_name):
            raise Refused("the candidate token names no backup proof")
        env = server_env(xd, xc, xs, release, install_id, rid_arg, port, lock_fd, xs / "backup" / proof_name)
        logscrub = load_scrubber(release, rfd)
        if not same_folder(release, rfd):
            raise Refused("the release folder changed while the candidate was starting")
        python = release / ".venv" / "bin" / "python"
        return run_child([str(python), "-I", "-m", "crewhub_loops.serve", "--migrate-only"], env, xs, lock_fd, logscrub)
    finally:
        os.close(rfd)


def main(argv: list[str]) -> int:
    try:
        if argv == []:
            return run_ordinary()
        if len(argv) == 3 and argv[0] == "--candidate" and argv[2] == "--migrate-only":
            return run_candidate(argv[1])
        raise EOFError
    except EOFError:
        print("usage: crewhub-launch   (no argument)\n       crewhub-launch --candidate <tag>+<commit> --migrate-only   (the updater only)", file=sys.stderr)
        return EXIT_USAGE
    except (Refused, service_release.ReleaseRefused) as exc:
        say(str(exc))
        return getattr(exc, "code", EXIT_REFUSED)
    except Exception as exc:  # noqa: BLE001 - one sentence, no path, no traceback
        say(f"an unexpected error stopped the start ({type(exc).__name__})")
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
