"""`crewhub service ...` and `crewhub migrate --adopt` (CL-536 slice 4): the commands of the crewhub SERVICE on Linux (and WSL with systemd) and, from CL-536 slice 7, on macOS under launchd (`Names`, `_launchctl`, the plists of `infra/service/launchd/`; the other commands use the same code through `systemctl()`, which speaks launchctl on Darwin).

    crewhub service install [--release-dir DIR] [--port N] [--uploads-backup on|off]
    crewhub service start | stop | restart | status | logs [-f] | backup [--uploads-backup on|off|once]
    crewhub service update [crewhub-loops-<tag>.tar.gz | --latest]    (a signed tarball with SHA256SUMS and SHA256SUMS.minisig beside it; --latest: fetch the newest release first; no argument: finish an interrupted update)
    crewhub service restore <snapshot folder | crewhub-backup-*.tar | uploads-*.tar>
    crewhub migrate --adopt

The layout is the plan's: XD `~/.local/share/crewhub-loops` (bin/, releases/<tag>/, current -> the pointer), XC `~/.config/crewhub-loops` (service.json, secrets/),
XS `~/.local/state/crewhub-loops` (state/ with the database, uploads/, backup/, run/, update/). The units are systemd USER units written from
`infra/service/*` with absolute paths and no shell. Nothing here runs a command through a shell. systemctl, loginctl and journalctl are found in fixed
places, never through PATH, and every call goes through `Deps.run`, which a test replaces with a recorded argv list.

Install writes `XC/install-inventory.json` (0600): the install id, the folders it MADE, the releases it staged (tag + tree hash, and the environment hash), the data
files it names (the database, only in a state folder it made) and every file it made (path + sha256), with the inventory's sha256 recorded in the manifest.
`crewhub service uninstall [--purge-data]` (`service_remove.py`, CL-548) deletes exactly what that inventory names, after a printed plan, and nothing else.
`crewhub service purge-my-data [--all]` (`service_purge.py`, CL-568) lists the person's data (uploads, backups, adopt.log, the database) with sizes; at a terminal, after the
full install id and DELETE MY DATA are typed, it stops the service and deletes exactly that list (and the keys the service made for this install, from its own record).

Install is all-or-nothing: every check that needs no write comes first (Linux, not root, a systemd user manager, not installed yet, a complete release, safe
paths, the ports guard, uv, lingering); after the first change to the machine a failure stops what was started and rolls back: files that were there before are
RESTORED from a copy (a folder's old mode too), files and folders this run made are removed (a path is registered for that ONLY after this run's own exclusive create of it succeeded, and
existence is tested with lstat: a dangling link counts as existing and is never touched), the units are disabled and systemd reloaded; then it LISTS what is on the machine, read by name (CL-763), and claims nothing more. The installer writes the fresh state folder's
marker `.owner-lock-v1` (the launcher never does); an existing database is never adopted by install: `crewhub migrate --adopt` does that, explicitly.
Standard library only.
"""

from __future__ import annotations

import argparse
import configparser
import functools
import getpass
import hashlib
import json
import os
import plistlib
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
import http.client
import socket
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import service_backup  # noqa: E402
import service_extract  # noqa: E402
import service_fs  # noqa: E402
import service_jobs  # noqa: E402
import service_ports  # noqa: E402
import service_release  # noqa: E402

EXIT_OK, EXIT_RED, EXIT_USAGE, EXIT_NOT_INSTALLED, EXIT_REFUSED = 0, 1, 2, 3, 6
LOCK_NAME, MARKER_NAME, INVENTORY = ".owner.lock", ".owner-lock-v1", "install-inventory.json"
UNIT_MARK = "# crewhub-service:"
SERVER, BACKUP_TIMER = "crewhub.service", "crewhub-backup.timer"
JOBS = ("crewhub-host-watch.service", "crewhub-postman-watch.service", "crewhub-lane-watch.service")  # the host watch FIRST (`_call_limit`); CL-776: the lane watch
UNITS = (SERVER, *JOBS, "crewhub-team-probe.service", "crewhub-team-probe.timer", "crewhub-backup.service", BACKUP_TIMER)
ENABLE = (SERVER, *JOBS, "crewhub-team-probe.timer", BACKUP_TIMER)
BIN_FILES = (
    ("crewhub_launch.py", "crewhub-launch", 0o755), ("crewhub_backup.py", "crewhub-backup", 0o755),
    ("service_ports.py", "service_ports.py", 0o644), ("service_release.py", "service_release.py", 0o644), ("service_backup.py", "service_backup.py", 0o644),
    ("service_jobs.py", "service_jobs.py", 0o644), ("crewhub_wait_ready.py", "crewhub-wait-ready", 0o755),
)  # fmt: skip
LAUNCHCTL = ("/bin/launchctl",)
LAB_SUFFIX = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,23}")  # CL-536 slice 7: a lab run's label suffix (`dev.crewhub.service.<suffix>`): letters, digits, dot, dash
PUBKEY_MEMBER = ("signing", "minisign.pub")  # CL-746: the release's public key, read at install (cmd_install) and a REQUIRED release member
DARWIN_BASES = ("dev.crewhub.service", "dev.crewhub.host-watch", "dev.crewhub.postman-watch", "dev.crewhub.lane-watch", "dev.crewhub.team-probe", "dev.crewhub.backup")  # the six launchd agents (the team probe is one agent with StartInterval, the backup one with StartCalendarInterval; CL-776: the lane watch)
SYSTEMCTL = ("/usr/bin/systemctl", "/bin/systemctl")
LOGINCTL = ("/usr/bin/loginctl", "/bin/loginctl")
JOURNALCTL = ("/usr/bin/journalctl", "/bin/journalctl")
SAFE_PATH = re.compile(r"[A-Za-z0-9._/+@:=,~-]+")  # what may be written into a unit file: no space, %, quote, $ or backslash
WSL_KEEPALIVE_XML = "wsl-keepalive.xml"  # in XC: the Task Scheduler entry of this distro (CL-536 slice 8), written by the install, run by the person in Windows
WSL_KEEPALIVE_TASK = "crewhub-wsl-keepalive"
WSL_IDLE = ("/usr/bin/sleep", "infinity")  # what the task runs in the distro; `status` looks for it
DISTRO_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
WSL_NO_SYSTEMD = "this WSL has no systemd: enable it in /etc/wsl.conf, then run wsl --shutdown"
DOCKER_SENTENCE = (
    "this folder is under a Docker mount: a container or volume of the local Docker daemon covers it, and a Docker image that does not take the owner lock"
    " cannot be kept away from it. Remove that container (docker rm) or deploy an image that takes the lock (it writes the marker itself); until then no"
    " service may use this folder"
)
OWNER_STATE_DIRS = ("state", "uploads", "backup", "run")  # folders of XS that hold only this install's own data


class Refused(RuntimeError):
    """The command cannot go on; the message is the one sentence printed (exit 6)."""


@dataclass(frozen=True)
class Names:
    """CL-536 slice 7: what the service's supervised things are CALLED on this platform. On Linux they are the systemd unit names (`crewhub.service`, ...). On macOS each identifier is the launchd agent's plist
    file name (`dev.crewhub.service<suffix>.plist`, a lab run's suffix included), its label is the file name without `.plist`, and the team probe and the backup are ONE agent each (no timer unit).
    Every command takes its identifiers from here, never from the Linux constants."""

    darwin: bool
    suffix: str = ""

    @property
    def server(self) -> str:
        return self._file("dev.crewhub.service") if self.darwin else SERVER

    @property
    def jobs(self) -> tuple[str, ...]:
        """The long-running jobs, the host watch FIRST (`_call_limit`). An install made before CL-776 has no lane watch unit (no command adds one to an existing install yet): every caller keeps only the jobs whose file is ours (`_our_units`)."""
        return tuple(self._file(f"dev.crewhub.{job}") for job in ("host-watch", "postman-watch", "lane-watch")) if self.darwin else JOBS

    @property
    def units(self) -> tuple[str, ...]:
        return tuple(self._file(base) for base in DARWIN_BASES) if self.darwin else UNITS

    @property
    def enable(self) -> tuple[str, ...]:
        return self.units if self.darwin else ENABLE  # on macOS every agent is bootstrapped: the interval and calendar ones wait for their time

    @property
    def probe(self) -> str:
        return self._file("dev.crewhub.team-probe") if self.darwin else "crewhub-team-probe.service"

    @property
    def backup_job(self) -> str:
        return self._file("dev.crewhub.backup") if self.darwin else "crewhub-backup.service"

    def _file(self, base: str) -> str:
        return f"{base}{'.' + self.suffix if self.suffix else ''}.plist"

    def label(self, unit: str) -> str:
        return unit.removesuffix(".plist")

    def short(self, unit: str) -> str:
        """The job's short name for the status lines: `crewhub-host-watch` / `dev.crewhub.host-watch`."""
        return self.label(unit) if self.darwin else unit.removesuffix(".service")

    def template(self, unit: str) -> str:
        """The release's template for this identifier (`infra/service/<this>` or `infra/service/launchd/<this>`): the suffix is not part of the template's name."""
        if not self.darwin:
            return unit
        return unit.removesuffix(".plist").removesuffix("." + self.suffix if self.suffix else "") + ".plist"

    def ours(self, text: str) -> bool:
        """Is this file one THIS program wrote? A unit starts with the mark; a plist carries it in an XML comment right after the prolog."""
        return text.startswith(UNIT_MARK) if not self.darwin else UNIT_MARK.lstrip("# ") in text[:1500] and text.lstrip().startswith("<?xml")


def names(deps: "Deps") -> Names:
    if deps.platform != "darwin":
        return Names(False)  # the lab suffix is read and judged on a Mac only: a bad CREWHUB_LAB_SUFFIX changes nothing on Linux or WSL
    suffix = getattr(deps, "label_suffix", "") or ""
    if suffix and (not LAB_SUFFIX.fullmatch(suffix) or "--" in suffix):
        raise Refused("CREWHUB_LAB_SUFFIX is a lab run's label suffix: letters, digits, dots and single dashes only (at most 24, no `--`)")
    return Names(True, suffix)


def _real_ran_before(lay: Layout, release: Path) -> str | None:
    """CL-962: what to say when crewhub ran here before and its database is not there (or that cannot be told); None when nothing is wrong. Asked of the release."""
    try:
        code, said = service_release.ask_whether_it_ran(str(lay.home), lay.xc, lay.xs, release, "--say")
    except (OSError, subprocess.TimeoutExpired):
        return None  # a command that only wants to tell it: the start itself refuses
    return said if code == service_release.NOT_THERE else None


def _real_stage(source: Path, dest: Path, uv: str) -> None:
    shutil.copytree(source, dest, symlinks=True, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".venv", ".venv-ok", ".venv-ok.tmp", ".tree-sha256", ".tree-sha256.tmp", "node_modules"))
    service_release.build_venv(dest, uv=uv)
    service_release.record_tree_hash(dest)
    service_release.freeze(dest)


def _real_take_lock(state: Path, install_id: str, release_id: str) -> int:
    import crewhub_launch

    try:
        return crewhub_launch.take_lock(state, install_id, release_id)
    except crewhub_launch.Refused as exc:
        raise Refused(str(exc)) from None


def _real_release_lock(lock: int) -> None:
    try:
        os.close(lock)
    except OSError:
        pass


def _real_minisign() -> str | None:
    for path in service_extract.minisign_candidates(sys.platform):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


class _HttpsRedirects(urllib.request.HTTPRedirectHandler):
    """At most 3 redirects, and only to https (the bootstrap's `--max-redirs 3 --proto-redir =https`)."""

    max_redirections = 3

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
        if not newurl.startswith("https://"):
            raise urllib.error.HTTPError(newurl, code, "a redirect to something that is not https", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _real_download(fs, url: str, dest: Path, max_bytes: int) -> None:  # noqa: ANN001
    """`--update --latest`: one file from `url` into `dest` (a new file in a private folder this run made, written through `fs`), at most `max_bytes`, at most 900 s in all.
    https only (plain http only to this computer, for a mirror under test); any failure is one sentence."""
    import urllib.error

    deadline = time.monotonic() + 900
    try:
        with urllib.request.build_opener(_HttpsRedirects).open(urllib.request.Request(url, headers={"User-Agent": "crewhub-service-update"}), timeout=30) as reply:
            declared = reply.headers.get("Content-Length")
            if reply.status != 200 or (declared is not None and declared.isdigit() and int(declared) > max_bytes):
                raise Refused(f"could not download {url}: the answer was not acceptable")
            total = 0
            with fs.create(dest) as out:
                while chunk := reply.read(1 << 16):
                    total += len(chunk)
                    if total > max_bytes or time.monotonic() > deadline:
                        raise Refused(f"could not download {url}: it is too large or too slow")
                    out.write(chunk)
    except (urllib.error.URLError, OSError, ValueError):
        raise Refused(f"could not download {url}") from None


RELEASE_BASE = "https://dl.crewhub.dev"  # the bootstrap's BASE_URL; CREWHUB_RELEASE_BASE changes it for a mirror or a test (https, or http to this computer only)


def _real_ports_open(port: int) -> list[int]:
    """Which of the service's two ports (main, sharing) still accept a connection on the loopback."""
    import socket

    open_ports = []
    for p in (port, port + 1):
        for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            try:
                sock = socket.socket(family, socket.SOCK_STREAM)
            except OSError:
                continue
            try:
                sock.settimeout(1)
                if sock.connect_ex((host, p)) == 0:
                    open_ports.append(p)
                    break
            except OSError:
                pass
            finally:
                sock.close()
    return open_ports


def _real_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists, it is only not ours to signal
    return True


def _read_bounded(argv: list[str], limit: int = 8192, deadline_s: float = 10.0, popen: Callable[..., Any] | None = None, killpg: Callable[[int, int], None] = os.killpg) -> str | None:
    """Run a read-only tool in its OWN process group and read at most `limit` bytes of its output against a hard deadline (`select` on the pipe: a tool that stalls with its output open is cut
    at the deadline, not waited for). The whole group is killed and the tool reaped on the way out, always. None when it cannot be run or did not finish in time; `popen` and `killpg` are the
    test's seams."""
    import select
    import signal

    end = time.monotonic() + deadline_s
    try:
        proc = (popen or subprocess.Popen)(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)  # noqa: S603
    except OSError:
        return None
    chunks: list[bytes] = []
    total, finished = 0, True
    try:
        fd = proc.stdout.fileno()
        while total < limit:
            left = end - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                finished = False
                break
            data = os.read(fd, min(4096, limit - total))
            if not data:
                break
            chunks.append(data)
            total += len(data)
    finally:
        try:
            killpg(proc.pid, signal.SIGKILL)  # the group it made (start_new_session: the group id is its pid), never another
        except (ProcessLookupError, PermissionError):
            pass
        proc.stdout.close()
        proc.wait()
    return b"".join(chunks).decode("utf-8", "replace") if finished else None


def _probe_timeout(deps: "Deps", tool: str, limit: float, deadline: float | None) -> float:
    """Share one monotonic deadline across all the probes in a shutdown wait."""
    if deadline is None:
        return limit
    remaining = deadline - deps.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(tool, 0)
    return min(limit, remaining)


def _real_pid_identity(deps: "Deps", pid: int, deadline: float | None = None) -> str | None:
    """Who a pid IS right now: its start time and command (`ps -o lstart=,command=`), so a pid that was reused by another process is told apart. None: it could not be READ (a failed `ps`, a
    timeout, no such process): unknown, which the callers never take for "gone"."""
    ps = "/bin/ps" if deps.platform == "darwin" else "/usr/bin/ps"
    text = _read_bounded([ps, "-o", "lstart=,command=", "-p", str(pid)], 4096, _probe_timeout(deps, ps, 10.0, deadline))
    return text.strip() or None if text is not None else None


def _real_port_holder(port: int) -> str | None:
    """Who listens on 127.0.0.1:<port>, in words ("pid 123 (python3)"), or None when it cannot be told (a missing tool, nobody listening). macOS: `lsof`; Linux: `ss`. Read only."""
    if sys.platform == "darwin":
        argv = ["/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpc"]
    else:
        argv = ["ss", "-ltnpH", f"sport = :{port}"]
    out = _read_bounded(argv)
    if out is None:
        return None
    if sys.platform == "darwin":
        pid = re.search(r"^p(\d+)$", out, re.M)
        name = re.search(r"^c(.+)$", out, re.M)
        return f"pid {pid.group(1)} ({name.group(1) if name else 'unknown program'})" if pid else None
    found = re.search(r'users:\(\("([^"]+)",pid=(\d+)', out)
    return f"pid {found.group(2)} ({found.group(1)})" if found else None


def _real_unit_pid(deps: "Deps", unit: str, deadline: float | None = None) -> int:
    """The pid of the service's own main process (systemd `MainPID`; launchd `pid = N` of `launchctl print`), 0 when it has none or it cannot be read."""
    if deps.platform == "darwin":
        done = systemctl(deps, "main-pid", unit, strict=deadline is not None, deadline=deadline)
    else:
        done = systemctl(deps, "show", "-p", "MainPID", "--value", unit, deadline=deadline)
    text = done.stdout.strip()
    return int(text) if done.returncode == 0 and text.isdigit() else 0


class RealDb:
    """The database questions the update and the restore ask, over real SQLite files (read-only opens)."""

    @staticmethod
    def _ro(path: Path):  # noqa: ANN205
        import sqlite3

        return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)

    def service_key_files(self, path: Path) -> list[tuple[str, str, str]] | None:
        """CL-762: the rows of `service_key_files` (file name, sha256, install id): the files the running service made itself in its key folder. The purge
        calls this only once the service is STOPPED and the owner lock is held (outside review round 1 on #1669), so nothing is written meanwhile. A stopped service
        closed its database cleanly, so everything is in the main file: it is opened `immutable=1`, read-only and WITHOUT the -wal/-shm files, because a
        plain read-only open of a WAL database creates both and leaves them behind (a purge would then find files its plan never named). A database that
        still has a -wal with content (not closed cleanly) is not read at all: None. [] when the table is not there (a database from before it: nothing is
        recorded, nothing will be removed). None when the database cannot be read. The values are returned as they are: the purge judges every one."""
        import sqlite3

        import service_remove

        wal = path.with_name(path.name + "-wal")
        try:
            if wal.exists() and wal.stat().st_size > 0:
                return None
            conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True, timeout=10)
            try:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'service_key_files'").fetchone() is None:
                    return []
                return [
                    (row[0], row[1], row[2])
                    for row in conn.execute("SELECT file_name, sha256, install_id FROM service_key_files ORDER BY file_name").fetchmany(service_remove.SERVICE_KEY_ROWS_MAX + 1)
                ]
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            return None

    def schema(self, path: Path) -> int | None:
        import sqlite3

        if not path.is_file():
            return None
        try:
            conn = self._ro(path)
            try:
                return int(conn.execute("PRAGMA user_version").fetchone()[0])
            finally:
                conn.close()
        except sqlite3.Error:
            return None

    def integrity_ok(self, path: Path) -> bool:
        import sqlite3

        try:
            conn = self._ro(path)
            try:
                return conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            finally:
                conn.close()
        except sqlite3.Error:
            return False

    def known_files(self, path: Path) -> set[str]:
        return service_backup.known_files(path)

    def known_schema(self, release: Path) -> int:
        import crewhub_launch

        return crewhub_launch.migrations_known(release)

    def keys_known(self, replaced: Path, restored: Path, items: list[tuple[str, str, str | None]]) -> dict[str, str] | None:
        """CL-725: `service_restore.keys_known_in` over the two database FILES, both opened read-only (the restored one as `main`, the replaced one attached as
        `old`); None when either cannot be read. No digest leaves the query."""
        import sqlite3

        import service_restore

        try:
            conn = self._ro(restored)
            try:
                conn.execute("ATTACH DATABASE ? AS old", (f"{replaced.resolve().as_uri()}?mode=ro",))
                return service_restore.keys_known_in(conn, items)
            finally:
                conn.close()
        except sqlite3.Error:
            return None

    def audit_since(self, path: Path, iso: str) -> int:
        import sqlite3

        try:
            conn = self._ro(path)
            try:
                return int(conn.execute("SELECT count(*) FROM audit_entries WHERE ts > ?", (iso,)).fetchone()[0])
            finally:
                conn.close()
        except sqlite3.Error:
            return -1


