"""Exercise a fresh, disposable source installation over real loopback HTTP.

Create a private disposable parent with mktemp -d /tmp/chl-ci.XXXXXXXX,
then run install-source.sh --dir "$parent/install" --no-start. Run:
    python3 scripts/smoke_source_install.py --root "$parent/install" [--service]

Both modes refuse any existing application state or service. Service mode starts
its own service; do not run the installer with --service before this test.

Creates an owner, a lead registration, a project and a ticket; checks that the project
roles are on; stops and restarts the installed launcher and checks persistence.
Refuses an existing database. No agent program is started. Passwords and setup codes stay in process memory.
"""

import argparse
import contextlib
import fcntl
import hashlib
import http.cookiejar
import json
import os
import re
import secrets
import signal
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path


class SmokeFailure(Exception):
    """A check failed; the diagnostic never needs request bodies or credentials."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)


def require_fresh(root: Path, *, service=False) -> None:
    """All checks are read-only; a normal installation is never a smoke target."""
    parent = root.parent
    require(
        root.name == "install"
        and parent.parent == Path("/tmp").resolve()
        and re.fullmatch(r"chl-ci\.[A-Za-z0-9_-]{6,}", parent.name) is not None,
        "use a disposable /tmp/chl-ci.<random>/install from mktemp, not a normal installation",
    )
    for path in (parent, root):
        info = path.lstat()
        require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077,
            "disposable installation and parent must be owned private directories",
        )
    marker = root / ".crewhub-source-install"
    require(marker.is_file() and not marker.is_symlink(), "not a source installation")
    require(not (root / ".install-lock").exists(), "installation is still in progress")
    claim = root / ".service-claim"
    require(
        not claim.exists() and not claim.is_symlink(),
        "This service is already claimed, so retry with a fresh disposable installation.",
    )
    if service:
        orphan = root / ".service-orphan.plist"
        require(
            not orphan.exists() and not orphan.is_symlink(),
            "use a fresh disposable installation without a leftover service registration",
        )
    # Include setup tokens, WAL files, uploads, sockets and previous logs, not just
    # the main database. Even an unfinished first-account setup is real state.
    for name in ("data", "run", "logs"):
        path = root / name
        require(
            not path.is_symlink()
            and (not path.exists() or path.is_dir() and not any(path.iterdir())),
            "use a fresh disposable installation without data, setup state or logs",
        )
    if sys.platform == "darwin":
        label = (
            "dev.crewhub.source." + hashlib.sha256(os.fsencode(root)).hexdigest()[:16]
        )
        plist = Path.home() / "Library/LaunchAgents" / f"{label}.plist"
        require(
            not plist.exists() and not plist.is_symlink(),
            "existing service plist; nothing changed",
        )
        state = subprocess.run(
            ["/bin/launchctl", "print", f"gui/{os.getuid()}/{label}"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        require(
            state.returncode == 113,
            "existing or unknown service state; nothing changed",
        )


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Browser:
    def __init__(self, origin: str):
        self.origin = origin
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            NoRedirect(),
            urllib.request.HTTPCookieProcessor(self.cookies),
        )

    def request(self, method: str, path: str, body=None, *, expected=200):
        headers = {"Origin": self.origin}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.origin + path, data=data, headers=headers, method=method
        )
        try:
            response = self.opener.open(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            status, content = response.status, response.read()
        require(
            status == expected, f"{method} {path}: expected {expected}, got {status}"
        )
        return content

    def json(self, method: str, path: str, body=None, *, expected=200):
        return json.loads(self.request(method, path, body, expected=expected))


class Server:
    def __init__(self, root: Path):
        self.process = subprocess.Popen(
            [str(root / "crewhub"), "start"],
            cwd=root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            start_new_session=True,
        )
        self.lines = deque(maxlen=80)
        self.token = None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        assert self.process.stdout is not None
        for line in self.process.stdout:
            match = re.search(r"\bchs_[A-Za-z0-9_-]{43}\b", line)
            if match:
                self.token = match.group()
            # Keep diagnostics in memory. Never print the setup code.
            self.lines.append(
                re.sub(r"\bchs_[A-Za-z0-9_-]{43}\b", "[setup code]", line)
            )

    def ready(self, browser: Browser):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                self.reader.join(timeout=1)
                detail = "".join(list(self.lines)[-12:]).strip()
                raise SmokeFailure(
                    f"installed launcher exited with {self.process.returncode}:\n{detail}"
                )
            try:
                if browser.json("GET", "/api/health").get("ok") is True:
                    return
            except (OSError, ValueError, SmokeFailure):
                pass
            time.sleep(0.2)
        raise SmokeFailure("installed server did not become healthy within 60 seconds")

    def stop(self, *, check=True):
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGINT)
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=5)
                if check:
                    raise SmokeFailure(
                        "server did not stop within 15 seconds after Ctrl+C"
                    )
        self.reader.join(timeout=3)
        if self.process.stdout is not None:
            self.process.stdout.close()
        if check:
            require(
                self.process.returncode in (0, -signal.SIGINT, 130),
                "server stopped abnormally",
            )


@contextlib.contextmanager
def service_lock(path: Path, busy: str):
    """Match the CLI lock protocol without importing code from the tested checkout."""
    fd = None
    try:
        try:
            flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(path, flags, 0o600)
            info = os.fstat(fd)
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and not info.st_mode & 0o022
                and info.st_nlink == 1,
                "use a fresh disposable installation with safe service locks",
            )
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SmokeFailure(busy) from None
        except OSError:
            raise SmokeFailure(
                "cannot lock the service safely, retry with a fresh disposable installation"
            ) from None
        yield
    finally:
        if fd is not None:
            os.close(fd)


class ServiceServer:
    """The real launchd service; commands return while the server keeps running."""

    def __init__(self, root: Path):
        self.root = root
        self.install_attempted = False
        self.token = None
        # Every service command carries this claim. The CLI creates the service
        # exclusively for it and refuses it any service it did not create.
        self.claim = secrets.token_hex(16)
        # An ordinary install may have passed its last claim probe. Take its command
        # lock first, claim the run and recheck what that install could have created.
        with contextlib.ExitStack() as held:
            with service_lock(
                root / ".service-command.lock",
                "wait for the running service command to finish before retrying",
            ):
                held.enter_context(
                    service_lock(
                        root / ".service-claim.lock",
                        "wait for the other smoke check to finish before retrying",
                    )
                )
                require_fresh(root, service=True)
            # Every lifecycle command needs the command lock itself. Keep only the
            # claim lock through cleanup, including a failed install or setup.
            self.locks = held.pop_all()

    def release(self):
        self.locks.close()

    def start(self):
        if self.install_attempted:
            self.command("start")
        else:
            # Set before the subprocess: install can create a plist and then fail.
            self.install_attempted = True
            self.command("install")
            # Even a successful install must prove ownership before setup.
            require(
                self.owns_service(),
                "service install did not record this smoke check's claim; "
                "nothing is stopped or removed. Check "
                "crewhub service status and uninstall it yourself if it is the test's",
            )
        code = subprocess.run(
            [str(self.root / "crewhub"), "setup-code"],
            capture_output=True,
            text=True,
            check=False,
        )
        require(code.returncode in (0, 3), "setup-code failed")
        match = re.search(r"\bchs_[A-Za-z0-9_-]{43}\b", code.stdout)
        self.token = match.group() if match else None
        return self

    def owns_service(self):
        claim = self.root / ".service-claim"
        try:
            fd = os.open(claim, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return False
        with os.fdopen(fd) as source:
            return source.read(64).strip() == self.claim

    def cleanup(self):
        # Only a service this run's install created: an install refused because
        # another command created one first leaves no claim with this token.
        # The CLI checks the claim again before it removes anything.
        if self.install_attempted and self.owns_service():
            self.command("uninstall")
        elif self.install_attempted:
            # Unknown ownership (for example the ownership probe itself failed):
            # never stop what this run cannot prove is its own; say what may remain.
            print(
                "smoke: A service job may still be running without a verified claim, "
                "so run ./crewhub service uninstall from the installation directory "
                "only after confirming it belongs to this run.",
                file=sys.stderr,
            )

    def command(self, action, *, check=True):
        args = [str(self.root / "crewhub"), "service", action]
        if action == "install":
            # Older launchers ignore the claim environment variable but reject
            # an unknown option before they can install or adopt a service.
            args.append("--require-claim")
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=100,
            check=False,
            env={**os.environ, "CREWHUB_SERVICE_CLAIM": self.claim},
        )
        if check:
            require(
                result.returncode == 0,
                f"service {action} failed (exit {result.returncode}), "
                "so check the service status and retry with a fresh disposable installation.",
            )
        return result

    def ready(self, browser):
        self.command("status")
        require(
            browser.json("GET", "/api/health").get("ok") is True,
            "service is not healthy",
        )

    def stop(self, *, check=True):
        self.command("stop", check=check)


def exercise(root: Path, *, service=False):
    root = root.resolve()
    require_fresh(root, service=service)
    lock = root / ".smoke-lock"
    lock.mkdir(mode=0o700)  # another smoke run may have claimed this fresh root
    service_server = None
    try:
        original_config = (root / "config.json").read_bytes()
        if service:
            service_server = ServiceServer(root)  # rechecks under both locks
        else:
            require_fresh(root)  # recheck after acquiring the exclusive test lock
        try:
            exercise_fresh(root, service_server=service_server)
        finally:
            # Encloses install AND setup-code, including either failing midway.
            if service_server is not None:
                service_server.cleanup()
        if service_server is not None:
            # Keep the claim through the final read. Exit 1 alone can also mean
            # stopped, unhealthy or an unknown manager state.
            status = service_server.command("status", check=False)
            require(
                status.returncode == 1
                and status.stdout.strip() == "Service not installed.",
                "the service is still installed or its state is unknown after uninstall",
            )
            require(
                (root / "config.json").read_bytes() == original_config
                and (root / "data/state/crewhub.db").is_file(),
                "uninstall removed config or database",
            )
            print("PASS: service uninstall retains configuration and database")
    finally:
        try:
            if service_server is not None:
                service_server.release()
        finally:
            lock.rmdir()


def require_roles_on(browser: Browser, where: str) -> None:
    """A new installation starts with the project roles On, and every project has its roles."""
    state = browser.json("GET", "/api/access/state?missing=true")
    require(state["position"] == "on", f"the project roles are not on in {where}")
    require(
        "first_version" not in [row["id"] for row in state["missing"]],
        f"a project has no roles yet in {where}",
    )


def exercise_fresh(root: Path, *, service_server=None):
    service = service_server is not None
    config = json.loads((root / "config.json").read_text())
    owner, port = config["owner"], config["port"]
    browser = Browser(f"http://127.0.0.1:{port}")
    password = secrets.token_urlsafe(32)
    factory = (lambda _root: service_server.start()) if service else Server
    server = factory(root)
    try:
        server.ready(browser)
        require(server.token is not None, "fresh start did not print a setup code")
        page = browser.request("GET", "/setup").decode()
        require("<html" in page.lower(), "built setup page was not served")
        assets = re.findall(r'(?:src|href)="(/assets/[^"?#]+\.(?:js|css))"', page)
        require(bool(assets), "built page references no JavaScript/CSS assets")
        for asset in assets:
            content = browser.request("GET", asset)
            require(
                bool(content) and not content.lstrip().startswith(b"<!doctype"),
                "missing built asset",
            )
        require(
            browser.json("GET", "/api/setup/status")["needsSetup"] is True,
            "setup is not open",
        )
        browser.json(
            "POST",
            "/api/setup/admin",
            {
                "token": server.token,
                "id": owner,
                "name": "Smoke Owner",
                "password": password,
            },
            expected=201,
        )
        require(
            browser.json("GET", "/api/setup/status")["needsSetup"] is False,
            "setup did not close",
        )
        principal = browser.json("GET", "/api/auth/me")["principal"]
        require(
            principal["id"] == owner and principal["isOwner"] is True,
            "owner session was not created",
        )
        browser.json(
            "POST",
            "/api/setup/lead",
            {"name": "smoke-lead", "session": "default"},
            expected=201,
        )
        browser.json(
            "POST",
            "/api/projects",
            {
                "slug": "smoke",
                "key": "SMK",
                "name": "Smoke project",
                "leadId": "smoke-lead",
            },
            expected=201,
        )
        require_roles_on(browser, "a new installation")
        ticket = browser.json(
            "POST",
            "/api/tickets",
            {
                "project": "smoke",
                "title": "First installed ticket",
                "bodyMarkdown": "Retain after restart.",
            },
            expected=201,
        )["ticket"]
        key = ticket["key"]
        require(
            browser.json("GET", f"/api/tickets/{key}")["ticket"]["title"]
            == ticket["title"],
            "ticket read failed",
        )
        require(
            len(browser.json("GET", "/api/tickets?project=smoke")["tickets"]) == 1,
            "ticket list did not retain the created ticket",
        )
        browser.request("POST", "/api/auth/logout", expected=204)
        browser.request("GET", "/api/auth/me", expected=401)
        browser.json("POST", "/api/auth/login", {"id": owner, "password": password})
        print(
            "PASS: built web/assets, setup, owner session, lead, project, ticket and logout/login; "
            "the project roles are on"
        )
    finally:
        server.stop(check=sys.exc_info()[0] is None)
    if service:
        try:
            browser.request("GET", "/api/health")
        except OSError:
            pass
        else:
            raise SmokeFailure("stopped service still answers HTTP requests")
    else:
        require(
            not (root / "run/api").exists(), "stopping left the server socket behind"
        )

    server = factory(root)
    try:
        server.ready(browser)
        require(server.token is None, "restart issued a code after setup was completed")
        require(
            browser.json("GET", "/api/setup/status")["needsSetup"] is False,
            "restart reopened setup",
        )
        # A browser cookie and the account survive an actual process restart.
        require(
            browser.json("GET", "/api/auth/me")["principal"]["id"] == owner,
            "session did not survive restart",
        )
        require(
            browser.json("GET", "/api/projects/smoke")["project"]["name"]
            == "Smoke project",
            "project did not survive restart",
        )
        require(
            browser.json("GET", f"/api/tickets/{key}")["ticket"]["title"]
            == ticket["title"],
            "ticket did not survive restart",
        )
        require_roles_on(browser, "the restarted server")
        browser.cookies.clear()
        browser.json("POST", "/api/auth/login", {"id": owner, "password": password})
        require(
            browser.json("GET", "/api/auth/me")["principal"]["isOwner"] is True,
            "persisted owner cannot sign in",
        )
        if service:
            server.command("restart")
            server.ready(browser)
            require(
                browser.json("GET", "/api/auth/me")["principal"]["isOwner"] is True,
                "service restart lost the account",
            )
            server.command("logs")
            require(
                not re.search(
                    r"\bchs_[A-Za-z0-9_-]{43}\b",
                    (root / "logs/service.log").read_text(),
                ),
                "setup code leaked into service logs",
            )
            print(
                "PASS: launchd install/status/stop/start/restart/logs; no setup codes in logs"
            )
        print(
            "PASS: clean stop/restart, setup closure, session, project, ticket and account persistence"
        )
    finally:
        server.stop(check=sys.exc_info()[0] is None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument(
        "--service", action="store_true", help="exercise the real macOS LaunchAgent"
    )
    args = parser.parse_args()

    def interrupted(signum, _frame):
        raise SmokeFailure(f"interrupted by signal {signum}")

    previous = {
        sig: signal.signal(sig, interrupted) for sig in (signal.SIGTERM, signal.SIGHUP)
    }
    try:
        exercise(args.root.resolve(), service=args.service)
    except (SmokeFailure, OSError, ValueError, KeyError) as error:
        print(f"source installation smoke failed: {error}", file=sys.stderr)
        return 1
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
