"""Exercise a fresh, disposable source installation over real loopback HTTP.

Run after install-source.sh --no-start:
    python3 scripts/smoke_source_install.py --root /tmp/example/install

Creates an owner, a lead registration, a project and a ticket; stops and restarts
the installed launcher and checks persistence. Refuses an existing database.
No agent program is started. Passwords and setup codes stay in process memory.
"""

import argparse
import http.cookiejar
import json
import os
import re
import secrets
import signal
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


class Browser:
    def __init__(self, origin: str):
        self.origin = origin
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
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


def exercise(root: Path):
    require((root / ".crewhub-source-install").is_file(), "not a source installation")
    require(
        not (root / "data/state/crewhub.db").exists(),
        "use a fresh disposable installation",
    )
    config = json.loads((root / "config.json").read_text())
    owner, port = config["owner"], config["port"]
    browser = Browser(f"http://127.0.0.1:{port}")
    password = secrets.token_urlsafe(32)
    server = Server(root)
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
            "PASS: built web/assets, setup, owner session, lead, project, ticket and logout/login"
        )
    finally:
        server.stop(check=sys.exc_info()[0] is None)
    require(not (root / "run/api").exists(), "Ctrl+C left the server socket behind")

    server = Server(root)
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
        browser.cookies.clear()
        browser.json("POST", "/api/auth/login", {"id": owner, "password": password})
        require(
            browser.json("GET", "/api/auth/me")["principal"]["isOwner"] is True,
            "persisted owner cannot sign in",
        )
        print(
            "PASS: clean stop/restart, setup closure, session, project, ticket and account persistence"
        )
    finally:
        server.stop(check=sys.exc_info()[0] is None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    try:
        exercise(args.root.resolve())
    except (SmokeFailure, OSError, ValueError, KeyError) as error:
        print(f"source installation smoke failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