def _real_snapshot(lay, version: str, commit: str, install_id: str):  # noqa: ANN001, ANN202
    """The verified archive and its one-run proof (None when there is no database yet): (archive name, schema, proof name)."""
    if service_backup.user_version(lay.xs / "state" / "crewhub.db") is None:
        return None
    archive, schema = service_backup.make_archive(lay.xs, version=version, commit=commit, install_id=install_id)
    proof = service_backup.write_proof(archive, schema)
    return archive.name, schema, proof.name


def _keeps(held: int | None) -> tuple[int, ...]:
    """`pass_fds` for the update's lock (None: this file system cannot lock the folder)."""
    return () if held is None else (held,)


def _real_build(release: Path, uv: str, held: int | None) -> None:
    """CL-927: `held` is the update's lock. uv gets it too: after a killed update it may still write into this release, and no other update may start until it ends."""
    service_release.build_venv(release, uv=uv, run=functools.partial(subprocess.run, pass_fds=_keeps(held)))
    service_release.record_tree_hash(release)
    service_release.freeze(release)


def _real_run_candidate(launcher: Path, rid: str, lock_fd: int, held: int | None) -> int:
    """The launcher's candidate mode as a child of this process (so the token's updater pid is ours), the owner lock inherited, and the update's lock (CL-927): after a killed
    update no recovery may start next to a migration that still runs."""
    env = {"HOME": os.environ.get("HOME", ""), "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "CHL_OWNER_LOCK_FD": str(lock_fd)}
    done = subprocess.run([str(launcher), "--candidate", rid, "--migrate-only"], env=env, stdin=subprocess.DEVNULL, pass_fds=(lock_fd, *_keeps(held)), timeout=3600, check=False)
    return done.returncode


WRAPPER_MARK = "crewhub-service wrapper"


def wrapper_body(xd: Path, xs: Path, xc: Path) -> str:
    """The `crewhub` command: runs the ACTIVE release's own python and CLI, and points the CLI at THIS install's socket (XS/run/api.sock) and keys folder (XC/secrets) unless the person set CREWHUB_SOCKET or CREWHUB_SECRETS_DIR:
    without them the CLI uses /run/crewhub-loops/api.sock (the server's address, which a service install does not have; CL-536) and ~/.config/crewhub-loops/secrets (the default of every platform, CL-491 A2), which is this install's XC/secrets. The API's `domain/service_command.py` writes and
    compares the same lines (a test pins them)."""
    return (
        f'#!/bin/sh\n# {WRAPPER_MARK} (CL-536)\nCREWHUB_SOCKET="${{CREWHUB_SOCKET:-{xs}/run/api.sock}}"\nexport CREWHUB_SOCKET\n'
        f'CREWHUB_SECRETS_DIR="${{CREWHUB_SECRETS_DIR:-{xc}/secrets}}"\nexport CREWHUB_SECRETS_DIR\n'
        f'exec "{xd}/current/.venv/bin/python" "{xd}/current/clients/crewhub.py" "$@"\n'
    )


def wrapper_is_ours(xd: Path, xs: Path, xc: Path, text: str) -> bool:
    """The file is THIS install's `crewhub` command only when its whole content is byte for byte one of the bodies this install writes (the form before CL-536 named the socket, or the
    current one). Never a mark, never a look at the exec line: a file that only looks like ours, or runs another install's program, is somebody else's."""
    old = f'#!/bin/sh\n# {WRAPPER_MARK} (CL-536)\nexec "{xd}/current/.venv/bin/python" "{xd}/current/clients/crewhub.py" "$@"\n'
    return text in (old, wrapper_body(xd, xs, xc))


def wrapper_left_alone(xd: Path) -> str:
    return f"~/.local/bin/crewhub belongs to something else: left as it is; run {xd}/current/.venv/bin/python {xd}/current/clients/crewhub.py directly"


SETUP_CODE_PATH = "/api/service/setup-code"
SETUP_CODE_RE = re.compile(r"chs_[A-Za-z0-9_-]{43}")
SETUP_CODE_TTL_WORDS = "valid for ten minutes, single use"


def parse_setup_code(body: object) -> tuple[str, str] | None:
    """(code, expiresAt) from the server's `SetupCodeOut` JSON (`contracts/service.py`: `{"v": 1, "code": "chs_...", "expiresAt": "..."}`), or None for anything else.
    The contract test feeds the server's own serializer output into THIS function."""
    if not isinstance(body, dict) or body.get("v") != 1:
        return None
    code, expires = body.get("code"), body.get("expiresAt")
    if not isinstance(code, str) or not SETUP_CODE_RE.fullmatch(code) or not isinstance(expires, str) or not 20 <= len(expires) <= 40:
        return None
    return code, expires


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str) -> None:
        super().__init__("localhost", timeout=10)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(10)
        self.sock.connect(self._path)


def _real_setup_code(sock: Path) -> tuple[str, str] | str | None:
    """Ask the running service for a one-time setup code over its UNIX SOCKET (`XS/run/api.sock`; the folder is the person's own, 0700). (code, expires) | `closed`
    (409: setup is done, there is an account) | None (the service did not answer or answered something else). The code is returned to the caller and goes nowhere else."""
    try:
        conn = _UnixConnection(str(sock))
        try:
            conn.request("POST", SETUP_CODE_PATH, body=b"", headers={"Host": "localhost", "Content-Length": "0"})
            response = conn.getresponse()
            raw = response.read(4096)
        finally:
            conn.close()
        if response.status == 409:
            return "closed"
        if response.status != 200:
            return None
        return parse_setup_code(json.loads(raw))
    except (OSError, ValueError, http.client.HTTPException):
        return None


def health_view(body: dict | None) -> tuple[bool, str | None, str | None]:
    """(ok, install id, release id) from the server's /api/health body (`HealthResponse` + `identity_body` of the API); anything else is (False, None, None)."""
    if not isinstance(body, dict):
        return False, None, None
    ok = body.get("ok") is True
    install, release = body.get("installId"), body.get("releaseId")
    return ok, install if isinstance(install, str) else None, release if isinstance(release, str) else None


def _real_health(port: int) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
            data = json.loads(r.read())
            return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 - not answering is the answer
        return None


def _real_proc_holders(paths: list[Path]) -> list[int]:
    """pids of OUR OWN processes that have one of `paths` open (Linux: /proc/<pid>/fd)."""
    wanted = {os.path.realpath(p) for p in paths}
    found: list[int] = []
    me = os.getuid()
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            if os.stat(f"/proc/{entry}").st_uid != me:
                continue
            for fd in os.listdir(f"/proc/{entry}/fd"):
                try:
                    if os.path.realpath(os.readlink(f"/proc/{entry}/fd/{fd}")) in wanted:
                        found.append(int(entry))
                        break
                except OSError:
                    continue
        except OSError:
            continue
    return found


@dataclass
class Deps:
    """Everything that touches the system, replaceable in a test."""

    home: Path = field(default_factory=lambda: Path(os.environ.get("HOME", "")))
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    which: Callable[[str], str | None] = shutil.which
    stage: Callable[[Path, Path, str], None] = _real_stage
    health: Callable[[int], dict | None] = _real_health
    ports_ok: Callable[..., list[str]] = service_ports.ports_ok
    proc_holders: Callable[[list[Path]], list[int]] = _real_proc_holders
    uid: Callable[[], int] = os.getuid
    user: Callable[[], str] = getpass.getuser
    ask_password: Callable[[str], str] = getpass.getpass  # CL-491: `owner` asks at the terminal (never argv, never the environment)
    platform: str = sys.platform
    is_wsl: bool | None = None
    proc_version: Path = Path("/proc/version")
    wsl_conf: Path = Path("/etc/wsl.conf")
    distro: str | None = field(default_factory=lambda: os.environ.get("WSL_DISTRO_NAME"))
    idle_seen: Callable[[], bool] | None = None  # WSL status: is the keep-alive's idle process there (read-only, best effort)
    clients: Path = field(default_factory=lambda: Path(__file__).resolve().parent)
    out: Callable[[str], None] = field(default=lambda text: print(text, flush=True))
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], float] = time.time
    checkpoint: Callable[[str], None] = lambda name: None  # the power-cut test's seam: called at every step boundary of an update, its recovery and the restore
    take_lock: Callable[[Path, str, str], int] = _real_take_lock
    release_lock: Callable[[int], None] = _real_release_lock
    run_candidate: Callable[[Path, str, int, int | None], int] = _real_run_candidate
    fs: object = None  # service_fs.RealFs(home) unless a test brings its own (the update, its recovery and the restore touch files only through it)
    db: object = None  # RealDb() unless a test brings its own
    snapshot: Callable[..., tuple[str, int, str] | None] = _real_snapshot
    build: Callable[[Path, str, int | None], None] = _real_build
    tree_hash: Callable[[Path], str] = service_release.tree_hash
    ports_open: Callable[[int], list[int]] = _real_ports_open
    minisign: Callable[[], str | None] = _real_minisign
    download: Callable[..., None] = field(default=lambda fs, url, dest, max_bytes: _real_download(fs, url, dest, max_bytes))  # `update --latest`: (fs, url, dest, max bytes); a test brings its own
    ran_before: Callable[[Layout, Path], str | None] = _real_ran_before
    release_base: str = field(default_factory=lambda: os.environ.get("CREWHUB_RELEASE_BASE") or RELEASE_BASE)
    unit_state: Callable[..., str] | None = None
    unit_pid: Callable[..., int] | None = None  # CL-536: the pid of the service's own main process (0: none); the update waits for it to be gone after the stop
    pid_alive: Callable[[int], bool] = _real_pid_alive
    pid_identity: Callable[..., str | None] | None = None  # start time + command of a pid (None: unknown)
    monotonic: Callable[[], float] = time.monotonic  # the 30 s and 60 s waits are real deadlines on this clock, not counts of polls
    port_holder: Callable[[int], str | None] = _real_port_holder  # who still holds the port ("pid 123 (python3)"), to name it
    cwd: Callable[[], Path] = Path.cwd
    setup_code: Callable[[Path], tuple[str, str] | str | None] = _real_setup_code
    # the ONE place a setup code is written: the person's terminal (only ever called when stdin and stdout are a terminal); never `out`, a file or a log
    terminal: Callable[[str], None] = field(default=lambda text: (sys.stdout.write(text + "\n"), sys.stdout.flush()), repr=False)

    def __post_init__(self) -> None:
        if self.fs is None:
            self.fs = service_fs.RealFs(self.home)
        if self.db is None:
            self.db = RealDb()
        if self.unit_state is None:
            self.unit_state = lambda unit, deadline=None: systemctl(self, "is-active", unit, deadline=deadline).stdout.strip() or "unknown"
        if self.unit_pid is None:
            self.unit_pid = lambda unit, deadline=None: _real_unit_pid(self, unit, deadline)
        if self.pid_identity is None:
            self.pid_identity = lambda pid, deadline=None: _real_pid_identity(self, pid, deadline)
    isatty: Callable[[], bool] = lambda: sys.stdin.isatty() and sys.stdout.isatty()
    typed: Callable[[str], str] = input
    label_suffix: str = field(default_factory=lambda: os.environ.get("CREWHUB_LAB_SUFFIX", ""))  # CL-536 slice 7: a lab run's label suffix for every launchd agent (the lab's own HOME makes every path its own)


