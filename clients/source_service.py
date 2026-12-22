"""macOS LaunchAgent for the local source installation (not the signed service)."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import plistlib
import re
import secrets
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from source_errors import Refused, refuse_half_update, service_plist
from source_runtime import environment, migrate_first, read_config

# A smoke check's random token, passed to every service command it runs.
# Smoke checks and ordinary commands share one ownership record. This guards
# against honest races between commands, not against hostile code.
CLAIM_ENV = "CREWHUB_SERVICE_CLAIM"
CLAIM_FORMAT = re.compile(r"[0-9a-f]{32}")
INSTANCE_ENV = "CREWHUB_SERVICE_INSTANCE"
LIFECYCLE = ("install", "start", "stop", "restart", "uninstall")
LINKED_LOG = "move the service log aside before retrying because it has other hard links"


def checked(path: Path, *, directory: bool = False) -> None:
    """Never follow planted links or replace somebody else's files."""
    if not path.exists() and not path.is_symlink():
        return
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise Refused(
            "repair the unsafe service path by checking links, ownership, permissions and file type"
        )


def folder(path: Path, anchor: Path) -> None:
    checked(anchor, directory=True)
    current = anchor
    for part in path.relative_to(anchor).parts:
        current /= part
        checked(current, directory=True)
        current.mkdir(mode=0o700, exist_ok=True)


def process_running(pid: int | None) -> bool:
    if pid is None:
        return False
    try:
        os.kill(pid, 0)  # probe only; never signal or kill a process by PID
    except ProcessLookupError:
        return False
    except PermissionError as exc:
        raise Refused("cannot confirm that the service process exited") from exc
    return True


@contextlib.contextmanager
def _service_lock(path: Path, *, create: bool):
    """A missing claim lock means no smoke owner. A command lock is mandatory."""
    checked(path)
    flags = os.O_RDWR | os.O_CREAT if create else os.O_RDONLY
    try:
        fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError as exc:
        if not create and isinstance(exc, FileNotFoundError):
            yield True
            return
        raise Refused(
            "check service lock permissions in the installation directory before retrying"
        ) from None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o022
            or info.st_nlink != 1
        ):
            raise Refused(
                "check the service lock's ownership, permissions and links before retrying"
            )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


@contextlib.contextmanager
def command_lock(root: Path):
    """One lifecycle command at a time, held with flock(2) on a lock FILE.

    The kernel releases the lock when the holding process dies, even by
    SIGKILL, so an interrupted command never blocks later ones.
    """
    with _service_lock(root / ".service-command.lock", create=True) as acquired:
        if not acquired:
            raise Refused(
                "wait for another service command to finish before retrying"
            )
        yield


def login_uid() -> int:
    uid = os.getuid()
    if uid == 0:
        raise Refused("run as your logged-in macOS user, without sudo")
    return uid


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Readiness is only the exact loopback endpoint, never a redirect target.
        return None


@contextlib.contextmanager
def installation_interrupts():
    """Turn catchable termination into rollback before the CLI exits."""
    previous = {}

    def interrupted(signum, _frame):
        raise Refused(
            f"service installation interrupted ({signal.Signals(signum).name})"
        )

    try:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            previous[sig] = signal.signal(sig, interrupted)
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


