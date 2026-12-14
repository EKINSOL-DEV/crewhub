"""CL-536 slice 6: the SERVICE profile (crewhub as a user service on Linux/WSL/macOS, no Docker, no
app shell). Design note §6a.

ONE explicit setting decides everything here: `Settings.service_profile` (`CHL_SERVICE_PROFILE=1`,
set only by the service's launcher, which builds the server's environment from scratch). It is NOT
inferred from the Mac app's owner flag (`Settings.owner_from_*`), which also switches on routes the
service must not have; the two profiles are decided in this module and nowhere else.

THE ROUTE TABLE below is the whole contract of the `/api/desktop/*` routes on a service install,
and the tests run over THIS table (every row, every kind of caller): a row is `kept` (the route
exists), `darwin` (it exists on macOS only; elsewhere it answers the fixed 404 `not_supported`) or
`absent` (404 `not_found`), and it is `local` (it is closed on the SHARING listener, whose requests
are told apart by the socket they arrived on, never by the Host header) or not. A path under
`/api/desktop/` that is not in the table is absent. Every refusal is one fixed sentence, never
built from a value.

Who may call a kept route is each handler's own rule, unchanged from the desktop app and stated per
row: the owner's signed-in SESSION (a person, not an agent key, not an admin key, not a terminal
login) with an Origin on a write; `jobs` is read only for any signed-in admin session. The tests
assert the table's `who` against the handlers with one principal of each kind.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from crewhub_loops.settings import Settings

NOT_FOUND = ("not_found", "No such route")
NOT_SUPPORTED = ("not_supported", "This is not available on this system")


@dataclass(frozen=True)
class Row:
    name: str
    methods: frozenset[str]
    pattern: re.Pattern[str]
    kind: str  # "kept", "darwin" or "absent"
    local: bool  # closed (404) on the sharing listener
    who: str  # "admin-session" (read only) or "owner-session" (+ an Origin on every write)


def _row(name: str, methods: str, path: str, kind: str, local: bool, who: str) -> Row:
    return Row(name, frozenset(methods.split()), re.compile(path), kind, local, who)


TABLE: tuple[Row, ...] = (
    _row("jobs", "GET", r"/api/desktop/jobs", "kept", False, "admin-session"),
    _row("command", "GET", r"/api/desktop/command", "kept", True, "owner-session"),
    _row("command-replace", "POST", r"/api/desktop/command/replace", "kept", True, "owner-session"),
    _row("assistant", "GET", r"/api/desktop/assistant", "kept", True, "owner-session"),
    _row("assistant-setup", "POST", r"/api/desktop/assistant/setup", "kept", True, "owner-session"),
    _row(
        "trust-terminal",
        "GET POST",
        r"/api/desktop/trust-terminal",
        "darwin",
        True,
        "owner-session",
    ),
    _row(
        "claude-install",
        "GET POST",
        r"/api/desktop/claude-install",
        "darwin",
        True,
        "owner-session",
    ),
    _row(
        "claude-install-retry",
        "POST",
        r"/api/desktop/claude-install/retry",
        "darwin",
        True,
        "owner-session",
    ),
    _row("lead-plan", "POST", r"/api/desktop/lead/plan", "kept", True, "owner-session"),
    _row("lead", "POST", r"/api/desktop/lead", "kept", True, "owner-session"),
    _row("sharing", "GET PUT", r"/api/desktop/sharing", "kept", True, "owner-session"),
    _row("proof", "POST", r"/api/desktop/proof", "absent", True, "none"),
)
# the service's own first-run route (not a desktop route): the one-time setup code, asked over
# the unix socket by the install command (`setup_code.py`)
SETUP_CODE_PATH = "/api/service/setup-code"
# closed on the sharing listener besides the table's local rows: the first-run routes (no account
# yet means no sharing, and these are local by nature)
ALWAYS_LOCAL = re.compile(r"/api/service(/.*)?|/api/setup(/.*)?")


def is_service(settings: Settings) -> bool:
    return settings.service_profile


def normal(path: str) -> str:
    """The path as the guards compare it: one leading slash, lower case, no trailing slash."""
    return "/" + path.lstrip("/").lower().rstrip("/")


def row_of(path: str, method: str | None = None) -> Row | None:
    """The table row for a path (and a method, when given), or None."""
    path = normal(path)
    for row in TABLE:
        if row.pattern.fullmatch(path) and (method is None or method in row.methods):
            return row
    return None


def decide(path: str, method: str, platform: str) -> tuple[int, str, str] | None:
    """What the service profile does with a request to `path` BEFORE any handler: None = let the
    request through; otherwise (status, code, sentence). Only `/api/desktop/*` is judged here;
    everything else is the ordinary application."""
    path = normal(path)
    if not path.startswith("/api/desktop/") and path != "/api/desktop":
        return None
    for row in TABLE:
        if row.pattern.fullmatch(path):
            if row.kind == "absent":
                return (404, *NOT_FOUND)
            if row.kind == "darwin" and platform != "darwin":
                return (404, *NOT_SUPPORTED)
            if method not in row.methods:
                return None  # the router's own 405
            return None
    return (404, *NOT_FOUND)


def closed_on_sharing(path: str) -> bool:
    """Is this path closed on the sharing listener (404)? Every `local` row of the table, and the
    first-run routes."""
    path = normal(path)
    row = row_of(path)
    if row is not None:
        return row.local
    return bool(ALWAYS_LOCAL.fullmatch(path)) or path.startswith("/api/desktop/")


# ---- the ports guard for the sharing routes
def _service_ports(settings: Settings) -> ModuleType:
    """`clients/service_ports.py` of the INSTALLED release (standard library only; the launcher and
    the install command use the same file). The release folder is the one the launcher proved and
    named in `CHL_SERVICE_RELEASE_DIR`; it is never found from this file's own place (the venv of a
    release holds the server NON-editable, in site-packages, far from the release's `clients/`).
    A folder that is not named, or a guard that is not a plain file of this user, is a refusal."""
    folder = settings.service_release_dir
    if folder == Path() or not folder.is_absolute():
        raise OSError("the release folder is not named")
    path = folder / "clients" / "service_ports.py"
    info = os.lstat(path)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid not in (os.getuid(), 0)
        or info.st_mode & 0o022
    ):
        raise OSError("the port guard is not a plain file of this user")
    name = "service_ports_" + hashlib.sha256(str(path).encode()).hexdigest()[:12]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise OSError("service_ports.py cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def sharing_problems(
    settings: Settings, load: Callable[[Settings], ModuleType] = _service_ports
) -> list[str]:
    """Why sharing cannot be switched on with this main port (the same guard as at install, §2): the
    policy for BOTH ports and the Tailscale Serve mapping. It binds nothing: the main port is the
    API's own and the sharing listener binds itself. An unreadable mapping or an unloadable guard
    is a problem too (fail closed)."""
    try:
        return list(load(settings).ports_ok(settings.port, bind="none", allow_sharing_target=True))
    except Exception:  # noqa: BLE001 - a guard that cannot answer refuses
        return ["the port guard could not be read, so sharing is not switched on"]