@dataclass
class Layout:
    home: Path
    names: Names = field(default_factory=lambda: Names(False))  # CL-536 slice 7: what the supervised things are called here (systemd unit names, or launchd plist file names)

    @property
    def xd(self) -> Path:
        return self.home / ".local" / "share" / "crewhub-loops"

    @property
    def xc(self) -> Path:
        return self.home / ".config" / "crewhub-loops"

    @property
    def xs(self) -> Path:
        return self.home / ".local" / "state" / "crewhub-loops"

    @property
    def units(self) -> Path:
        if self.names.darwin:
            return self.home / "Library" / "LaunchAgents"
        return self.home / ".config" / "systemd" / "user"

    @property
    def logs(self) -> Path:
        """macOS: where the launchd agents' stdout and stderr go (0700 folder; the server's own output already passed the launcher's scrubber)."""
        return self.xs / "logs"


def refuse_links(lay: Layout) -> None:
    """A symlinked root or ancestor (below HOME) is refused BEFORE anything is walked, changed or removed."""
    for path in (lay.xd, lay.xc, lay.xs, lay.units):
        walk = path
        while walk != lay.home and walk != walk.parent:
            if walk.is_symlink():
                raise Refused("a symbolic link stands in the way of this install's folders: remove it or install elsewhere")
            walk = walk.parent


def layout(deps: Deps) -> Layout:
    if not SAFE_PATH.fullmatch(str(deps.home)) or not str(deps.home).startswith("/"):
        raise Refused("HOME is not an absolute folder whose path can be written safely into systemd units (letters, digits and . _ / + @ : = , ~ - only)")
    lay = Layout(deps.home, names(deps))
    refuse_links(lay)
    return lay


def _tool(candidates: tuple[str, ...], what: str) -> str:
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    raise Refused(f"{what} was not found in its usual place")


# `launchctl print gui/<uid>/<label>` of a label launchd does not know exits 113 and prints "Could not find service ... in domain for ...". The launchctl(1) manual
# lists no exit codes: 113 is launchd's own "no such service" answer, the one the `show` branch below already reads as "not loaded" (CL-736). Any other
# nonzero answer is NOT "not loaded" (CL-763).
LAUNCHCTL_NO_SUCH_SERVICE = 113
MAC_UPDATE_PROBE_S = 3  # one launchctl print within the update's shared stop or reload budget
# CL-771 (the coordinator's narrow road): a stop or restart call that names the HOST-WATCH job (systemctl stop/restart, launchctl bootout of a stop) waits for its
# drain (CL-544: its unit's TimeoutStopSec and its plist's ExitTimeOut are 960 s, above the runner's 900 s deadline), so its limit is above that. Every other unit and
# call keeps 120 s (a disable, the install's rollback, the uninstall included).
STOP_CALL_S = 1020
STOP_VERBS = frozenset({"stop", "restart"})


def _call_limit(verb: str, units: Iterable[str], host_watch: str) -> int:
    """CL-771: the limit of one unit manager call: STOP_CALL_S for a stop or restart that names the host-watch job, else 120 s."""
    return STOP_CALL_S if verb in STOP_VERBS and host_watch in units else 120


def _launchctl(deps: Deps, *args: str, strict: bool = False, deadline: float | None = None) -> subprocess.CompletedProcess[str]:
    """CL-536 slice 7: the systemctl verbs the commands use, on macOS: `launchctl` against `gui/<uid>`. An identifier is a plist file name; its label is the name without `.plist`. `enable`/`start` bootstrap an agent that is not loaded
    (and kickstart one that is), `disable`/`stop` boot it out (an agent that is not loaded is already stopped), `is-active` and `is-failed` read `launchctl print`. Every argv goes through `deps.run`; nothing runs through a shell."""
    verb, rest = args[0], [a for a in args[1:] if not a.startswith("-")]
    tool, domain, lay = _tool(LAUNCHCTL, "launchctl"), f"gui/{deps.uid()}", layout_of(deps)

    def run(*argv: str, limit: int = 120) -> subprocess.CompletedProcess[str]:
        return deps.run([tool, *argv], capture_output=True, text=True, timeout=_probe_timeout(deps, tool, limit, deadline), check=False)

    def target(unit: str) -> str:
        return f"{domain}/{lay.names.label(unit)}"

    def printed(unit: str) -> subprocess.CompletedProcess[str]:
        if strict and deadline is not None:
            return run("print", target(unit), limit=MAC_UPDATE_PROBE_S)
        return run("print", target(unit))

    if verb == "show-environment":
        return run("print", domain)
    if verb == "daemon-reload":
        return subprocess.CompletedProcess(["launchctl"], 0, "", "")
    def not_ours(unit: str, shown: subprocess.CompletedProcess[str]) -> subprocess.CompletedProcess[str] | None:
        """CL-536 slice 7 (outside review r1): a LOADED agent is acted on (kickstart, bootout) only when `launchctl print` says its plist is exactly this install's own marked plist under this HOME; a label alone proves
        nothing (another HOME's lab run, or an agent somebody else made with the same name). Else a refusal: nothing is started or stopped. A missing `path` line is a refusal too."""
        found = re.search(r"^\s*path = (.+?)\s*$", shown.stdout, re.M)
        want = lay.units / unit
        if not want.is_symlink() and want.is_file() and service_jobs.own_plist(shown.stdout, want) and lay.names.ours(want.read_text()):  # the ONE shared check (realpath on both sides), and this program's own mark rule
            return None
        return subprocess.CompletedProcess(["launchctl"], 1, "", f"launchd already runs an agent called {lay.names.label(unit)} that is not this install's own marked plist under this HOME ({found.group(1) if found else 'no path reported'}): nothing was started or stopped")

    if verb in ("enable", "start"):
        for unit in rest:
            shown = printed(unit)
            if shown.returncode == 0:
                refusal = not_ours(unit, shown)
                if refusal is not None:
                    return refusal
                done = run("kickstart", target(unit))
            else:
                if strict and shown.returncode != LAUNCHCTL_NO_SUCH_SERVICE:
                    return subprocess.CompletedProcess(["launchctl"], 1, "", f"launchctl could not tell whether {lay.names.label(unit)} is loaded (exit {shown.returncode})")
                if strict and deadline is not None and not _unit_is_ours(lay, unit):
                    raise Refused(f"the agent file for {lay.names.label(unit)} changed before launchd could load it")
                if strict and unit == lay.names.server and _mac_owner(lay) is not None:
                    raise Refused("the database owner lock is still held: the service was not started")
                done = run("bootstrap", domain, str(lay.units / unit))
            if done.returncode != 0:
                return done
        return subprocess.CompletedProcess(["launchctl"], 0, "", "")
    if verb in ("disable", "stop"):
        for unit in rest:
            shown = printed(unit)
            if shown.returncode == 0:
                refusal = not_ours(unit, shown)
                if refusal is not None:
                    return refusal
                done = run("bootout", target(unit), limit=_call_limit(verb, (unit,), lay.names.jobs[0]))
                if done.returncode != 0:
                    return done
            elif strict and shown.returncode != LAUNCHCTL_NO_SUCH_SERVICE:  # only launchd's own "no such service" means "not loaded"
                return subprocess.CompletedProcess(["launchctl"], 1, "", f"launchctl could not tell whether {lay.names.label(unit)} is loaded (exit {shown.returncode}): nothing was stopped")
        return subprocess.CompletedProcess(["launchctl"], 0, "", "")
    if verb == "show":  # CL-736: `show <unit>` (the team probe's status line): the properties of the job table (`service_jobs`), one `Key=value` per line, as `systemctl show` prints them. launchctl exit 113 = "no such service": not loaded; any other failure: no answer (rc 1); a loaded agent that is not this install's: LoadState=foreign
        shown = printed(rest[-1])
        if shown.returncode == 113:
            return subprocess.CompletedProcess(["launchctl"], 0, "ActiveState=inactive\nLoadState=not-loaded\n", "")
        if shown.returncode != 0:
            return subprocess.CompletedProcess(["launchctl"], 1, "", shown.stderr)
        if not_ours(rest[-1], shown) is not None:
            return subprocess.CompletedProcess(["launchctl"], 0, "ActiveState=inactive\nLoadState=foreign\n", "")
        values = service_jobs.launchd_values(shown.stdout)
        return subprocess.CompletedProcess(["launchctl"], 0, "".join(f"{k}={v}\n" for k, v in values.items()), "")
    if verb == "main-pid":  # CL-536: the pid launchd shows for the agent ("pid = 123"), 0 when it is not running or is not this install's
        shown = printed(rest[0])
        text = shown.stdout if shown.returncode == 0 and not_ours(rest[0], shown) is None else ""
        if strict and not text and shown.returncode != LAUNCHCTL_NO_SUCH_SERVICE:
            raise Refused("launchd could not confirm the service's main process")
        found = re.search(r"^\s*pid = (\d+)\s*$", text, re.M)
        return subprocess.CompletedProcess(["launchctl"], 0, f"{found.group(1) if found else 0}\n", "")
    if verb in ("is-active", "is-failed"):
        shown = printed(rest[0])
        text = shown.stdout if shown.returncode == 0 and not_ours(rest[0], shown) is None else ""  # an agent that is not ours is not this install's: it reads as not running
        running = bool(re.search(r"^\s*state = running\s*$", text, re.M))
        last = re.search(r"^\s*last exit (?:code|status) = (\d+)", text, re.M)
        if verb == "is-active":
            return subprocess.CompletedProcess(["launchctl"], 0 if running else 3, "active\n" if running else "inactive\n", "")
        failed = not running and last is not None and int(last.group(1)) != 0
        return subprocess.CompletedProcess(["launchctl"], 0 if failed else 1, "failed\n" if failed else ("active\n" if running else "inactive\n"), "")
    raise Refused(f"internal: no launchctl form of `{verb}`")


def layout_of(deps: Deps) -> Layout:
    return Layout(deps.home, names(deps))


def systemctl(deps: Deps, *args: str, strict: bool = False, deadline: float | None = None) -> subprocess.CompletedProcess[str]:
    """With `strict`, count a Mac agent as absent only on launchd's own not-found answer. Linux has no query step."""
    if deps.platform == "darwin":
        return _launchctl(deps, *args, strict=strict, deadline=deadline)
    tool = _tool(SYSTEMCTL, "systemctl")
    limit = _call_limit(args[0], args[1:], names(deps).jobs[0])
    return deps.run([tool, "--user", *args], capture_output=True, text=True, timeout=_probe_timeout(deps, tool, limit, deadline), check=False)


def _stop_started(deps: Deps, n: Names) -> int:
    """The install's rollback stop: every unit it enabled, and on Linux the two services its timers start (CL-763: `disable --now` of a timer does not stop a
    job that already fired, and that job runs from the program tree the rollback deletes). 0 only when every call succeeded."""
    code = systemctl(deps, "disable", "--now", *n.enable, strict=True).returncode
    if code == 0 and not n.darwin:  # on macOS the backup and the team probe are agents of their own, already in `n.enable`
        code = systemctl(deps, "stop", n.backup_job, n.probe).returncode
    return code


def install_folders(lay: Layout, n: Names) -> tuple[Path, ...]:
    """The folders an install makes (or finds and keeps), in the order it makes them."""
    return (lay.xd, lay.xd / "bin", lay.xd / "releases", lay.xc, lay.xc / "secrets", lay.xs, lay.xs / "state", lay.xs / "uploads", lay.xs / "backup", lay.xs / "run", *([lay.logs] if n.darwin else []))


Reading = dict[Path, tuple[str, tuple[str, ...]]]  # path -> ("absent" | "folder" | "present" | "not a folder" | "unreadable (<why>)", the sorted names of a folder's direct entries)


def read_machine(folders: tuple[Path, ...], singles: list[Path]) -> Reading:
    """CL-763: what is on the disk, read and never inferred: for each folder whether it exists and the sorted names of its direct entries, for each single file
    whether it exists. A path that cannot be read is "unreadable", never "absent"."""
    seen: Reading = {}
    for path in [*folders, *singles]:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            seen[path] = ("absent", ())
            continue
        except OSError as exc:
            seen[path] = (f"unreadable ({exc.strerror})", ())
            continue
        if path not in folders:
            seen[path] = ("present", ())
        elif not stat.S_ISDIR(info.st_mode):
            seen[path] = ("not a folder", ())
        else:
            try:
                seen[path] = ("folder", tuple(sorted(os.listdir(path))))
            except OSError as exc:
                seen[path] = (f"unreadable ({exc.strerror})", ())
    return seen


def _kind_of(lay: Layout, n: Names, wrapper: Path, path: Path) -> str:
    """What a path IS, in words (CL-763): the person reads the kind, not only the path."""
    if path == wrapper:
        return "the `crewhub` command"
    if path.parent == lay.units:
        return "a launchd agent file" if n.darwin else "a unit file"
    for root, words in ((lay.xc / "secrets", "keys"), (lay.xs / "run", "the server's run files"), (lay.xs, "the server's data"), (lay.xc, "the settings"), (lay.xd, "the program")):
        if path == root or root in path.parents:
            return words
    return "the logs" if n.darwin and path == lay.logs else "a file of this install"


def reading_folders(lay: Layout, n: Names, wrapper: Path) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """CL-763: (the install's own folders, the other folders it can create): the units folder, the wrapper's folder, and every parent of them all up to HOME."""
    own = install_folders(lay, n)
    other: list[Path] = []
    for folder in (*own, lay.units, wrapper.parent):
        for path in (folder, *folder.parents):
            if path == lay.home or lay.home not in path.parents:
                break
            if path not in own and path not in other:
                other.append(path)
    return own, tuple(sorted(other, key=lambda p: len(p.parts)))


def account(lay: Layout, n: Names, wrapper: Path, before: Reading, after: Reading, changed: list[Path], other: tuple[Path, ...]) -> list[tuple[str, bool]]:
    """CL-763: the listing, read by name and claiming nothing more: EVERY path of the install's own folders and single files that is present, by kind, marked new or
    there before (with what changed in its names); what was there before and is gone; what cannot be read now; what this install changed and could not put back
    (any file, link or folder mode). The OTHER folders it can create (parents, the units and wrapper folders) are listed when their reading changed.
    Each line comes with True when it is not as before (new, gone, changed, unreadable)."""
    lines = []
    for path, now in after.items():
        then = before.get(path, ("unknown", ()))
        kind = ("the units folder" if path == lay.units else "the `crewhub` command's folder" if path == wrapper.parent else "a parent folder") if path in other else _kind_of(lay, n, wrapper, path)
        if path in other and then == now and path not in changed:
            continue
        if now[0].startswith("unreadable"):
            mark = f"could not be read now: {now[0].removeprefix('unreadable (').removesuffix(')')}"
        elif path in changed:
            mark = "there before; this install changed it and could not put it back"
        elif now[0] == "absent":
            if then[0] in ("absent", "unknown"):
                continue
            mark = "it was there before and is gone"
        elif then[0] == "absent" and now[0] == "folder":
            unlisted = sum(1 for name in now[1] if path / name not in after)  # CL-763: entries this listing does not name (the server's files, another program's)
            mark = f"new, {len(now[1])} {'entry' if len(now[1]) == 1 else 'entries'}" + (f", {unlisted} not listed here" if unlisted else "")
        elif then[0] == "absent":
            mark = "new"
        elif then[0] == "unknown":
            mark = "present; not read before this install"
        elif then[0] == "folder" and now[0] == "folder":
            new, gone = len(set(now[1]) - set(then[1])), len(set(then[1]) - set(now[1]))
            parts = [f"{new} new {'entry' if new == 1 else 'entries'}"] if new else []
            parts += [f"{gone} {'entry' if gone == 1 else 'entries'} that {'was' if gone == 1 else 'were'} there before gone"] if gone else []
            mark = "there before" + (f"; {', '.join(parts)}" if parts else "")
        elif then[0] == now[0]:
            mark = "there before"
        else:
            mark = f"before: {then[0]}; now: {now[0]}"
        lines.append((f"  {kind}: {path} ({mark})", mark not in ("there before", "present; not read before this install")))
    lines += [(f"  {_kind_of(lay, n, wrapper, path)}: {path} (there before; this install changed it and could not put it back)", True) for path in changed if path not in after]
    return lines