class Service:
    def __init__(self, root: Path, *, config_required: bool = True):
        if sys.platform != "darwin":
            raise Refused("source service installation currently supports macOS only")
        uid = login_uid()
        self.root = root
        self.home = Path.home().resolve()
        checked(root, directory=True)
        checked(root / ".crewhub-source-install")
        if not (root / ".crewhub-source-install").is_file():
            raise Refused("not a source installation")
        checked(root / "config.json")
        self.owner, self.port = (
            read_config(root / "config.json") if config_required else (None, None)
        )
        self.plist = service_plist(root)
        self.label = self.plist.stem
        self.domain = f"gui/{uid}"
        self.target = f"{self.domain}/{self.label}"
        # A copy of the plist kept when a failed start could not unload its job:
        # the autostart plist is removed, but the loaded job stays manageable.
        self.orphan = root / ".service-orphan.plist"
        # Written only by a smoke check's exclusive create: who owns the service.
        self.claim = root / ".service-claim"
        # The smoke check holds flock(2) on this file for its whole run, so a
        # claim is live exactly while that lock is held, whatever the claim holds.
        self.claim_lock = root / ".service-claim.lock"
        self.created = False  # this run published the plist
        # An exclusive install marks the plist it publishes with this value
        # (an environment variable launchctl print reports), so a job loaded
        # from exactly that plist is recognised after a failed bootstrap.
        self.instance = secrets.token_hex(16)
        self.migrate_damaged = False
        self.bootstrapped = False  # this run asked launchd to load the job
        self.logs = root / "logs"
        self.log = self.logs / "service.log"
        self.python = root / "source/services/api/.venv/bin/python"
        self.argv = [
            str(self.python),
            str(root / "source/clients/source_runtime.py"),
            "--root",
            str(root),
            "serve",
        ]

    def call(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/bin/launchctl", *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def require_success(self, *args: str) -> None:
        result = self.call(*args)
        if result.returncode:
            raise Refused(
                f"launchctl {args[0]} failed (exit {result.returncode}), check the service state before retrying"
            )

    def validate_plist(self, *, required: bool = True) -> bool:
        # Check parents as well: a safe final file inside a symlink is not safe.
        for path in (self.home, self.home / "Library", self.plist.parent):
            checked(path, directory=True)
        checked(self.plist)
        if not self.plist.exists():
            if required:
                raise Refused("service is not installed; run crewhub service install")
            return False
        self.check_owned(self.plist)
        return True

    def check_owned(self, path: Path) -> None:
        try:
            data = plistlib.loads(path.read_bytes())
        except (ValueError, plistlib.InvalidFileException) as exc:
            raise Refused("refusing an invalid service plist") from exc
        if (
            not isinstance(data, dict)
            or data.get("Label") != self.label
            or data.get("CrewHubSourceRoot") != str(self.root)
            or data.get("ProgramArguments") != self.argv
        ):
            raise Refused("refusing a service plist belonging to another installation")

    def orphaned(self) -> bool:
        """True when a failed start left its job loaded after removing the plist."""
        checked(self.orphan)
        if not self.orphan.exists():
            return False
        self.check_owned(self.orphan)
        return True

    def keep_orphan_record(self) -> bool:
        """Record the plist of a job that stays loaded; True once it verifies."""
        try:
            fd, tmp = tempfile.mkstemp(prefix=".service-orphan-", dir=self.root)
            try:
                with os.fdopen(fd, "wb") as output:
                    output.write(self.plist.read_bytes())
                with contextlib.suppress(FileExistsError):
                    os.link(tmp, self.orphan)  # never replaces an existing record
            finally:
                Path(tmp).unlink(missing_ok=True)
            return self.orphaned()
        except (OSError, Refused) as error:
            print(
                f"crewhub: could not record the still-loaded job: {error}",
                file=sys.stderr,
            )
            return False

    def clear_orphan_record(self) -> None:
        checked(self.orphan)
        self.orphan.unlink(missing_ok=True)

    def refuse_orphan(self) -> None:
        if self.orphaned():
            raise Refused(
                "a job from a failed start is still recorded; run crewhub service uninstall first"
            )

    def loaded(self) -> str | None:
        result = self.call("print", self.target)
        if result.returncode == 113:  # launchctl's explicit 'no such service'
            return None
        if result.returncode:
            raise Refused(
                f"cannot determine service state (launchctl exit {result.returncode}), retry from your macOS login session"
            )
        # The plist, or the record of a job whose plist a failed start removed.
        if not self.validate_plist(required=False) and not self.orphaned():
            raise Refused("service is not installed; run crewhub service install")
        match = re.search(r"^\s*path = (.+?)\s*$", result.stdout, re.MULTILINE)
        if not match or Path(match[1]).resolve() != self.plist.resolve():
            raise Refused(
                "loaded agent belongs to another plist; nothing was started or stopped"
            )
        return result.stdout

    def read_claim(self) -> bytes | None:
        # Bytes, never decoded: any content, even invalid UTF-8, is a claim
        # whose liveness the lock decides; only an exact match is ours.
        checked(self.claim)
        if not self.claim.exists():
            return None
        fd = os.open(self.claim, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as source:
            return source.read(64).strip()

    def claim_released(self):
        """Under the command lock, probe the smoke lock without creating it."""
        return _service_lock(self.claim_lock, create=False)

    def publish_claim(self, token: str) -> None:
        # Written whole under a private name, then linked: never an empty claim.
        fd, tmp = tempfile.mkstemp(prefix=".service-claim-", dir=self.root)
        try:
            with os.fdopen(fd, "w") as output:
                output.write(token + "\n")
            os.link(tmp, self.claim)  # EEXIST rather than replace another claim
        finally:
            Path(tmp).unlink(missing_ok=True)

    def require_idle_claim(self, *, discard_stale: bool = False) -> None:
        """The smoke lock covers the gap before the claim is published too."""
        with self.claim_released() as released:
            if not released:
                raise Refused(
                    "a running smoke check owns this service, so wait for it to finish before retrying"
                )
            # Only an ordinary lifecycle command under command_lock clears stale
            # claims, including malformed ones. The installer's probe never does.
            if self.read_claim() is not None and discard_stale:
                self.claim.unlink()

    def require_smoke_lock(self) -> None:
        with self.claim_released() as released:
            if released:
                raise Refused("restart the smoke check to acquire a live smoke check lock")

    def authorize(self, token: str | None, *, create: bool) -> None:
        """Let a lifecycle command act only on a service its caller may own.

        A smoke check (token) creates its own service exclusively and then
        touches only that one; an ordinary command (no token) never touches a
        service a running smoke check created. Called under command_lock.
        """
        if token is None:
            self.require_idle_claim(discard_stale=True)
            return
        if not CLAIM_FORMAT.fullmatch(token):
            raise Refused(f"restart the smoke check to provide a valid {CLAIM_ENV}")
        held = self.read_claim()
        if not create:
            if held != token.encode():
                raise Refused(
                    "use a fresh installation because this service was not created by this smoke check"
                )
            return
        if (
            held is not None
            or self.validate_plist(required=False)
            or self.orphaned()
            or self.loaded() is not None
        ):
            raise Refused(
                "use a fresh installation because a smoke check only creates a new service"
            )
        self.publish_claim(token)

    def healthy(self) -> bool:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect()
        )
        try:
            with opener.open(
                f"http://127.0.0.1:{self.port}/api/health", timeout=2
            ) as response:
                return json.load(response).get("ok") is True
        except (OSError, ValueError):
            return False

    def wait_ready(self) -> None:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            shown = self.loaded()
            if (
                shown
                and re.search(r"^\s*pid = [1-9][0-9]*\s*$", shown, re.MULTILINE)
                and self.healthy()
            ):
                return
            time.sleep(0.25)
        raise Refused(
            "inspect the service log because the service did not become healthy"
        )

    def check_stopped(self, token: str | None = None) -> None:
        self.check_log_links()
        self.require_idle_claim()
        if token is not None:
            self.authorize(token, create=False)
        self.validate_plist(required=False)
        if self.loaded() is not None:
            raise Refused(
                "from the installation directory, stop this service before rebuilding by running "
                "/usr/bin/python3 -E -s -B source/clients/source_runtime.py --root . service stop"
            )

    def check_log_links(self) -> None:
        """Refuse a hard-linked log before any launchctl call or mode change."""
        try:
            info = self.log.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise Refused(LINKED_LOG)

    def prepare_logs(self) -> None:
        folder(self.logs, self.root)
        # Existing owned logs must be private too; creation modes alone do not
        # tighten a directory/file left by an earlier installation.
        directory = os.open(self.logs, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if os.fstat(directory).st_uid != os.getuid():
                raise Refused("unsafe service log directory")
            os.fchmod(directory, 0o700)
        finally:
            os.close(directory)
        checked(self.log)
        # launchd must not create a log through a planted symbolic link.
        fd = os.open(
            self.log, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600
        )
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise Refused("unsafe service log")
            # A second name for the same file would get its mode changed and
            # launchd's output appended; refuse before fchmod touches it.
            if info.st_nlink != 1:
                raise Refused(LINKED_LOG)
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)

    def migrate_first(self) -> None:
        migrate_first(
            environment(self.root, self.owner, self.port), damaged=self.migrate_damaged
        )

    def install(self, *, exclusive: bool = False) -> None:
        """Install and start; exclusive (a smoke check) only ever creates.

        In exclusive mode a plist or job that exists, or appears before this
        run loads its own, is refused and never adopted, replaced or stopped.
        """
        self.check_log_links()
        self.refuse_orphan()
        existed = self.validate_plist(required=False)
        if exclusive and existed:
            raise Refused("use a fresh smoke installation because a plist exists")
        if self.loaded() is not None:
            if exclusive:
                raise Refused(
                    "use a fresh smoke installation because a job is loaded"
                )
            self.prepare_logs()
            self.wait_ready()
            return
        self.require_success("print", self.domain)
        if (
            not self.python.is_file()
            or not (self.root / "source/apps/web/dist/index.html").is_file()
        ):
            raise Refused(
                "installed Python or built web app is missing; rerun the installer"
            )
        folder(self.plist.parent, self.home)
        self.prepare_logs()
        data = {
            "Label": self.label,
            "CrewHubSourceRoot": str(self.root),
            "ProgramArguments": self.argv,
            "WorkingDirectory": str(self.root),
            "EnvironmentVariables": {
                "HOME": str(self.home),
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "PYTHONUNBUFFERED": "1",
                **({INSTANCE_ENV: self.instance} if exclusive else {}),
            },
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 10,
            "ExitTimeOut": 30,
            "Umask": 0o077,
            "StandardOutPath": str(self.log),
            "StandardErrorPath": str(self.log),
        }
        self.created = self.bootstrapped = False
        with installation_interrupts():
            try:
                fd, tmp = tempfile.mkstemp(prefix=".crewhub-", dir=self.plist.parent)
                try:
                    with os.fdopen(fd, "wb") as output:
                        plistlib.dump(data, output)
                    if not exclusive and self.validate_plist(required=False):
                        os.replace(tmp, self.plist)
                    else:
                        # A new plist is an exclusive create: link(2) fails with
                        # EEXIST rather than replace one that appeared meanwhile.
                        os.link(tmp, self.plist)
                    self.created = True
                finally:
                    Path(tmp).unlink(missing_ok=True)
                if exclusive:
                    self.start(exclusive=True)
                else:
                    self.start()
            except BaseException:
                # Never stop what this run did not publish (or, exclusive: load).
                if not self.created or (exclusive and not self.bootstrapped):
                    if self.created:
                        self.remove_plist_unless_loaded()
                    raise
                unloaded = False
                try:
                    self.stop()
                    unloaded = True
                except (
                    Refused,
                    OSError,
                    subprocess.SubprocessError,
                    KeyboardInterrupt,
                ) as cleanup_error:
                    # Even a failed bootout must not leave new login autostart.
                    # Retain the original failure, and report a failed unload.
                    print(
                        f"crewhub: startup rollback could not stop the job: {cleanup_error}",
                        file=sys.stderr,
                    )
                finally:
                    if not existed and self.validate_plist(required=False):
                        # Without a usable record, status/stop/uninstall could
                        # not verify a still-loaded job once its plist is gone:
                        # then the plist stays, autostart included.
                        if unloaded or self.keep_orphan_record():
                            self.plist.unlink()
                        else:
                            print(
                                "crewhub: kept the service plist so the still-loaded job "
                                "stays manageable; run crewhub service uninstall",
                                file=sys.stderr,
                            )
                raise

    def loaded_from_this_run(self) -> bool:
        """True when the loaded job came from the plist this install published."""
        try:
            shown = self.loaded()
        except (Refused, OSError, subprocess.SubprocessError):
            return False
        marker = rf"^\s*{INSTANCE_ENV} => {self.instance}\s*$"
        return shown is not None and re.search(marker, shown, re.MULTILINE) is not None

    def remove_plist_unless_loaded(self) -> None:
        """Remove our own new plist, but never under a job left running."""
        try:
            if self.validate_plist(required=False) and self.loaded() is None:
                self.plist.unlink()
            return
        except (Refused, OSError, subprocess.SubprocessError):
            pass  # unknown state: keep the plist
        print(
            "crewhub: kept the service plist; a job with this label may be loaded. "
            "Check crewhub service status",
            file=sys.stderr,
        )

    def start(self, *, exclusive: bool = False) -> None:
        self.check_log_links()
        self.refuse_orphan()
        self.validate_plist()
        if self.loaded() is None:
            # Refuse a foreign server before starting an endlessly retrying agent.
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    probe.bind(("127.0.0.1", self.port))
                except OSError as exc:
                    raise Refused(
                        f"cannot listen on port {self.port}; stop the other server first"
                    ) from exc
            self.migrate_first()
            self.prepare_logs()
            self.require_success("enable", self.target)
            try:
                self.require_success("bootstrap", self.domain, str(self.plist))
            except BaseException:
                # Failed, timed out or interrupted: launchd may still have
                # loaded our job. Ask once; only our own marker makes it ours.
                self.bootstrapped = exclusive and self.loaded_from_this_run()
                raise
            self.bootstrapped = True
        elif exclusive:
            raise Refused("use a fresh smoke installation because a job appeared")
        else:
            self.prepare_logs()
        try:
            self.wait_ready()
        except Refused:
            # Stop our newly loaded job on failed startup, retaining the plist/log.
            # A failed unload is reported, but the startup failure stays the error.
            try:
                self.stop()
            except (Refused, OSError, subprocess.SubprocessError) as cleanup_error:
                print(
                    f"crewhub: could not stop the job after the failed start: {cleanup_error}",
                    file=sys.stderr,
                )
            raise
        print(f"CrewHub service running at http://127.0.0.1:{self.port}/")

    def stop(self) -> None:
        self.validate_plist(required=False)
        shown = self.loaded()
        if shown is None:
            self.clear_orphan_record()
            return
        match = re.search(r"^\s*pid = ([1-9][0-9]*)\s*$", shown, re.MULTILINE)
        pid = int(match[1]) if match else None
        self.require_success("bootout", self.target)
        deadline = time.monotonic() + 30
        # bootout can remove the job before the server finishes graceful shutdown.
        # Do not let a restart/rebuild race its database/socket cleanup.
        # Uvicorn re-raises SIGTERM after shutdown; unlike Ctrl+C this can leave
        # an unbound socket file. The API safely validates/clears it next start.
        # Wait for the process, never unlink a socket to manufacture a stopped state.
        while self.loaded() is not None or process_running(pid):
            if time.monotonic() >= deadline:
                raise Refused(
                    "service did not finish shutting down; do not rebuild or remove its files"
                )
            time.sleep(0.25)
        self.clear_orphan_record()

    def status(self) -> int:
        self.validate_plist(required=False)
        shown = self.loaded()
        if shown is None:
            print(
                "Service stopped (installed; starts at login)."
                if self.plist.exists()
                else "Service not installed."
            )
            return 1
        if not self.plist.exists():
            print(
                "Service loaded, but its autostart plist was removed after a failed start;"
                " run crewhub service uninstall."
            )
            return 1
        if (
            re.search(r"^\s*pid = [1-9][0-9]*\s*$", shown, re.MULTILINE)
            and self.healthy()
        ):
            print(f"Service running: http://127.0.0.1:{self.port}/\nLog: {self.log}")
            return 0
        print(f"Service loaded but unhealthy. Inspect {self.log}")
        return 1


def main(root: Path, argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "install",
            "start",
            "stop",
            "restart",
            "status",
            "logs",
            "uninstall",
            "check-stopped",
        ),
    )
    parser.add_argument(
        "--follow", "-f", action="store_true", help="follow service logs"
    )
    parser.add_argument("--migrate-damaged", action="store_true", help=argparse.SUPPRESS)
    # Older launchers reject these options instead of silently doing less.
    parser.add_argument("--require-claim", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--check-ownership",
        action="store_true",
        help="confirm ownership checks on a successful check-stopped",
    )
    args = parser.parse_args(argv)
    token = os.environ.get(CLAIM_ENV) or None
    if args.require_claim and (
        args.action != "install" or not CLAIM_FORMAT.fullmatch(token or "")
    ):
        raise Refused(f"use --require-claim only for service install with a valid {CLAIM_ENV}")
    if args.check_ownership and args.action != "check-stopped":
        raise Refused("use --check-ownership only with service check-stopped")
    service = Service(root, config_required=args.action not in ("check-stopped", "stop"))
    service.migrate_damaged = args.migrate_damaged
    if args.action == "check-stopped":
        try:
            with command_lock(root):
                service.check_stopped(token)
        except (OSError, subprocess.SubprocessError):
            raise Refused(
                "check installation permissions and retry from your macOS login session"
            ) from None
        if args.check_ownership:
            print("crewhub-ownership-ok")
        return 0
    if (
        args.action in ("install", "start", "restart")
        and (root / ".install-lock").exists()
    ):
        raise Refused("installation is being rebuilt; wait for the installer to finish")
    if args.action in ("install", "start", "restart"):
        refuse_half_update(root, service=True)
        service.check_log_links()  # before any launchctl call, lock or stop
    if args.action == "status":
        return service.status()
    if args.action == "logs":
        if not service.validate_plist(required=False) and not service.orphaned():
            service.validate_plist()
        checked(service.logs, directory=True)
        checked(service.log)
        return subprocess.call(
            [
                "/usr/bin/tail",
                "-n",
                "100",
                *(["-f"] if args.follow else []),
                str(service.log),
            ]
        )
    # As in the smoke script, take the command lock before probing the claim lock.
    with command_lock(root):
        # Recheck after taking the service lock: the installer may have acquired
        # its build lock between the first check and this one.
        if (
            args.action in ("install", "start", "restart")
            and (root / ".install-lock").exists()
        ):
            raise Refused(
                "installation is being rebuilt; wait for the installer to finish"
            )
        if args.action in LIFECYCLE:
            if args.require_claim:
                service.require_smoke_lock()
            service.authorize(token, create=args.action == "install")
        if args.action == "install":
            try:
                service.install(exclusive=token is not None)
            except BaseException:
                # The claim covers only a job this claim's own bootstrap loaded.
                # Without that (nothing published, or a bootstrap that failed
                # because a job appeared from elsewhere), no claim of ours stays,
                # so no claimed stop or uninstall can reach that job.
                if token is not None and not service.bootstrapped:
                    service.claim.unlink(missing_ok=True)
                raise
        elif args.action == "start":
            service.start()
        elif args.action == "restart":
            service.stop()
            service.start()
        elif args.action == "stop":
            service.stop()
            print(
                "Service stopped; starts again at next login. Use uninstall to disable autostart."
            )
        elif args.action == "uninstall":
            service.stop()
            service.validate_plist(required=False)
            service.plist.unlink(missing_ok=True)
            if token is not None:
                service.claim.unlink(missing_ok=True)
            print(
                "Service removed. Configuration, accounts, uploads and source are retained."
            )
    if args.action == "install":
        if sys.stdout.isatty():
            # Only the interactive caller receives a code, never launchd's logs.
            result = subprocess.run([str(root / "crewhub"), "setup-code"], check=False)
            if result.returncode not in (0, 3):
                return result.returncode
        else:
            print(f'For the first-account code, run: "{root}/crewhub" setup-code')
    return 0