def frame(lay: Layout, n: Names, wrapper: Path, before: Reading, after: Reading, changed: list[Path], other: tuple[Path, ...], *, linger: str, asked: bool, stop: str = "") -> list[str]:
    """CL-763: the lines every failure road prints after the first change to the machine, below the failure's own line: the listing, then what the listing
    cannot see (lingering; services that were asked to start). It lists; it claims nothing about contents. `stop` (the left-in-place road) comes before any
    word about removing."""
    listed = account(lay, n, wrapper, before, after, changed, other)
    lines = ["what is on this machine now, read by name (the folders' direct entries, whether each file exists; contents are not read), against before this install began:", *(line for line, _ in listed)]
    if stop:
        lines.append(stop)
    if any(notable for _, notable in listed):  # CL-763: ONE line, no condition: what uninstall does with whatever record is here, never whose it is; no advice to remove what was there before
        lines.append(
            "`crewhub service uninstall` shows what a record on this machine lets it remove, or refuses (a dry run unless you type the install id at a terminal; it keeps the data and the key unless you add --purge-data, and even then it leaves the uploads and the backups);"
            " what is marked new appeared during this install: a file marked new can be removed, a folder marked new only when it is empty"
            + (" (boot an agent out with `launchctl bootout gui/<uid>/<label>` before you remove its file)" if n.darwin else " (after you remove a unit file, run `systemctl --user daemon-reload`)")
            + "; everything marked as there before was on this machine before this install: leave it"
        )
    else:
        lines.append(f"the reading by name shows nothing new: it read {len(after)} paths: this install's folders and their parents, the units folder, its unit files and the `crewhub` command; the cache of uv (the dependency tool) under {lay.home / '.cache'} is not read")
    if linger:
        lines.append(linger)
    if asked:
        there = [str(path) for path, (state, _e) in before.items() if state == "folder" and (path == lay.xs or lay.xs in path.parents or (n.darwin and path == lay.logs))]
        lines.append(
            "services of this install were asked to start and may have run for a moment; they may have written into what was already there under the state tree: "
            + (", ".join(there) if there else "none of its folders was there before")
        )
    return lines


def did_not_answer(exc: subprocess.TimeoutExpired) -> str:
    """CL-763: a timed-out call said plainly: the program's NAME (never its folder) and the limit, not an exception's name."""
    cmd = exc.cmd if isinstance(exc.cmd, (list, tuple)) else [exc.cmd]
    return f"`{Path(str(cmd[0])).name}` did not answer within {int(exc.timeout)} seconds"


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _manifest(lay: Layout) -> dict | None:
    return _read_json(lay.xc / "service.json")


def _wsl(deps: Deps) -> bool:
    if deps.is_wsl is not None:
        return deps.is_wsl
    try:
        return "microsoft" in deps.proc_version.read_text().lower()
    except OSError:
        return False


def _wsl_systemd_conf(deps: Deps) -> bool:
    """`/etc/wsl.conf` has `[boot]` with `systemd=true` (read, never written)."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(deps.wsl_conf.read_text())
        return parser.get("boot", "systemd", fallback="").strip().lower() in ("true", "yes", "1", "on")
    except (OSError, configparser.Error, ValueError):
        return False


def _real_idle_seen() -> bool:
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                argv = tuple(part.decode("utf-8", "replace") for part in (entry / "cmdline").read_bytes().split(b"\0") if part)
            except OSError:
                continue
            if argv == WSL_IDLE:
                return True
    return False


def keepalive_xml(source: Path, distro: str) -> bytes | None:
    """The task file of the release with the distro put in, as UTF-16 with a BOM (what schtasks reads), or None when the release has none."""
    try:
        text = (source / "infra" / "windows" / "crewhub-wsl-keepalive.xml").read_text()
    except OSError:
        return None
    return text.replace("__WSL_DISTRO__", distro).encode("utf-16")


def keepalive_lines(distro: str, xml: Path) -> list[str]:
    """What the person runs in Windows (PowerShell or cmd): the install itself never runs a Windows command."""
    unc = "\\\\wsl.localhost\\" + distro + str(xml).replace("/", "\\")
    return [
        "On WSL the service only runs while the distro runs, and nothing starts before you log on to Windows. To keep the distro up from your logon, run in Windows:",
        f'    schtasks /Create /TN "{WSL_KEEPALIVE_TASK}" /XML "{unc}"',
        f'    schtasks /Run /TN "{WSL_KEEPALIVE_TASK}"',
        f'To stop it: schtasks /End /TN "{WSL_KEEPALIVE_TASK}", then wsl --terminate {distro}',
    ]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# -------------------------------------------------------------------------------------------------------------------------- file helpers
def _write_new(path: Path, data: bytes, mode: int) -> None:
    """Exclusive create (O_EXCL | O_NOFOLLOW): it fails with FileExistsError if ANYTHING is there, a dangling link included."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _write_replace(path: Path, data: bytes, mode: int) -> None:
    """Write beside it under a name nobody had (exclusive), then replace; the temporary file, which this call made, is removed on a failure."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        _write_new(tmp, data, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Undo:
    """Everything an install changes goes through here, so a failure can put it back: a file that was there is restored from a copy kept in memory, a file,
    link or folder this run made is removed (through `service_fs`: no link followed). A step is registered ONLY AFTER this run's own create of the path
    succeeded, and "is something there" is `lexists`: a pre-existing file, folder or link (a dangling one too) is never registered, never touched."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.steps: list[tuple[str, Path, bytes | str | None, int]] = []

    def create(self, path: Path, data: bytes, mode: int) -> None:
        """A file that must not exist yet: exclusive create, then registered. Anything already there makes this fail (FileExistsError) and stays."""
        _write_new(path, data, mode)
        self.steps.append(("file", path, None, 0))

    def write(self, path: Path, data: bytes, mode: int) -> None:
        """A file this install owns and may rewrite (a unit, a launcher file, the manifest, the inventory, the wrapper). A plain file already there is
        replaced and RESTORED on a rollback; a link or folder in the way is refused."""
        previous = None
        if os.path.lexists(path):
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode):
                raise Refused(f"{path.name} exists and is not a plain file (a link or a folder is in the way): move it away")  # CL-763: the same check runs before the first change (`_in_the_way`); here only a race reaches it
            previous = (path.read_bytes(), info.st_mode & 0o777)
        _write_replace(path, data, mode)
        self.steps.append(("file", path, previous[0] if previous else None, previous[1] if previous else 0))

    def mkdir(self, path: Path, *, private: bool = True) -> bool:
        """The folder exists afterwards; True if THIS run made it (and so registered it). `private`: the folder itself gets 0700; False (a shared place of the
        home: the units folder, the wrapper's folder) gives it the process default, as main's `mkdir(parents=True)` did."""
        if os.path.lexists(path):
            if path.is_symlink() or not path.is_dir():
                raise Refused(f"{path.name} exists and is not a real folder (a link or a file is in the way): move it away")  # CL-763: checked before the first change too; here only a race
            return False
        missing = [path]
        while not os.path.lexists(missing[-1].parent):
            missing.append(missing[-1].parent)
        for folder in reversed(missing):  # CL-763: EVERY folder this run creates is registered (a parent too, in its default mode as before), so the rollback removes it when empty
            folder.mkdir(mode=0o700) if folder == path and private else folder.mkdir()
            self.steps.append(("dir", folder, None, 0))
        return True

    def chmod(self, path: Path, mode: int) -> None:
        """CL-763: a folder that was there before gets `mode`; its old mode is put back by the rollback."""
        old = stat.S_IMODE(os.lstat(path).st_mode)
        os.chmod(path, mode)
        self.steps.append(("mode", path, None, old))

    def make_tree(self, path: Path) -> None:
        """A folder that must not exist (a release): created exclusively here, THEN registered, then filled."""
        path.mkdir(mode=0o700)
        self.steps.append(("tree", path, None, 0))

    def link(self, path: Path, target: str) -> None:
        previous = None
        if os.path.lexists(path):
            if not path.is_symlink():
                raise Refused(f"{path.name} exists and is not a link: move it away")  # CL-763: checked before the first change too; here only a race
            previous = os.readlink(path)
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        os.symlink(target, tmp)
        try:
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise
        self.steps.append(("link", path, previous, 0))

    def rollback(self) -> list[Path]:
        """Put back what this run changed. Every removal goes through `service_fs` (descriptors, no link followed); a failure of one step leaves the rest to run.
        CL-763: returns every path that was there before and could NOT be put back (a file, a link, a folder's mode: the restore raised); the removals are reported by the disk reading."""
        not_restored: list[Path] = []
        for kind, path, previous, mode in reversed(self.steps):
            try:
                if kind == "file":
                    if previous is None:
                        service_fs.unlink_hashed(self.home, path, None)
                    else:
                        _write_replace(path, previous, mode)  # type: ignore[arg-type]
                elif kind == "link":
                    if previous is None:
                        service_fs.unlink_link(self.home, path, "")
                    else:
                        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
                        os.symlink(previous, tmp)
                        os.replace(tmp, path)
                elif kind == "tree":
                    service_fs.rmtree_at(self.home, path)
                elif kind == "dir":
                    service_fs.rmdir_if_empty(self.home, path)
                elif kind == "mode":
                    os.chmod(path, mode)
            except (OSError, service_fs.UnsafePath):
                if kind == "mode" or (kind in ("file", "link") and previous is not None):
                    not_restored.append(path)
        return not_restored


# ----------------------------------------------------------------------------------------------------------------------------- inventory
def _inv_file(inv: dict, path: Path) -> None:
    """Record `path` with its current hash (immutable files only)."""
    inv["files"] = [f for f in inv["files"] if f["path"] != str(path)] + [{"path": str(path), "sha256": _sha(path)}]


def _write_manifest(lay: Layout, manifest: dict) -> None:
    """Rewrite the manifest (the inventory's hash in it is kept: the inventory does not change with it)."""
    _write_replace(lay.xc / "service.json", json.dumps(manifest).encode(), 0o600)


def _units_text(source: Path, lay: Layout, port: int, read: Callable[[Path], str] | None = None) -> dict[str, str]:
    """The unit files of the release at `source`, with this install's paths put in. `read` reads a file (the update reads through its filesystem seam)."""
    n = lay.names
    folder = source / "infra" / "service" / ("launchd" if n.darwin else "")
    read = read or (lambda path: path.read_text())
    values = {"@XD@": str(lay.xd), "@XC@": str(lay.xc), "@XS@": str(lay.xs), "@HOME@": str(lay.home), "@PORT@": str(port), "@LOGS@": str(lay.logs), "@SUFFIX@": lay.names.suffix}
    out = {}
    for name in n.units:
        try:
            text = read(folder / n.template(name))
        except OSError:
            raise Refused(f"the release has no {'agent' if n.darwin else 'unit'} file {n.template(name)}") from None
        if n.darwin:
            text = text.replace("@LABEL@", n.label(name))
        for token, value in values.items():
            text = text.replace(token, value)
        if re.search(r"@[A-Z]+@", text) or not n.ours(text):
            raise Refused(f"the unit file {name} of the release is not in the expected form")
        if n.darwin:  # a rendered launch agent must parse as a property list with exactly its own label before anything is written
            try:
                parsed = plistlib.loads(text.encode())
            except Exception:  # noqa: BLE001 - any parse failure is a refusal
                raise Refused(f"the launch agent {name} would not be a valid property list: nothing was written") from None
            if not isinstance(parsed, dict) or parsed.get("Label") != n.label(name):
                raise Refused(f"the launch agent {name} would not carry its own label: nothing was written")
        out[name] = text
    return out


def _our_units(lay: Layout, say: Callable[[str], None] | None = None) -> list[str]:
    """The unit files in the user's systemd folder that THIS program wrote (marked): the only ones it ever starts, stops, disables or removes.
    Never raises for a file: one that cannot be read, or not decoded as text (CL-776, Sol r1 on #1703: a damaged unit file must not stop `start` or `stop`
    before anything is done), is not ours; `say` names each such file once."""
    ours = []
    for name in lay.names.units:
        path = lay.units / name
        try:
            if path.is_file() and not path.is_symlink() and lay.names.ours(path.read_text()):
                ours.append(name)
        except OSError:
            continue
        except ValueError:  # UnicodeDecodeError: not a file this program wrote
            if say is not None:
                say(f"the {'launchd agent' if lay.names.darwin else 'unit'} file {name} cannot be read as text: it is not this install's, so it is left alone")
    return ours


# --------------------------------------------------------------------------------------------------------------------------------- install
def _refuse_what_is_in_the_way(lay: Layout, keepalive: bool) -> None:
    """CL-763: every "something is in the way" refusal of the writes, made BEFORE the first change to the machine (lingering, a mode, a folder), in main's own
    words and in the order the writes meet them, so their "nothing was touched" is true. `keepalive`: the WSL task file is checked exactly when the install
    writes it. The writes keep the same checks for a race, without those words."""
    n = lay.names

    def plain(path: Path, words: str) -> None:
        if os.path.lexists(path) and not stat.S_ISREG(os.lstat(path).st_mode):
            raise Refused(words)

    for folder in install_folders(lay, n):
        if os.path.lexists(folder) and (folder.is_symlink() or not folder.is_dir()):
            raise Refused(f"{folder.name} exists and is not a real folder (a link or a file is in the way): move it away, nothing was touched")
    in_the_way = "{} exists and is not a plain file (a link or a folder is in the way): move it away, nothing was touched"
    for _src, dest, _mode in BIN_FILES:
        plain(lay.xd / "bin" / dest, in_the_way.format(dest))
    plain(lay.xc / "secrets" / "plugin-secrets.key", "plugin-secrets.key exists and is not a plain file (a link is in the way): move it away, nothing was touched")
    current = lay.xd / "current"
    if os.path.lexists(current) and not current.is_symlink():
        raise Refused(f"{current.name} exists and is not a link: move it away, nothing was touched")
    plain(lay.xs / "state" / MARKER_NAME, "the owner-lock marker exists and is not a plain file (a link is in the way): move it away, nothing was touched")
    for path in [lay.units / name for name in n.units] + ([lay.xc / WSL_KEEPALIVE_XML] if keepalive else []) + [lay.xc / INVENTORY, lay.xc / "service.json"]:
        plain(path, in_the_way.format(path.name))


def left_by_a_removal(state: Path, uid: int) -> bool:
    """CL-962: the state folder holds exactly one thing, the empty plain file that a removal with the data leaves (`service_remove.REMOVED`): no database, nothing hidden, no
    link, no second name of a file. Then this install counts the folder as its own, so that a later removal with the data, after the typed install id, takes the database."""
    import service_remove

    try:
        info, mark = os.lstat(state), os.lstat(state / service_remove.REMOVED)
        alone = os.listdir(state) == [service_remove.REMOVED]
    except OSError:
        return False
    return alone and stat.S_ISDIR(info.st_mode) and info.st_uid == uid and stat.S_ISREG(mark.st_mode) and (mark.st_size, mark.st_nlink, mark.st_uid) == (0, 1, uid)


def cmd_install(deps: Deps, args: argparse.Namespace) -> int:
    if not (deps.platform.startswith("linux") or deps.platform == "darwin"):
        raise Refused("the service commands are for Linux (and WSL with systemd) and macOS: native Windows comes with its own slice")
    if deps.uid() == 0:
        raise Refused("do not install as root: the service is a user service")
    lay = layout(deps)
    n = lay.names
    on_wsl = not n.darwin and _wsl(deps)
    if on_wsl and not _wsl_systemd_conf(deps):
        raise Refused(WSL_NO_SYSTEMD)  # before anything is read or written: no half lifecycle
    probe = systemctl(deps, "show-environment")
    if probe.returncode != 0:
        if n.darwin:
            raise Refused("there is no launchd session for this user here (`launchctl print gui/<uid>` fails): log in to the Mac's desktop as this user (a launch agent needs it) and try again")
        raise Refused(WSL_NO_SYSTEMD if on_wsl else "there is no systemd user manager here: log in with a normal session (or enable lingering) and try again")
    existing = _manifest(lay)
    if existing is not None and (lay.xd / "releases").is_dir() and any((lay.xd / "releases").iterdir()):
        raise Refused("crewhub is already installed here: start it, or look at it, with one of these:\n    crewhub service start\n    crewhub service status")
    source = Path(args.release_dir) if args.release_dir else deps.clients.parent
    try:
        version, commit = service_release.read_release_file(source)
    except service_release.ReleaseRefused as exc:
        raise Refused(f"{exc}: run install from an extracted, verified release") from None
    rid = f"{version}+{commit}"
    if not (source / "WEB-BUILT").is_file():
        raise Refused("this release does not carry the built web (no WEB-BUILT): it cannot be installed as a service")
    try:
        pubkey = source.joinpath(*PUBKEY_MEMBER).read_text().strip()
    except OSError:
        pubkey = ""
    if not service_extract.PUBKEY_RE.fullmatch(pubkey):
        raise Refused("this release carries no signing/minisign.pub: the key an update is verified with is pinned from it at install")
    port = args.port if args.port is not None else (existing or {}).get("port", service_ports.DEFAULT_MAIN)
    problems = deps.ports_ok(port, bind="both")
    if problems:
        raise Refused(problems[0])
    units = _units_text(source, lay, port)  # also proves the paths are safe to write and the templates complete
    uv = deps.which("uv")
    if uv is None:
        raise Refused("uv is needed to make the release's environment: install it (https://docs.astral.sh/uv/) and try again")
    wrapper = lay.home / ".local" / "bin" / "crewhub"
    singles = [wrapper, *(lay.units / name for name in n.units)]
    own, other = reading_folders(lay, n, wrapper)
    before = read_machine((*own, *other), singles)  # CL-763: the machine as it was, read before the first change (lingering included); the failure roads list against it
    for path, (state, _entries) in before.items():
        if state.startswith("unreadable"):
            raise Refused(f"the install cannot read {path} {state.removeprefix('unreadable ')}: nothing was touched")
    for name in units:
        path = lay.units / name
        if path.exists() and not (path.is_file() and n.ours(path.read_text())):
            raise Refused(f"a {'launchd agent' if n.darwin else 'unit'} file {name} that this install did not write is in the way: remove or move it" + (" (a retired Mac Docker install may have left this launchd agent behind)" if n.darwin else ""))

    release_check = lay.xd / "releases" / version
    if os.path.lexists(release_check):
        raise Refused(f"a release folder {version} is already in {lay.xd / 'releases'} and this install did not make it: move it away, nothing was touched")
    _refuse_what_is_in_the_way(lay, on_wsl and bool(deps.distro) and bool(DISTRO_RE.fullmatch(deps.distro or "")) and keepalive_xml(source, deps.distro or "") is not None)  # CL-763: main's "nothing was touched" refusals, now before the first change, in their own words
    user = deps.user()
    shown = None if n.darwin else deps.run([_tool(LOGINCTL, "loginctl"), "show-user", user, "-p", "Linger", "--value"], capture_output=True, text=True, timeout=30, check=False)
    turned_on = False
    if shown is not None and shown.stdout.strip() != "yes":  # macOS has no lingering: a launch agent runs from the user's login on
        deps.out("crewhub is going to turn on lingering for your account (loginctl enable-linger), so the service keeps running when you log out.")
        done = deps.run([_tool(LOGINCTL, "loginctl"), "enable-linger", user], capture_output=True, text=True, timeout=60, check=False)
        if done.returncode != 0:
            raise Refused("lingering could not be turned on for your account; ask an administrator to run `loginctl enable-linger " + user + "`, then try again. Nothing was installed")
        turned_on = True
    undo = Undo(lay.home)
    started = asked = False
    keepalive: list[str] = []
    inv: dict = {"files": []}
    try:
        made_dirs: list[str] = []
        for folder in install_folders(lay, n):
            if undo.mkdir(folder):
                made_dirs.append(str(folder))
            elif folder.stat().st_uid == deps.uid():
                undo.chmod(folder, 0o700)  # CL-763: the old mode is put back by the rollback
                if folder == lay.xs / "state" and left_by_a_removal(folder, deps.uid()):
                    made_dirs.append(str(folder))  # named in the inventory only: a rollback of this install leaves the folder
        inv = {"v": 1, "install_id": "", "dirs": made_dirs, "releases": {}, "files": []}
        release = lay.xd / "releases" / version
        undo.make_tree(release)  # an exclusive create, and only then registered: whatever is in it after the staging is this run's
        deps.stage(source, release, uv)
        inv["releases"][version] = service_release.tree_hash(release)
        try:  # CL-548: the environment hash uninstall checks the release by (the build wrote it moments ago)
            inv["venvs"] = {version: json.loads((release / ".venv-ok").read_text())["venv_sha256"]}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        for src_name, dest_name, mode in BIN_FILES:
            dest = lay.xd / "bin" / dest_name
            undo.write(dest, (deps.clients / src_name).read_bytes(), mode)
            _inv_file(inv, dest)
        key = lay.xc / "secrets" / "plugin-secrets.key"
        if not os.path.lexists(key):
            undo.create(key, secrets.token_bytes(32), 0o400)
            _inv_file(inv, key)
        elif not stat.S_ISREG(os.lstat(key).st_mode):
            raise Refused("plugin-secrets.key exists and is not a plain file (a link is in the way): move it away")  # CL-763: checked before the first change too; here only a race
        install_id = (existing or {}).get("install_id") or secrets.token_hex(10)
        inv["install_id"] = install_id
        manifest = {
            "v": 1, "install_id": install_id, "port": port, "release": rid, "pubkey": pubkey,
            "uploads_backup": args.uploads_backup == "on" if args.uploads_backup else bool((existing or {}).get("uploads_backup")),
            **({"label_suffix": n.suffix} if n.darwin and n.suffix else {}),
        }  # fmt: skip
        undo.link(lay.xd / "current", f"releases/{version}")
        db_present = any((lay.xs / "state" / n).exists() for n in ("crewhub.db", "crewhub.db-journal", "crewhub.db-wal", "crewhub.db-shm"))
        marker = lay.xs / "state" / MARKER_NAME
        if os.path.lexists(marker) and not stat.S_ISREG(os.lstat(marker).st_mode):
            raise Refused("the owner-lock marker exists and is not a plain file (a link is in the way): move it away")  # CL-763: checked before the first change too; here only a race
        if not db_present and not os.path.lexists(marker):
            undo.create(marker, b"1\n", 0o600)  # the INSTALLER writes a fresh state folder's marker; the launcher never does
            inv["marker"] = str(marker)
        if str(lay.xs / "state") in made_dirs:  # CL-548: a state folder THIS install made: the database files the running service makes in it are named, so a purge can delete them (by name, type and identity: they change)
            inv["data"] = [f"state/{name}" for name in ("crewhub.db", "crewhub.db-journal", "crewhub.db-wal", "crewhub.db-shm")]
        if not os.path.lexists(lay.units):
            undo.mkdir(lay.units, private=False)  # CL-763: registered, with its parents, so the rollback removes what it made; main's mode
        for name, text in units.items():
            undo.write(lay.units / name, text.encode(), 0o644)
            _inv_file(inv, lay.units / name)
        note = ""
        body = wrapper_body(lay.xd, lay.xs, lay.xc)
        mine = not os.path.lexists(wrapper) or (
            not wrapper.is_symlink() and wrapper.is_file() and wrapper_is_ours(lay.xd, lay.xs, lay.xc, wrapper.read_text(errors="replace"))
        )
        if mine:  # absent, or byte for byte one of this install's own bodies: nothing else is ever replaced
            if not os.path.lexists(wrapper.parent):
                undo.mkdir(wrapper.parent, private=False)
            undo.write(wrapper, body.encode(), 0o755)
            _inv_file(inv, wrapper)
        else:
            note = f" ({wrapper_left_alone(lay.xd)})"
        if on_wsl and deps.distro and DISTRO_RE.fullmatch(deps.distro):
            task = keepalive_xml(source, deps.distro)
            if task is not None:
                undo.write(lay.xc / WSL_KEEPALIVE_XML, task, 0o600)
                _inv_file(inv, lay.xc / WSL_KEEPALIVE_XML)
                keepalive = keepalive_lines(deps.distro, lay.xc / WSL_KEEPALIVE_XML)
        inv_bytes = json.dumps(inv, indent=1).encode()
        undo.write(lay.xc / INVENTORY, inv_bytes, 0o600)
        manifest["inventory_sha256"] = hashlib.sha256(inv_bytes).hexdigest()
        undo.write(lay.xc / "service.json", json.dumps(manifest).encode(), 0o600)
        waits = deps.ran_before(lay, release)  # CL-962: before the start, which itself refuses then
        for call in (["daemon-reload"], ["enable", "--now", *n.enable]):
            started = started or call[0] == "enable"
            try:
                done = systemctl(deps, *call)
            except subprocess.TimeoutExpired:
                asked = asked or call[0] == "enable"  # CL-763: the call ran and did not answer in time: the services were asked to start
                raise
            asked = asked or call[0] == "enable"
            if done.returncode != 0:
                raise Refused(f"systemctl --user {call[0]} failed: {(done.stderr or '').strip().splitlines()[-1:] or ['no message']}")
    except (Refused, OSError, service_release.ReleaseRefused, subprocess.TimeoutExpired) as exc:  # CL-763: a call that passes its limit rolls back like a refusal
        reason = did_not_answer(exc) if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
        everything = [*singles, *(p for p in (Path(f["path"]) for f in inv["files"]) if p not in singles and p.parent not in own)]  # the inventory's files outside the listed folders, if any

        def read_now() -> Reading:
            return read_machine((*own, *other), everything)

        def lingering() -> str:
            if shown is None:
                return ""
            if not turned_on:
                return "lingering for your account: it was on before this install"
            try:
                now = deps.run([_tool(LOGINCTL, "loginctl"), "show-user", user, "-p", "Linger", "--value"], capture_output=True, text=True, timeout=30, check=False).stdout.strip()
            except (Refused, OSError, subprocess.TimeoutExpired):
                now = ""
            return "lingering for your account: turned on by this install; " + {"yes": "still on", "no": "now off"}.get(now, "whether it is still on could not be read")

        reload_unconfirmed = False
        if started:  # `enable --now` may have started some of them before it failed: the shutdown is proved (units stopped, owner lock taken), or nothing is deleted
            try:
                lock = service_fs.prove_shutdown(lambda: _stop_started(deps, n), lay.xs / "state" / LOCK_NAME)
            except (RuntimeError, Refused, subprocess.TimeoutExpired, OSError) as stuck:  # CL-763: what the stop call itself can raise is the rollback's own failure too
                said = did_not_answer(stuck) if isinstance(stuck, subprocess.TimeoutExpired) else f"the unit manager could not be run ({stuck.strerror or type(stuck).__name__})" if isinstance(stuck, OSError) else str(stuck)
                stop = "stop them with `launchctl bootout gui/<uid>/<label>` on those agents" if n.darwin else "stop it with `systemctl --user disable --now` on those units"
                raise Refused(
                    "\n".join([
                        f"the install failed ({reason}) and {said}: nothing was deleted. Left in place and possibly running:",
                        *frame(lay, n, wrapper, before, read_now(), [], other, linger=lingering(), asked=asked, stop=stop),  # CL-763: the stop comes before any word about removing
                    ])
                ) from None
            changed = undo.rollback()
            if lock is not None:
                os.close(lock)
            try:  # CL-763: an answer that is not a plain yes is said, not swallowed: the units' files are gone but the unit manager may still list them
                reload_unconfirmed = systemctl(deps, "daemon-reload").returncode != 0
            except (Refused, OSError, subprocess.TimeoutExpired):  # the tool not found, not runnable, or past its limit; a programming error still crashes
                reload_unconfirmed = True
        else:
            changed = undo.rollback()
        # CL-763: the failure's own line, then the frame: it LISTS what is on the machine after the last removal, read by name; it claims nothing more
        first = str(exc) if isinstance(exc, Refused) else f"the install stopped: {reason}" if isinstance(exc, subprocess.TimeoutExpired) else f"the install stopped ({type(exc).__name__})"
        lines = [first, *frame(lay, n, wrapper, before, read_now(), changed, other, linger=lingering(), asked=asked)]
        if reload_unconfirmed:
            lines.append("the unit manager did not confirm its reload: run `systemctl --user daemon-reload`")
        raise Refused("\n".join(lines)) from None
    if waits:
        deps.out(f"crewhub is installed, but it does not start yet.{note}")
        deps.out(waits)
        return EXIT_REFUSED
    # launchctl bootstrap accepts a job before its server is ready. Keep the installation
    # available for diagnosis if the server never confirms this install and release.
    if n.darwin and not _wait_for_service(deps, manifest):
        command = "crewhub" if mine else f"{lay.xd}/current/.venv/bin/python {lay.xd}/current/clients/crewhub.py"
        deps.out("crewhub is installed, but the service does not answer with this install's id and release yet.")
        deps.out(f"The installation and data are still in place.{note}")
        deps.out("Check the service and its logs:")
        _lines(deps.out, f"{command} service status")
        _lines(deps.out, f"{command} service logs")
        deps.out("After fixing the problem, start the service:")
        _lines(deps.out, f"{command} service start")
        deps.out("Once the service is running, get the setup code in a terminal:")
        _lines(deps.out, f"{command} service setup-code")
        return EXIT_REFUSED
    deps.out("")
    deps.out(f"crewhub is installed and started: http://127.0.0.1:{port}  (sharing port {port + 1}, set up by you with Tailscale Serve)")
    deps.out("")
    deps.out(f"data: {lay.xs}   uploads daily copy: {'daily' if manifest['uploads_backup'] else 'off'}   install id: {install_id}{note}")
    if on_wsl:
        for line in keepalive or ["On WSL the service only runs while the distro runs: keep the distro running from your logon with a Windows Task Scheduler task (docs/service.md); nothing starts before you log on."]:
            deps.out(line)
    deps.out("")
    result = first_run(deps, lay, manifest, wait=not n.darwin)
    return result if n.darwin else EXIT_OK


# ---------------------------------------------------------------------------------------------------------------- start, stop, restart, logs
def _installed(deps: Deps) -> tuple[Layout, dict]:
    lay = layout(deps)
    manifest = _manifest(lay)
    if manifest is None or not (lay.xd / "bin" / "crewhub-launch").is_file():
        raise Refused("crewhub is not installed here (`crewhub service install`)")
    return lay, manifest


def _unit_is_ours(lay: Layout, unit: str) -> bool:
    """CL-776: is this ONE unit (agent) file there and written by this program? Never raises: a file that is missing, cannot be read or decoded is not ours."""
    try:
        path = lay.units / unit
        return path.is_file() and not path.is_symlink() and lay.names.ours(path.read_text())
    except (OSError, ValueError):
        return False


def _active(deps: Deps, unit: str) -> str:
    return systemctl(deps, "is-active", unit).stdout.strip() or "unknown"


def _lines(write: Callable[[str], None], text: str) -> None:
    """What the person reads or types (an address, the setup code, a command) on a line of its own: four spaces in, a blank line before and after."""
    write("")
    write(f"    {text}")
    write("")


def startup_wait_s(deps: Deps) -> int:
    # The Mac launcher may wait for sockets from the last run to close. Allow
    # that wait plus time for the server to start, including after an update.
    return service_ports.MAC_PORT_WAIT_S + 20 if deps.platform == "darwin" else 60


def _wait_for_service(deps: Deps, manifest: dict, *, launched: Layout | None = None) -> bool:
    mac = deps.platform == "darwin"
    limit = startup_wait_s(deps)
    deadline = deps.monotonic() + limit
    for attempt in range(limit):
        if mac and attempt == 5:
            deps.out("Waiting for the local service. macOS may still be closing connections from the previous run.")
        ok, install, release = health_view(deps.health(manifest["port"]))
        if ok and install == manifest["install_id"] and release == manifest.get("release"):
            if launched is None or _mac_running(deps, launched, manifest):
                return True
        if mac and deps.monotonic() >= deadline:
            return False
        deps.sleep(1)
    return False


def first_run(deps: Deps, lay: Layout, manifest: dict, *, wait: bool) -> int:
    """CL-536 slice 6 (design note 6b step 1): print the URL and the ONE-TIME setup code on the TERMINAL only, never a file, a pipe or a log. The code is asked of the
    running service over its unix socket (the service is the only writer of the database) and written by `Deps.terminal`, and only when stdin AND stdout are a
    terminal; anywhere else the code is not even asked for. Nothing logs in for the person: the browser's /setup takes the code and the owner's account."""
    import service_update

    # A successful install can also have left another program's wrapper in place.
    # This applies to every code hint, including renewal in an interactive terminal.
    command = "crewhub" if service_update._wrapper_is_ours(sys.modules[__name__], deps, lay) else f"{lay.xd}/current/.venv/bin/python {lay.xd}/current/clients/crewhub.py"
    url = f"http://127.0.0.1:{manifest['port']}"
    if wait and not _wait_for_service(deps, manifest):
        deps.out(f"the service does not answer yet: when `{command} service status` is green, run this in a terminal:")
        _lines(deps.out, f"{command} service setup-code")
        deps.out("then open this address in a browser:")
        _lines(deps.out, url)
        return EXIT_RED
    if not deps.isatty():
        deps.out("open this address in a browser:")
        _lines(deps.out, url)
        deps.out("The one-time setup code is shown on a terminal only: run this in one:")
        _lines(deps.out, f"{command} service setup-code")
        return EXIT_OK
    got = deps.setup_code(lay.xs / "run" / "api.sock")
    if got == "closed":
        deps.out("setup is already done: open this address and sign in:")
        _lines(deps.out, url)
        return EXIT_OK
    if not isinstance(got, tuple):
        deps.out(f"the service did not give a setup code: look at `{command} service status` and `{command} service logs`, then run this:")
        _lines(deps.out, f"{command} service setup-code")
        return EXIT_RED
    code, _expires = got
    deps.terminal("open this address in a browser:")
    _lines(deps.terminal, url)
    deps.terminal(f"and type this setup code there ({SETUP_CODE_TTL_WORDS}):")
    _lines(deps.terminal, code)  # the ONE place the code is written, on its own line
    deps.terminal("It is shown here only; it is not saved anywhere. A new one:")
    _lines(deps.terminal, f"{command} service setup-code")
    deps.out("then make your account in the browser; the assistant and your first project follow on the page")
    return EXIT_OK


def cmd_setup_code(deps: Deps, _args: argparse.Namespace) -> int:
    lay, manifest = _installed(deps)
    if not deps.isatty():
        raise Refused("the setup code is shown on a terminal only: run this where you can see it, not in a script or a pipe")
    return first_run(deps, lay, manifest, wait=False)


def _mac_owner(lay: Layout) -> dict | None:
    """Probe the real owner lock without creating it or changing its record. None means free.
    The launcher and the API share the descriptor, even after launchd drops the job."""
    import fcntl

    try:
        parent = service_fs.open_chain(lay.home, lay.xs / "state")
    except service_fs.UnsafePath as exc:
        raise Refused(str(exc)) from None
    if parent is None:
        return None
    try:
        try:
            fd = os.open(LOCK_NAME, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            return None  # the launcher has never taken it
    finally:
        os.close(parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077:
            raise Refused("the owner lock file is not a private file of this user")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return _lock_record(fd)
        return None
    finally:
        os.close(fd)


def _mac_running(deps: Deps, lay: Layout, manifest: dict) -> bool:
    """The previous run can still answer health with exactly the same install and release.
    Require the running, marked LaunchAgent to be the launcher holding this install's lock."""
    pid = deps.unit_pid(lay.names.server)
    if pid <= 0 or deps.unit_state(lay.names.server) != "active":
        return False
    owner = _mac_owner(lay)
    return (
        owner is not None
        and owner.get("road") == "service"
        and owner.get("pid") == pid
        and owner.get("install") == manifest["install_id"]
        and owner.get("release") == manifest["release"]
    )


def _mac_loaded(deps: Deps, lay: Layout, unit: str, *, deadline: float | None = None) -> bool:
    shown = systemctl(deps, "show", unit, deadline=deadline)
    if shown.returncode != 0 or "LoadState=foreign" in shown.stdout.splitlines():
        raise Refused(f"launchd could not confirm the status of this install's {lay.names.label(unit)}")
    return "LoadState=not-loaded" not in shown.stdout.splitlines()


def _mac_wait_stopped(
    deps: Deps, lay: Layout, units: list[str], own: tuple[int, str | None] | None, departing: dict | None = None,
    *, deadline: float | None = None,
) -> None:
    """bootout is asynchronous. Wait for the marked jobs, the old launcher and its inherited API lock.
    A new lock holder belongs to a different operation. Never wait for it or start over it."""
    import service_update

    # An update already spent part of this deadline on preflight and bootout.
    # Ordinary service stop still begins its own wait after the host-watch drain.
    updating = deadline is not None
    if deadline is None:
        deadline = deps.monotonic() + service_update.STOP_WAIT_S

    def probe_deadline() -> float:
        return min(deadline, deps.monotonic() + MAC_UPDATE_PROBE_S) if updating else deadline

    waiting = "launchd"
    while deps.monotonic() < deadline:
        try:
            for unit in units:
                waiting = lay.names.label(unit)
                if _mac_loaded(deps, lay, unit, deadline=probe_deadline()):
                    break
            else:
                waiting = "the previous launcher"
                # Updates already confirmed every label absent. An is-active
                # query would treat an unknown launchd response as inactive.
                if updating:
                    gone = service_update._process_gone(deps, own, deadline=probe_deadline())
                else:
                    gone = service_update._own_gone(deps, lay, own, deadline=deadline)
                if gone:
                    owner = _mac_owner(lay)
                    if updating and deps.monotonic() >= deadline:
                        break
                    if owner is None:
                        return
                    if owner != departing or owner.get("road") != "service" or own is None or owner.get("pid") != own[0]:
                        raise Refused("another or unidentified process holds the database owner lock")
                    waiting = "the database owner lock"
        except subprocess.TimeoutExpired:
            if updating and deps.monotonic() < deadline:
                raise Refused(f"launchd did not answer while checking {waiting}") from None
            break
        remaining = deadline - deps.monotonic()
        if remaining > 0:
            deps.sleep(min(0.25, remaining))
    raise Refused(f"the service did not stop within {service_update.STOP_WAIT_S} s: still waiting for {waiting}")


def cmd_start(deps: Deps, _args: argparse.Namespace) -> int:
    lay, manifest = _installed(deps)
    import service_update

    if lay.names.darwin:
        service_update._mac_installed_names(sys.modules[__name__], deps, lay)  # noqa: SLF001
    # A failed recovery must not fall through to an ordinary launchctl start.
    recovered = service_update.pending_start(sys.modules[__name__], deps, lay)
    if lay.names.darwin and recovered is False:
        raise Refused("could not finish the pending start. Check `crewhub service status`, then retry `crewhub service update` without arguments.")
    ours, n = _our_units(lay, deps.out), lay.names
    if n.server not in ours:
        raise Refused("the service's unit file is missing or is not the one this install wrote: install again")
    waits = deps.ran_before(lay, lay.xd / "current")  # CL-962: it is started all the same: it tries again by itself until the database is there
    done = systemctl(deps, "start", n.server, *[j for j in n.jobs if j in ours], strict=n.darwin)
    if done.returncode != 0:
        raise Refused(f"the service did not start ({'launchd' if n.darwin else 'systemd'} said: {(done.stderr or '').strip().splitlines()[-1:] or ['nothing']}); see `crewhub service status` and `logs`")
    timers_ok = _start_timers(deps, n, ours)
    if waits:
        raise Refused(waits)
    if _wait_for_service(deps, manifest, launched=lay if n.darwin else None):
        deps.out(f"crewhub is running: http://127.0.0.1:{manifest['port']}")
        return EXIT_OK if timers_ok else EXIT_RED
    if n.darwin:
        raise Refused("launchd accepted the request but this service could not be confirmed running. Check `crewhub service status` and `crewhub service logs`")
    raise Refused("the service was started but does not answer with this install's id and release yet: see `crewhub service status` and `crewhub service logs`")


def _start_timers(deps: Deps, n: Names, ours: list[str]) -> bool:
    """CL-568 P2 (the coordinator's Q3): `start` also starts what makes the team probe and the daily backup run, so a stop that reached them (purge-my-data stops
    them and disables nothing) is undone by the person's own start. Linux: the two timers (starting an active timer changes nothing). macOS: the probe's and the
    backup's agents, only when they are NOT loaded (bootstrapped, they wait for their own time; a loaded agent is left alone: a kickstart would run it now).
    False (and one line) when the unit manager refused: the server runs, but no backup is taken until this is fixed."""
    if n.darwin:
        wanted = [u for u in (n.probe, n.backup_job) if u in ours and "LoadState=not-loaded" in systemctl(deps, "show", u).stdout]
    else:
        wanted = [u for u in ("crewhub-team-probe.timer", BACKUP_TIMER) if u in ours]
    if not wanted:
        return True
    done = systemctl(deps, "start", *wanted)
    if done.returncode == 0:
        return True
    said = (done.stderr or "").strip().splitlines()[-1:]
    deps.out(f"the team probe's and the backup's {'agents' if n.darwin else 'timers'} did not start" + (f" ({said[0]})" if said else "") + ": no backup is taken until they run; see `crewhub service status`")
    return False


def cmd_stop(deps: Deps, _args: argparse.Namespace, *, restarting: bool = False) -> int:
    import service_update

    lay, _ = _installed(deps)
    if restarting and lay.names.darwin:
        # Validate before restart's first stop probe and again on the start side.
        service_update._mac_installed_names(sys.modules[__name__], deps, lay)  # noqa: SLF001
    ours, n = _our_units(lay, deps.out), lay.names
    if n.darwin and n.server not in ours:
        raise Refused("the service's agent file is missing or is not the one this install wrote: nothing was stopped")
    units = [u for u in (*n.jobs, n.server) if u in ours]
    own = departing = None
    if n.darwin:
        # Refuse a foreign label before removing even the first watch. Each bootout checks again.
        for unit in units:
            _mac_loaded(deps, lay, unit)
        own = service_update._capture_own(deps, lay)
        departing = _mac_owner(lay)
    done = systemctl(deps, "stop", *units, strict=n.darwin)
    if done.returncode != 0:
        said = (done.stderr or "").strip().splitlines()[-1:]
        raise Refused(f"{'launchd' if lay.names.darwin else 'systemd'} could not stop the service" + (f" ({said[0]})" if said else "") + "; see `crewhub service status`")
    if n.darwin:
        try:
            _mac_wait_stopped(deps, lay, units, own, departing)
        except Refused as exc:
            raise Refused(
                f"{exc}. Automatic startup is stopped. The previous process may still be closing. "
                "Check `crewhub service status`. Once shutdown is complete, run `crewhub service start`."
            ) from None
    deps.out("crewhub is stopped")
    return EXIT_OK


def cmd_restart(deps: Deps, args: argparse.Namespace) -> int:
    cmd_stop(deps, args, restarting=True)
    return cmd_start(deps, args)


def cmd_logs(deps: Deps, args: argparse.Namespace) -> int:
    lay, _ = _installed(deps)
    if lay.names.darwin:  # the agents write their stdout and stderr to XS/logs (the server's already passed the launcher's scrubber); `tail` shows them
        files = sorted(str(lay.logs / f"{lay.names.label(u)}.log") for u in (lay.names.server, *lay.names.jobs[:2]))
        for later in (*lay.names.jobs[2:], lay.names.probe):  # CL-736 (the team probe), CL-776 (the lane watch): ONLY when the log exists (an older install has none and `tail` of a missing file exits 1)
            log_file = lay.logs / f"{lay.names.label(later)}.log"
            if log_file.is_file():
                files = sorted([*files, str(log_file)])
        return deps.run(["/usr/bin/tail", *(["-f"] if args.follow else ["-n", "200"]), *files], check=False).returncode
    argv = [_tool(JOURNALCTL, "journalctl"), "--user", "-u", SERVER, *(arg for job in JOBS for arg in ("-u", job)), "-u", lay.names.probe, "--no-pager"]  # CL-736: the team probe too; CL-776: the lane watch (a unit an older install lacks only matches nothing)
    argv += ["-f"] if args.follow else ["-n", "200"]
    return deps.run(argv, check=False).returncode  # the server's output already passed the launcher's scrubber


# --------------------------------------------------------------------------------------------------------------------------------- status
def _owner(lay: Layout) -> str:
    path = lay.xs / "state" / LOCK_NAME
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return "nobody"
    try:
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)  # held by a server: this fails; free: we hold it for an instant
        except OSError:
            try:
                rec = json.loads(os.pread(fd, 4096, 0).decode())
                return f"the {str(rec['road'])[:12]} server, release {str(rec.get('release', '?'))[:40]}, pid {int(rec['pid'])}, since {str(rec['since'])[:32]}"
            except (ValueError, KeyError, TypeError, OSError):
                return "another process (it did not say who it is)"
        return "nobody"
    finally:
        os.close(fd)


def _age(seconds: float) -> str:
    return f"{int(seconds // 86400)} d" if seconds >= 172800 else f"{int(seconds // 3600)} h" if seconds >= 7200 else f"{int(seconds // 60)} min"


PROBE_PROPERTIES = "ActiveState,SubState,Result,ExecMainStatus,ExecMainExitTimestamp"  # what `systemctl show` is asked for the team probe (the launcher's own list, `service_jobs.PROPERTIES`, is untouched)
PROBE_EXIT_WORDS = {1: "it could not read herdr or the API refused", 2: "its configuration is bad"}  # `scripts/team-probe.py`: exit 1 nothing read or refused, exit 2 a bad configuration


def _probe_line(deps: Deps, lay: Layout) -> str:
    """CL-736. THE RULE: this line NEVER raises and NEVER guesses. Each of its positive sentences (`ran well`, `never ran yet`, `FAILED`) needs POSITIVE evidence in what the service manager reported, and
    everything else is `team probe: unknown (<a short fixed reason>)`: a manager that did not answer, a state or a field it does not recognise, a missing field, a time that is not a time, an agent that
    is not loaded. An exception anywhere in it (a timeout, an OSError, a decoding error) is an `unknown` line too: the rest of `status` prints as it did and the exit code is the one it had. The line is NEVER
    red and never changes the exit code (one run fails at every restart of the API).
    The state is read from the SAME job table as the launcher's status page (`service_jobs`: the probe is a oneshot its timer starts, so between runs it is `inactive` with `Result=success`, which a plain
    `is-active` cannot tell from "never ran"): ONE `show` call, systemd's properties, or launchd's printed in the same words (`launchd_values`). Evidence, per sentence:
      ran well:       Linux `inactive` + `Result=success` + a real time (a date in `ExecMainExitTimestamp`); macOS a LOADED agent that launchd PRINTED as not running (`PrintedState`), with a last exit of 0.
      never ran yet:  Linux `inactive` + `Result=success` + the time property PRESENT and EMPTY or `n/a` (an absent property is unknown; tested before the time is cleaned); macOS a LOADED agent with 0 runs and no exit.
      FAILED:         a reported failed run: `Result` that is not `success` (or `failed`/auto-restart on a Mac) WITH the exit status the manager gave (macOS: a last exit code that is not 0).
      running now:    `activating` (or `active`) that is not an auto-restart.
    The time is systemd's text, only plain characters kept; launchd keeps no run time, so on a Mac the line has the last exit and the number of runs. The unit or agent file of this install is required and must be
    ours: else `NOT INSTALLED` (an older install may not have it: `crewhub service update` rewrites only the unit files that exist, it does not place a missing one)."""
    try:
        return _read_probe(deps, lay)
    except Exception:  # noqa: BLE001 - the rule above: this line never raises
        return "team probe: unknown (it could not be read)"


def _read_probe(deps: Deps, lay: Layout) -> str:
    n = lay.names
    try:
        mine = n.ours((lay.units / n.probe).read_text())
    except FileNotFoundError:
        mine = False
    if not mine:
        return "team probe: NOT INSTALLED (this install has no team probe unit)"
    done = systemctl(deps, "show", "-p", PROBE_PROPERTIES, n.probe)
    values = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line) if done.returncode == 0 else {}
    unknown = "team probe: unknown ({})".format
    if "ActiveState" not in values:
        return unknown("the service manager did not answer")
    if values.get("LoadState") == "not-loaded":
        return "team probe: not loaded (launchd has no agent of that name)"
    if values.get("LoadState") == "foreign":
        return unknown("an agent of that name is not this install's")
    active, sub, result = values["ActiveState"], values.get("SubState", ""), values.get("Result")
    status = values.get("ExecMainStatus", "")
    code = int(status) if re.fullmatch(r"[0-9]{1,3}", status) else None  # ASCII digits only
    raw = values.get("ExecMainExitTimestamp", "").strip()
    real_time = re.search(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw) is not None
    when = re.sub(r"[^A-Za-z0-9 :+-]", "", raw)[:40].strip()
    if active == "active" or (active == "activating" and sub != "auto-restart"):
        return "team probe: running now"
    if result is not None and result != "success" and code is not None and (active == "failed" or active == "inactive" or sub == "auto-restart") and (code != 0 or not n.darwin):
        why = PROBE_EXIT_WORDS.get(code, "see the log")
        return f"team probe: FAILED{' at ' + when if real_time and when else ''}, exit {code} ({why}: run crewhub service logs)"
    if active != "inactive" or result != "success":
        return unknown("the state is not one it knows")
    if n.darwin:
        runs = values.get("Runs", "")
        if not re.fullmatch(r"[0-9]{1,9}", runs) or values.get("EverExited") not in ("yes", "no"):
            return unknown("launchd did not say how often it ran")
        if values.get("PrintedState") not in ("not running", "waiting"):  # launchd must have PRINTED a state it knows and that state is not running: `launchd_values` defaults a missing state line to inactive for the launcher
            return unknown("launchd did not say whether it is running")
        if values["EverExited"] == "no":
            return "team probe: never ran yet (no run counted)" if runs == "0" else unknown("it started but launchd reports no exit yet")
        return f"team probe: ran well (last exit 0, {int(runs)} runs)" if code == 0 else unknown("the last exit is not readable")
    if "ExecMainExitTimestamp" not in values:  # an ABSENT property is not an empty one
        return unknown("the time of the last run was not reported")
    if raw in ("", "n/a"):
        return "team probe: never ran yet"
    return f"team probe: ran well, last run at {when}" if real_time and when else unknown("the time of the last run is not readable")


OWNER_STATE_FILE = "owner-state"  # in XS/run, written by the server at every start (CL-491, `auth/owner.py`)
OWNER_NONE_LINE = "owner: NONE: restarting, renaming and confirming agents are off; name one on this computer with: crewhub service owner <id>"


def _owner_none(lay: Layout) -> bool:
    """CL-491: the server said at its last start that this install has NO owner. True only for a plain file of this user, not a link, that holds exactly
    the word `none`; anything else (no file, an older release, another word, a file that cannot be read) is False, and status prints what it printed
    before. Never raises."""
    path = lay.xs / "run" / OWNER_STATE_FILE
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 64:
            return False
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            text = os.read(fd, 65)
        finally:
            os.close(fd)
    except OSError:
        return False
    return text == b"none\n"


HOSTS_STATE_FILE = "hosts-state"  # in XS/run, written by the server at every start (CL-768 line 5, `auth/hosts_state.py`)
HOSTS_OTHERS_LINE = "hosts: crewhub runs on this computer only: {n} other computer(s) recorded in this install are no longer used, and their keys open nothing"


def _hosts_others(lay: Layout) -> int:
    """CL-768 line 5: the count of other computers the server said at its last start. Read as `_owner_none` reads its file: a plain file of this user, not a
    link, small, that holds exactly `others N` with N a positive number; anything else (no file, an older release, a link, unreadable) is 0 and status prints
    what it printed before. Never raises."""
    path = lay.xs / "run" / HOSTS_STATE_FILE
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 64:
            return 0
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            text = os.read(fd, 65)
        finally:
            os.close(fd)
    except OSError:
        return 0
    found = re.fullmatch(rb"others ([1-9][0-9]{0,5})\n", text)
    return int(found.group(1)) if found else 0


KEYS_ATTENTION_START = "keys: ATTENTION: "  # the start of `keys_attention_line` (the owner proof reads it: EXPECT_KEYS_ATTENTION)
KEYS_ATTENTION_RED = "the host watch and the postman wait for their keys (see the keys: line)"  # CL-762 second half: the status's RED reason
KEYS_ATTENTION_FILE = "keys-attention"  # in XS/run, written by the server's key task (CL-762, `service_provision.py`): the file names of the jobs' keys on attention
KEY_FILE_NAME = re.compile(r"(?:host|agent)-[a-z0-9][a-z0-9-]{0,63}\.key")


def _keys_attention(lay: Layout) -> list[str]:
    """CL-762: the file names in `keys-attention`, when the server's last round said the jobs' keys are on attention. Read as `_owner_none` reads its file: a plain
    file of this user, not a link, small, whose every line is a key file's name; anything else (no file, a link, too large, not ours, unreadable, a line that is
    not a key file's name) is [] and status prints what it printed before. Never raises."""
    path = lay.xs / "run" / KEYS_ATTENTION_FILE
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 1024:
            return []
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            raw = os.read(fd, 1025)
        finally:
            os.close(fd)
    except OSError:
        return []
    return parse_keys_attention(raw)


def parse_keys_attention(raw: bytes) -> list[str]:
    """CL-762: the names in the file's bytes: ASCII, one key file's name per line, each line ended by a newline; anything else (empty, no final newline, an empty
    line, a line that is not a key file's name, an escape sequence, not ASCII) is []."""
    try:
        names = raw.decode("ascii").split("\n")
    except UnicodeDecodeError:
        return []
    if names[-1] != "" or len(names) < 2 or not all(KEY_FILE_NAME.fullmatch(name) for name in names[:-1]):
        return []
    return names[:-1]


def keys_attention_line(lay: Layout, names: list[str]) -> str:
    """CL-762: the line status prints for `keys-attention`. Since the second half it comes with a RED reason (`KEYS_ATTENTION_RED`): exit 1."""
    return (
        f"{KEYS_ATTENTION_START}{', '.join(names)} in {lay.xc / 'secrets'} are not known to this install's database, so the host watch and the postman do not start. "
        "Keys left by an earlier install whose data was purged: move those files out of that folder; the service makes new ones within seconds. "
        "After a restore: stop and ask first (docs/service.md)"
    )


def cmd_status(deps: Deps, _args: argparse.Namespace) -> int:
    import service_update

    lay, manifest = _installed(deps)
    red: list[str] = []
    n = lay.names
    state = _active(deps, n.server)
    out = [f"service: {state}"]
    if state != "active":
        red.append(f"the service is not running ({state})")
        waits = deps.ran_before(lay, lay.xd / "current")
        if waits:  # CL-962
            red.append("the database is not there, or cannot be seen")
            out.append(f"database: {waits}")
    body = deps.health(manifest["port"]) if state == "active" else None
    ok, install, answering = health_view(body)
    if state == "active":
        if body is None:
            red.append("the service is active but does not answer")
            out.append("health: NOT ANSWERING")
        elif install != manifest["install_id"]:
            red.append("another server answers on this port")
            out.append("health: WRONG SERVER (the install id differs: something else answers on this port)")
        else:
            out.append(f"health: {'ok' if ok else 'NOT OK'}")
            if not ok:
                red.append("health is not ok")
            if answering != manifest.get("release"):
                red.append(f"the answering release ({answering}) is not the installed one ({manifest.get('release')})")
    out.append(f"release: {manifest.get('release', '?')}" + (f"  (answering: {answering})" if state == "active" and answering != manifest.get("release") else ""))
    out.append(f"port: {manifest['port']} (sharing {manifest['port'] + 1})")
    out.append(f"data folder: {lay.xs}")
    out.append(f"owner of the database: {_owner(lay)}")
    backup = lay.xs / "backup"
    last, newest = service_backup.read_last(backup), service_backup.latest_daily(backup)
    if last is not None and last.get("ok") is False:
        red.append("the last daily backup failed")
        made = f" (the database snapshot {last['name']} was made)" if isinstance(last.get("name"), str) else ""
        out.append(f"last backup: FAILED at {last.get('at')}: {last.get('error')}{made}")
    elif newest is not None:
        same = last is not None and last.get("unchanged") is True and last.get("name") == newest[0]  # CL-951: an equal copy is not kept, so an old date is not a missed night
        out.append(f"last backup: {newest[0]}, {_age(newest[1])} ago" + (f" (the database has not changed since; last looked at {last.get('at')})" if same and last else ""))
    else:
        out.append("last backup: none yet")
    if last is not None and last.get("ok") is True and isinstance(last.get("kept"), int) and last["kept"] > 0:
        out.append(f"old backups: {last['kept']} more than usual are kept: nothing is removed while crewhub is stopped or being updated or restored, and after that two a night")
    if last is not None and service_backup.others_line(last):
        out.append(f"other backups: {service_backup.others_line(last)}")  # said, never red: somebody can have begun anew
    if last is not None and service_backup.without_sums_line(last, lay.xs / "backup"):
        out.append(f"backups without a checksum file: {service_backup.without_sums_line(last, lay.xs / 'backup')}")
    if last is not None and service_backup.gone_line(last):
        out.append(f"uploaded files that are gone: {service_backup.gone_line(last)}")
    if last is not None and last.get("ok") is True and last.get("later"):
        out.append(f"backup dates: {last['later']} daily backup(s) have a later date than the last one made, {last.get('name')}: did the clock of this computer go back?")
    if manifest.get("uploads_backup"):
        out.append("uploads: daily copy")
    else:  # CL-946: said, never red: it is a choice
        copied = service_backup.uploads_copy(backup)
        copy = f"the last copy of them is {copied[0]}, {_age(copied[1])} old." if isinstance(copied, tuple) else "there is no copy of them." if copied is False else "it is not known whether there is a copy of them."
        out.append("uploads: no daily copy. The uploaded files are not in the daily backup; " + copy + ADD_UPLOADS)
    for unit in n.jobs:
        if unit in n.jobs[2:] and not _unit_is_ours(lay, unit):  # CL-776: an install made before the lane watch has no such unit: said, not red
            out.append(f"{n.short(unit)}: not installed (an install from before CL-776; the next `crewhub service update` adds it)")
            continue
        job = _active(deps, unit)
        if job != "active" and systemctl(deps, "is-failed", unit).stdout.strip() == "failed":  # CL-776 (Sol r2 on #1703): launchd's is-active says only active or inactive; is-failed holds the failed state
            job = "failed"
        out.append(f"{n.short(unit)}: {job}")
        if job == "failed":
            red.append(f"{unit} has failed")
    out.append(_probe_line(deps, lay))
    attention = _keys_attention(lay)
    if attention:
        out.append(keys_attention_line(lay, attention))
        red.append(KEYS_ATTENTION_RED)  # CL-762 second half: the two jobs never start until a person acts, so status is red
    if _owner_none(lay):
        out.append(OWNER_NONE_LINE)
        red.append("the install has no owner")
    others = _hosts_others(lay)
    if others:
        out.append(HOSTS_OTHERS_LINE.format(n=others))  # CL-768 line 5: said, never red (the install works)
    if systemctl(deps, "is-failed", n.backup_job).stdout.strip() == "failed" and not any("backup failed" in r for r in red):
        red.append(f"the last daily backup failed ({'launchd' if n.darwin else 'systemd'}'s result of {n.label(n.backup_job) if n.darwin else n.backup_job})")
    if service_update.running(deps, lay):  # CL-927: not RED: nothing is wrong, and "finish it" would be the wrong advice
        out.append("update: an update or restore is running now: wait until it is done")
    elif os.path.lexists(lay.xs / "update" / "IN-PROGRESS"):
        red.append("an update is in progress or was interrupted")
        out.append("update: IN PROGRESS (or interrupted): finish it with this:")
        out.append("    crewhub service update")
    out.append("install id: " + manifest["install_id"])
    if _wsl(deps):  # best effort and read-only: never a RED line, never a failure
        try:
            seen = (deps.idle_seen or _real_idle_seen)()
        except Exception:  # noqa: BLE001
            seen = None
        out.append("WSL keep-alive: " + ("seen" if seen else "not seen (the distro may stop when the last terminal closes: see docs/service.md)" if seen is False else "unknown"))
    for line in out:
        deps.out(line)
    for reason in red:
        deps.out(f"RED: {reason}")
    return EXIT_RED if red else EXIT_OK


ADD_UPLOADS = (
    " Copy them once, or every day:\n    crewhub service backup --uploads-backup once\n    crewhub service backup --uploads-backup on"
)


def cmd_backup(deps: Deps, args: argparse.Namespace) -> int:
    lay, manifest = _installed(deps)
    if args.list_names:  # CL-662: the names the backup refuses (service_backup.member_name_ok), on the owner's own terminal only: never in a log, a status file or a ticket
        if args.uploads_backup:
            raise Refused("--list-names only lists: give it alone")
        if not deps.isatty():
            raise Refused("the names are printed on a terminal only: run this in your own terminal")
        names = service_backup.refused_names(lay.xs / "uploads")
        for name in names:
            deps.out(ascii(name))  # escaped (a newline or any control character shows as \n, \x..), one name per line
        deps.out(f"{len(names)} file name(s) outside what a restore accepts" if names else "no file name outside what a restore accepts")
        return EXIT_OK
    import service_update

    if service_update.running(deps, lay):  # CL-951: the nightly job waits for it; a person gets the answer at once
        raise Refused("an update or restore of crewhub is running: wait until it is done, then make the backup. Nothing was changed")
    once = args.uploads_backup == "once"  # CL-946: this backup only; the daily choice stays as it is
    asked = service_backup.many_gone(lay.xs) if once and deps.isatty() else None
    if asked:  # a disk that is not connected looks the same as files that are gone: only a person can tell
        deps.out(f"{asked.said} If not, connect it first and answer nothing here.")
        if deps.typed(f"Are these files gone for good? Then type {service_backup.FILES_GONE}: ").rstrip("\r\n") != service_backup.FILES_GONE:
            raise Refused("no backup was made and nothing was changed")
        service_backup.accept_gone(lay.xs / "backup", asked.n)
    if args.uploads_backup and not once:
        manifest["uploads_backup"] = args.uploads_backup == "on"
        _write_manifest(lay, manifest)
        deps.out(f"uploads daily copy: {args.uploads_backup}")
    done = deps.run([str(lay.xd / "current/.venv/bin/python"), "-B", str(lay.xd / "bin" / "crewhub-backup"), "--by-hand", *(["--uploads-once"] if once else [])], capture_output=True, text=True, timeout=7200, check=False)
    deps.out((done.stdout or done.stderr).strip())
    if done.returncode == 0 and not once and not manifest.get("uploads_backup"):
        deps.out("The uploaded files are NOT in this backup." + ADD_UPLOADS)
    return EXIT_OK if done.returncode == 0 else EXIT_RED


# ------------------------------------------------------------------------------------------------------------------------- migrate --adopt
def _docker_mounts(deps: Deps, docker: str) -> list[tuple[str, str]]:
    """(label, host path) of every bind mount of EVERY container in any state and the mountpoint of every named volume of the local daemon. An answer that cannot
    be read is a refusal."""

    def ask(*argv: str) -> str:
        done = deps.run([docker, *argv], capture_output=True, text=True, timeout=60, check=False)
        if done.returncode != 0:
            raise Refused("docker is installed but its answer cannot be read (" + " ".join(argv[:2]) + "): start it, or stop and remove its containers, then try again")
        return done.stdout

    mounts: list[tuple[str, str]] = []
    ids = ask("ps", "-a", "-q", "--no-trunc").split()
    if ids:
        for line in ask("inspect", "--format", "{{.Name}}\t{{range .Mounts}}{{.Source}}\t{{end}}", *ids).splitlines():
            parts = line.rstrip("\t").split("\t")
            mounts += [(f"container {parts[0].lstrip('/')}", source) for source in parts[1:] if source]
    names = ask("volume", "ls", "-q").split()
    if names:
        for line in ask("volume", "inspect", "--format", "{{.Name}}\t{{.Mountpoint}}", *names).splitlines():
            name, _, point = line.partition("\t")
            if point:
                mounts.append((f"volume {name}", point))
    return mounts


def cmd_uninstall(deps: Deps, args: argparse.Namespace) -> int:
    import service_remove  # its own module: it is the only code that removes an install

    return service_remove.cmd_uninstall(sys.modules[__name__], deps, args)


def cmd_purge_my_data(deps: Deps, args: argparse.Namespace) -> int:
    import service_purge  # CL-568 P1: lists the person's data (a dry run); it deletes nothing

    return service_purge.cmd_purge_my_data(sys.modules[__name__], deps, args)


def cmd_update(deps: Deps, args: argparse.Namespace) -> int:
    import service_update

    return service_update.cmd_update(sys.modules[__name__], deps, args)


def cmd_begin_anew(deps: Deps, _args: argparse.Namespace) -> int:
    """CL-962: begin with an empty database where crewhub ran before. The release's own `begin_anew` does it, at this terminal: it says what moves, wants BEGIN ANEW
    typed, and removes the note last. Here only what the service adds: the units are stopped (one that tries again must not meet the lock, or it stops for good)."""
    lay, _ = _installed(deps)
    if not deps.isatty():
        raise Refused("this command asks a question: run it in a terminal; nothing was changed")
    if os.path.lexists(lay.xs / "update" / "IN-PROGRESS"):
        raise Refused("an update is in progress or was interrupted: finish it with this:\n    crewhub service update")
    running = deps.unit_state(lay.names.server) in ("active", "activating", "reloading")
    # macOS: between two tries the job is not "active", but launchd still has it
    if running or (deps.platform == "darwin" and _mac_loaded(deps, lay, lay.names.server)):
        raise Refused("the service is running, or tries to: stop it first (`crewhub service stop`), then run this again; nothing was changed")
    release = lay.xd / "current"
    if not release.joinpath(*service_release.QUESTION).with_name("begin_anew.py").is_file():
        raise Refused("the release that runs now does not know this command: update first (`crewhub service update`); nothing was changed")
    env = service_release.question_env(str(lay.home), lay.xc, lay.xs, release)
    return deps.run([str(release / ".venv" / "bin" / "python"), "-I", "-m", "crewhub_loops.begin_anew"], env=env, cwd="/", check=False).returncode


def cmd_restore(deps: Deps, args: argparse.Namespace) -> int:
    import service_update

    return service_update.cmd_restore(sys.modules[__name__], deps, args)


OWNER_USAGE = "usage: crewhub service owner <id> (the password is asked at the terminal, never given as an argument): nothing was changed"
OWNER_NOT_SERVICE = (
    "this is not a database of this service install (it needs the service manifest and a last run by this install's own service: start it once"
    " with crewhub service start, stop it, then run this again): nothing was changed"
)
OWNER_NO_HIDING = "this terminal cannot hide the password: nothing was read and nothing was changed"
OWNER_BAD_SHELL = "a CHL_ variable in this shell is not valid for crewhub: unset it and run this again: nothing was changed"


def _lock_record(fd: int) -> dict:
    try:
        rec = json.loads(os.pread(fd, 4096, 0).decode("utf-8"))
    except (ValueError, OSError):
        return {}
    return rec if isinstance(rec, dict) else {}


def cmd_owner(deps: Deps, args: argparse.Namespace) -> int:
    """CL-491 (PR B): `crewhub service owner <id>` names the FIRST owner of an install that has none (its setup was closed by `system`; `crewhub service
    status` says so). Naming is ONCE in this release. Here the host's checks, in this order, each a refusal that changes nothing:
      1. the data folder is this user's and not writable by others, and it holds a database;
      2. the command runs at a terminal;
      3. it is a SERVICE install's database: the manifest `XC/service.json` with its install id (written only by `crewhub service install`) AND,
         once the owner lock is taken (no server runs, none can start while this runs; the lock file is the server's own and is never created
         here), a lock record saying the last owner of this database was this install's own service (`road` service, the same install id);
    then the API's own code (`crewhub_loops.auth.owner_name`): the install has no owner (asked again under the write lock), the password of an
    enabled admin with the login's own check (three tries, never echoed: a terminal that cannot hide it is a refusal), one meta key and one audit
    row in one transaction.
    THREAT MODEL (the coordinator's words): the password proof of this command protects against an HONEST MISTAKE (naming someone else, the only
    user becoming the owner by itself); it is NOT a boundary against whoever owns the data folder, because the host tool `crewhub-users` sets
    roles without a password."""
    import fcntl
    import warnings

    lay = layout(deps)
    state = lay.xs / "state"
    if not state.is_dir() or state.is_symlink():
        raise Refused("there is no data folder of an install here: nothing was changed")
    info = os.lstat(state)
    if info.st_uid != deps.uid() or info.st_mode & 0o022:
        raise Refused("only the person who owns this install's data folder may name its owner: nothing was changed")
    database = state / "crewhub.db"
    if database.is_symlink() or not database.is_file():
        raise Refused("this install has no database yet: nothing was changed")
    if not deps.isatty():
        raise Refused("the password is typed at a terminal: run this command in one: nothing was changed")
    manifest = _manifest(lay)
    install_id = manifest.get("install_id") if isinstance(manifest, dict) else None
    if not isinstance(install_id, str) or not install_id or not (lay.xd / "bin" / "crewhub-launch").is_file():
        raise Refused(OWNER_NOT_SERVICE)
    try:
        lock = os.open(state / LOCK_NAME, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)  # never O_CREAT: a database no server ever locked is no service's
    except OSError:
        raise Refused(OWNER_NOT_SERVICE) from None
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("the service is running: stop it first (crewhub service stop): nothing was changed") from None
        record = _lock_record(lock)
        if record.get("road") != "service" or record.get("install") != install_id:
            raise Refused(OWNER_NOT_SERVICE)
        from crewhub_loops.auth import owner_name  # the release's own code: this program runs with the release's python (`crewhub` wrapper)
        from crewhub_loops.db.connection import Database
        from pydantic import ValidationError

        users = lay.xd / "current" / ".venv" / "bin" / "crewhub-users"
        # the host tool exactly as it is typed on a service install: the state folder and the release's own seed folder (what the launcher sets,
        # crewhub_launch.server_env), else it reads the image's default seed folder, which a host does not have, and stops
        host_tool = f"CHL_STATE_DIR={state} CHL_CONFIG_DIR={lay.xd / 'current' / 'config' / 'generic'} {users}"
        no_admin = (
            f"no enabled admin of this install has a password: set one first, with the service stopped: {host_tool} set-password <id>, then run this"
            " again: nothing was changed"
        )
        named_once = (
            "the owner named earlier is no longer an enabled admin: enable that person again on this computer with the host command, with the"
            f" service stopped: {host_tool} enable <id> (or, for a demoted owner: {host_tool} set-role <id> admin); this command names an owner"
            " only once: nothing was changed"
        )

        def read() -> str:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)  # the echoing fallback of getpass is a refusal, before anything is read
                return deps.ask_password("password of the admin: ")

        try:
            db = Database(str(database), must_exist=True)  # CL-962: seen above; never a new one
            try:
                code = owner_name.name_owner(
                    db, args.id, read_password=read, out=deps.out, sleep=deps.sleep, no_admin_sentence=no_admin, named_once_sentence=named_once
                )
            finally:
                db.close()
        except getpass.GetPassWarning:
            raise Refused(OWNER_NO_HIDING) from None
        except ValidationError:
            raise Refused(OWNER_BAD_SHELL) from None
    finally:
        os.close(lock)  # closing the descriptor releases the lock
    return EXIT_OK if code == owner_name.OK else EXIT_REFUSED


def cmd_adopt(deps: Deps, _args: argparse.Namespace) -> int:
    """The ONE explicit, logged command that writes `.owner-lock-v1` for an existing state folder. OWNER only, refused while anything holds the lock, refused when a
    marker exists (never re-adopts, never overwrites), refused when ANY Docker container (in any state) or volume of the local daemon covers the database, refused
    when a process of ours has the database open (Linux; macOS comes with its slice). The log line is written and synced FIRST, the marker after it."""
    import fcntl

    if not deps.platform.startswith("linux"):
        raise Refused("adopting a state folder is for Linux in this release: the process check for macOS comes with its slice")
    lay = layout(deps)
    state = lay.xs / "state"
    if not state.is_dir() or state.is_symlink():
        raise Refused("there is no state folder to adopt")
    info = os.lstat(state)
    if info.st_uid != deps.uid() or info.st_mode & 0o022:
        raise Refused("only the owner of the state folder may adopt it, and the folder must not be writable by others")
    if (state / MARKER_NAME).exists():
        raise Refused("this folder already carries the owner-lock marker: it is not adopted again")
    files = [state / n for n in ("crewhub.db", "crewhub.db-journal", "crewhub.db-wal", "crewhub.db-shm") if (state / n).exists()]
    if not files:
        raise Refused("this folder holds no database: a fresh folder is marked by `crewhub service install`")
    lock = os.open(state / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("something holds the owner lock of this folder (a server is running): stop it first") from None
        docker = deps.which("docker")
        if docker is not None:
            real_state, real_xs = os.path.realpath(state), os.path.realpath(lay.xs)
            for label, source in _docker_mounts(deps, docker):
                real = os.path.realpath(source)
                covers = real_state == real or real_state.startswith(real.rstrip("/") + "/") or real.startswith(real_xs.rstrip("/") + "/") or real == real_xs
                if covers:
                    raise Refused(f"{label} covers the database ({source}): {DOCKER_SENTENCE}")
        holders = deps.proc_holders(files)
        if holders:
            raise Refused(f"a process of yours has the database open (pid {holders[0]}): stop it, then adopt")
        wal = state / "crewhub.db-wal"
        if wal.exists() and wal.stat().st_size > 0:
            raise Refused("the database has an unfinished write-ahead log: a server was not stopped cleanly; start the version that made it once, stop it cleanly, then adopt")
        log = lay.xs / "adopt.log"
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        try:
            fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "a") as handle:
                handle.write(f"{stamp} uid={deps.uid()} adopting {state.name}: no lock holder, no Docker container or volume covers it, no process has it open\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            raise Refused("the adoption could not be logged (adopt.log): nothing was changed") from None
        _write_new(state / MARKER_NAME, b"1\n", 0o600)
        deps.out("the state folder is adopted: the owner-lock marker is written and the adoption is logged (adopt.log)")
        return EXIT_OK
    finally:
        os.close(lock)


# ------------------------------------------------------------------------------------------------------------------------------- the entry
def build_parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="crewhub", description="the crewhub service")
    sub = top.add_subparsers(dest="top", required=True)
    service = sub.add_parser(
        "service", help="install and run crewhub as a user service (no Docker)"
    ).add_subparsers(dest="cmd", required=True)
    un = service.add_parser("uninstall", help="take the service out: a dry run unless you are at a terminal and type the install id; --purge-data also deletes the data the install named")
    un.add_argument("--purge-data", action="store_true", help="also delete the database, the key and the identity files the install named (uploads and backups are left and named)")
    purge = service.add_parser("purge-my-data", help="list your data (uploads, backups, adopt.log, the database) with each file's size; at a terminal, after you type the install id and DELETE MY DATA, stop the service and delete exactly that list")
    purge.add_argument("--all", action="store_true", help="print every file (by default each group shows the first files and counts the rest)")
    inst = service.add_parser("install", help="install from an extracted, verified release and start")
    inst.add_argument("--release-dir")
    inst.add_argument("--port", type=int)
    inst.add_argument("--uploads-backup", choices=("on", "off"), help="also copy the uploads folder in the daily backup (default off)")
    for name, helptext in (("start", "start the service"), ("stop", "stop the service"), ("restart", "stop and start"), ("status", "what runs, where, the last backup")):
        service.add_parser(name, help=helptext)
    upd = service.add_parser("update", help="update from a SIGNED release tarball (backup first, one pointer flip); with no argument it finishes an interrupted update")
    upd.add_argument("tarball", nargs="?", help="crewhub-loops-<tag>.tar.gz, with SHA256SUMS and SHA256SUMS.minisig beside it")
    upd.add_argument("--latest", action="store_true", help="fetch the newest release from dl.crewhub.dev (https), verify it with this install's pinned key, then update to it; 'already on <tag>' when it is the one installed")
    upd.add_argument("--leave-out", action="append", metavar="PLUGIN", help="go on although this plugin of the installed version is not in the new one (repeat for more); its data stays")
    res = service.add_parser("restore", help="put a backup back; what it replaces is moved aside, never deleted")
    res.add_argument("file", help="a snapshot folder, a crewhub-backup-*.tar archive or an uploads-*.tar archive")
    service.add_parser("begin-anew", help="begin with an empty database where crewhub ran before: at a terminal, after you type BEGIN ANEW; what is there is moved aside, never deleted")
    service.add_parser("setup-code", help="show a new one-time setup code for the browser's first-run page (on a terminal only)")
    logs = service.add_parser("logs", help="the service's log")
    logs.add_argument("-f", "--follow", action="store_true")
    back = service.add_parser("backup", help="make the daily backup now; --uploads-backup on|off says whether the uploaded files are copied every day too, once copies them now only; --list-names lists the uploads file names a backup refuses (terminal only)")
    back.add_argument("--uploads-backup", choices=("on", "off", "once"))
    back.add_argument("--list-names", action="store_true", help="print the uploads file names that a restore could not put back, escaped, one per line (nothing is backed up)")
    who = service.add_parser("owner", help="name the first owner of an install that has none (an enabled admin, with their password; the service stopped)")
    who.add_argument("id")
    migrate = sub.add_parser("migrate", help="--adopt: the owner marks an existing state folder (explicit, logged)")
    migrate.add_argument("--adopt", action="store_true", required=True)
    return top


COMMANDS = {
    "install": cmd_install, "start": cmd_start, "stop": cmd_stop, "restart": cmd_restart, "logs": cmd_logs, "status": cmd_status,
    "backup": cmd_backup, "update": cmd_update, "restore": cmd_restore, "setup-code": cmd_setup_code, "uninstall": cmd_uninstall,
    "owner": cmd_owner, "purge-my-data": cmd_purge_my_data, "begin-anew": cmd_begin_anew,
}  # fmt: skip


def main(argv: list[str], deps: Deps | None = None) -> int:
    deps = deps or Deps()
    if argv[:2] == ["service", "owner"] and (len(argv) != 3 or argv[2].startswith("-")) and argv[2:] not in (["-h"], ["--help"]):
        print(f"crewhub: {OWNER_USAGE}", file=sys.stderr)  # before argparse, which would print an unknown argument (a password) back
        return EXIT_USAGE
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
    try:
        if args.top == "migrate":
            return cmd_adopt(deps, args)
        return COMMANDS[args.cmd](deps, args)
    except Refused as exc:
        print(f"crewhub: {exc}", file=sys.stderr)
        return EXIT_NOT_INSTALLED if "is not installed here" in str(exc) else EXIT_REFUSED
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"crewhub: an error stopped the command ({type(exc).__name__})", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
