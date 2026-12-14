#!/usr/bin/env python3
"""A THROWAWAY dev API with seeded data, for before/after screenshots (CL-620 (a)).

    seed.py up --dir <NEW folder> [--world board|admin|onboarding] [--port 47401]

`up` runs in the FOREGROUND and holds its own server: it makes <dir> (a NEW folder whose parent
exists, mode 0700), starts the REAL API there as its own child, makes the first owner with the
one-time setup token, seeds a world through the public API only, writes <dir>/ready, prints the URL
and the cookie's path (never the cookie), and waits. It ends when the server exits, or when the
script itself gets Ctrl-C, SIGTERM or SIGHUP: it then stops ITS OWN server and nothing else.

Run it in the background and stop it by its own pid, the one the shell gave you:

    seed.py up --dir <new folder> > <log> 2>&1 &  echo $! > <pidfile>   # wait for <dir>/ready
    kill $(cat <pidfile>)                                              # the script stops its server

There is no `down` command and no pid file: nothing in this script signals a process it did not
start itself. The server is signalled only through the pidfd opened right after its own spawn
(`os.pidfd_open(proc.pid)`), then `Popen.wait` (SIGTERM, 10 s, SIGKILL). The one other road: if that
pidfd cannot be opened, nothing is seeded and `Popen.kill` stops the child at once. It is the same
child (the `Popen` object of the spawn, not yet waited for, so its pid cannot belong to anyone else),
never a pid number from a file, a name or a pattern. Once the stop begins, further Ctrl-C, SIGTERM and
SIGHUP are ignored, so nothing can cut it short. The folder is left for you
to delete by its literal path; this script never removes anything.

Safety, all checked before anything is created or started (a failed check stops with one line):
- the final server environment and every command line are refused when any value holds the port 8091
  or 9443, the path /run/crewhub-loops, the live data folder (`~/Work/crewhub-loops-data`, or any value
  with that name in it), the production container's paths (/state, /data/uploads, /run/secrets, /inv),
  the docker volumes, or a secrets folder (see FORBIDDEN_* and `secrets_folders` below for the source of each);
  the live files themselves are never opened or looked at;
- the API's port is 47401 or 47402 and free, and the web's port beside it (47402 or 47403) is free too;
  every other port is refused;
- every path the server is told about lies inside <dir>: state, database, uploads, home, the plugin
  secrets key, the links secrets folder, the inventory folder. Three exceptions, none of them a host
  or production path: the Unix socket, whose path is too long for <dir> when the scratch folder is
  deep, goes in a NEW private folder (0700) under $XDG_RUNTIME_DIR (saved in <dir>/socket-dir and
  printed); and the repo's own read-only code and config the server reads (`config/generic`,
  `plugins`, `skills`);
- the server gets a fresh environment (no CREWHUB_*, no inherited CHL_*) and its own HOME;
- the parent's own requests ignore any proxy; the owner's password and the setup token live in memory
  only and are never printed or logged; the owner's session cookie is written to <dir>/session.cookie
  (mode 0600) for the screenshot run and is never printed.

World `board`: the board of the project "acme-cards" (nine tickets in the five columns, labels,
priorities, assignees, one ticket waiting on the owner), like the web mock's `board-` world, and
what the owner's session alone can make through the public API on top of it (WORLD_STEPS, a list of
calls: nothing written to a database, no route of its own, no key made). Inventory of the steps:
INVENTORY board: project 2, ticket 7, subtask 3, comment 3, link 2, feature 2, milestone 1, archive 1, release 1, report 1, chat 1.
(The nine tickets, the labels, the member and the first lead are made before the steps. The two feature
steps switch the project "acme-cards"'s milestones and releases features on, for that project only. The release makes
a delivery to the project's lead inside THIS throwaway server: nothing runs there to carry it, so it
stays a row in the seed's own database. An agent's side (a lead's reply, a pending request, a
question card) and the team rows (a host's report) are not made.)
World `admin` (CL-620 (d)): the settings and automation screens, on a server with the first lead and the project
"acme-cards" only (ADMIN_STEPS, the same kind of list). Inventory:
INVENTORY admin: agent 3, label 5, repo 2, rule 2, feature 5, setting 2, automation 2, task 2.
(The three agents are ROWS ONLY: a lead, a probe and an external reader bot. No step calls a keys route, reads a key or
keeps an answer, so no key is made, seen or printed; the owner makes one in the web when he wants one. The five feature steps
are switches of THIS throwaway server only: the project "acme-cards"'s watchdog nudge and, as installation flags, lane wakes
"observe", the agent limits (12 in all, 4 builders per lead) and 60 chat messages an hour. Lanes, Claude accounts, tools, the
link types and the model list are not made: no owner route makes them; the server's own lists show.)
World `onboarding` (CL-620 (e)): a fresh install after the first sign-in: the owner's account and nothing else (no lead, no project, no ticket), so the setup wizard shows its first-run states. ONBOARDING_STEPS is an empty list on purpose.
INVENTORY onboarding: none.
Standard library only; run it with the API's own python (services/api/.venv).
"""

import argparse
import contextlib
import json
import os
import pwd
import re
import secrets
import select
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
API_PYTHON = REPO / "services/api/.venv/bin/python"
PORTS = (
    47401,
    47402,
)  # the API's port; the web's is the next one (47402, or 47403 when the API is on 47402); the web's mock never takes these
OWNER = "alice"
LEAD = "cards-lead"
SESSION_NAME = (
    "acme-shots"  # a herdr session NAME only: nothing is started or contacted
)
COOKIE = "chl_session"
SERVE_ARGV = [str(API_PYTHON), "-m", "crewhub_loops.serve"]
SETUP_ARGV = [str(API_PYTHON), "-m", "crewhub_loops.auth.setup_token"]

# What this script must never be pointed at. Each has its source: READ in the repo, never opened on the host.
FORBIDDEN_PORTS = (
    "8091",
    "9443",
)  # 8091: compose.yaml:72 (CHL_HTTP_PORT default); 9443: docs/deploy.md, docs/tailscale.md:23
FORBIDDEN_FRAGMENTS = (
    "/run/crewhub-loops",  # the socket dir: the socket bind's `target` (and the overlay's default `source`) in compose.yaml and compose.omarchy.yaml
    "crewhub-loops-data",  # the live data folder ~/Work/crewhub-loops-data (state, uploads, run): docs/deploy.md, Host prerequisites
)
FORBIDDEN_PREFIXES = (  # path prefixes (by component) of the production container and its host mounts
    "/state",  # compose.yaml:31, compose.omarchy.yaml:30: the live database lives in <data>/state
    "/data/uploads",  # compose.yaml:32, compose.omarchy.yaml:34
    "/run/secrets",  # compose.omarchy.yaml (secrets mounts), settings.py:43
    "/inv",  # settings.py:169
    "/var/lib/docker",  # the named volumes chl-state / chl-uploads: compose.yaml:31-32
)

# [title, status, priority, assignee, labels, kind, waiting_on] in column order, like the mock's acme-cards.
COLORS = {
    "bug": "coral",
    "export": "tangerine",
    "ui": "mist",
    "perf": "ink",
    "editor": "circle",
}
TICKETS = [
    ("Batch rename in the asset library", "backlog", "low", None, ["ui"], None, None),
    ("Dark mode for the preview pane", "backlog", "normal", "bob", ["ui"], None, None),
    (
        "Import fonts from Google Fonts by name",
        "backlog",
        "low",
        LEAD,
        ["editor"],
        None,
        None,
    ),
    ("Keyboard shortcuts cheat sheet", "planned", "normal", "bob", ["ui"], None, None),
    ("Per-user export defaults", "planned", "normal", LEAD, ["export"], None, None),
    (
        "Undo history survives a page reload",
        "in_progress",
        "high",
        LEAD,
        ["editor"],
        None,
        None,
    ),
    (
        "A customer cannot upload HEIC photos from a phone",
        "in_progress",
        "urgent",
        None,
        ["bug"],
        "bug",
        None,
    ),
    (
        "Export preset for v2.3 drops the bleed on A5 cards",
        "review",
        "high",
        LEAD,
        ["bug", "export", "ui", "perf"],
        "bug",
        OWNER,
    ),
    (
        "Fix horizontal scroll in the sidebar",
        "done",
        "normal",
        "bob",
        ["bug", "ui"],
        None,
        None,
    ),
]


class Stop(Exception):
    """One line to the person who ran the script."""


def check_port(port: int, allowed: tuple[int, ...] = PORTS) -> None:
    if port not in allowed:
        raise Stop(f"port {port} is not one of {', '.join(map(str, allowed))}")
    with socket.socket() as s:
        s.setsockopt(
            socket.SOL_SOCKET, socket.SO_REUSEADDR, 1
        )  # a port in TIME_WAIT is free; one that listens is not
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            raise Stop(f"port {port} is not free") from None


def write_new(path: Path, text: str, mode: int = 0o600) -> None:
    """A NEW file (never an existing one, never through a symlink), readable by this user only."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def refuse_forbidden(env: Mapping[str, str], *commands: Sequence[str]) -> None:
    """Refuse, before anything is created or started, when the server's final environment or any
    command line holds a forbidden port, fragment or path prefix (see FORBIDDEN_*). Every path-like
    value is checked as written, normalised (so /run/./crewhub-loops is /run/crewhub-loops) and
    RESOLVED through symlinks (so an alias of the live data folder is the live data folder). Only the
    caller's own given paths are resolved: the live files themselves are never opened."""
    items = [(f"environment {k}", v) for k, v in env.items()]
    items += [("a command line", arg) for argv in commands for arg in argv]
    for where, value in items:
        held = forbidden_in(value)
        if held:
            raise Stop(f"refused: {where} holds {held}")


def forbidden_in(value: str) -> str | None:
    """What a value holds of the forbidden (the port, else a fragment, else a path prefix), or None.
    Checked as written, normalised and resolved through symlinks. Pure: it only reads the given paths."""
    for port in FORBIDDEN_PORTS:
        if re.search(rf"(?<!\d){port}(?!\d)", value):
            return f"the port {port}"
    for spelling in spellings_of(value):
        held = forbidden_in_spelling(spelling)
        if held:
            return held
    return None


def spellings_of(value: str) -> list[str]:
    """The value as written, and each absolute path in it normalised and resolved through symlinks."""
    spellings = [value]
    for piece in re.split(r"[,\s]+", value):
        if piece.startswith("/"):
            spellings += [os.path.normpath(piece), os.path.realpath(piece)]
    return spellings


def secrets_folders() -> list[str]:
    """CL-491 A2, PR 3a: the secrets folders a run must never point into, found at RUN TIME (no folder of a host is written in this file): the folder the
    caller's own environment names (`CREWHUB_SECRETS_DIR`, `CHL_SECRETS_DIR`: a host's `crewhub` wrapper exports its real folder) and the default of every
    platform (`~/.config/crewhub-loops/secrets`, the home from the password database), each as written, normalised and resolved through symlinks."""
    named = [os.environ.get(name, "") for name in ("CREWHUB_SECRETS_DIR", "CHL_SECRETS_DIR")]
    try:
        named.append(os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".config", "crewhub-loops", "secrets"))
    except KeyError:  # a uid with no entry in the password database: no default to protect is known, so nothing is started
        raise Stop("this user has no entry in the password database, so the default secrets folder is not known: run the seed as a user that has one") from None
    return sorted({form for folder in named if folder.startswith("/") for form in (os.path.normpath(folder), os.path.realpath(folder))})


def forbidden_in_spelling(spelling: str) -> str | None:
    for fragment in FORBIDDEN_FRAGMENTS:
        if fragment in spelling:
            return fragment
    if not spelling.startswith("/"):
        return None
    for prefix in FORBIDDEN_PREFIXES:
        if spelling == prefix or spelling.startswith(prefix + "/"):
            return f"a path under {prefix}"
    for folder in secrets_folders():  # said without the folder: it may be a host's own path
        if spelling == folder or spelling.startswith(folder + "/"):
            return "a path in a secrets folder (the caller's CREWHUB_SECRETS_DIR or CHL_SECRETS_DIR, or the default)"
    if spelling.startswith("/etc/") and "secrets" in Path(spelling).parts:  # any secrets folder under /etc, whatever its name
        return "a secrets folder under /etc"
    return None


def stop_own_child(proc: subprocess.Popen, pidfd: int) -> None:
    """Stop the server THIS run spawned, through the pidfd opened right after its spawn: SIGTERM, wait
    up to 10 s, SIGKILL, wait. Nothing else is ever signalled."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if proc.poll() is not None:
            return
        with contextlib.suppress(OSError):
            signal.pidfd_send_signal(pidfd, sig)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=10 if sig == signal.SIGTERM else None)


def inside(root: Path, p: Path) -> Path:
    if not p.resolve().is_relative_to(root.resolve()):
        raise Stop(f"a path outside the folder: {p}")
    return p


def plan(root: Path, port: int) -> tuple[dict[str, str], Path | None]:
    """The server's final environment, and the new folder for its socket when <dir> is too deep for a
    socket path (a Unix socket path is at most ~100 characters; the folder is made later, mode 0700,
    under $XDG_RUNTIME_DIR; when that is not set the run is refused, never a fall-back to /tmp).
    Pure: nothing is created here. The guard has the last word on the result."""
    sock_dir = None
    sock = root / "run/api.sock"
    if len(str(sock)) >= 90:
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        if not runtime:  # no fall-back to a shared folder such as /tmp: the person chooses
            raise Stop("the socket path is too long and XDG_RUNTIME_DIR is not set: choose a shorter --dir")
        sock_dir = Path(runtime) / f"chl-shots-{secrets.token_hex(4)}"
        sock = sock_dir / "api.sock"
    inner = {
        "CHL_STATE_DIR": root / "state",
        "CHL_DB_PATH": root / "state/crewhub.db",
        "CHL_UPLOADS_DIR": root / "uploads",
        "CHL_AGENT_HOME": root / "home",
        "HOME": root / "home",
        # the host's defaults of these three lie outside (/run/secrets, /inv): each goes inside <dir>
        "CHL_PLUGIN_SECRETS_KEY_FILE": root / "secrets/plugin-secrets-key",
        "CHL_LINKS_SECRETS_DIR": root / "secrets",
        "CHL_INVENTORY_DIRS": root / "inv",
    }
    for p in inner.values():
        inside(root, p)
    env = {k: str(v) for k, v in inner.items()}
    env.update(
        {
            "CHL_SOCKET_PATH": str(sock),
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "CHL_CONFIG_DIR": str(
                REPO / "config/generic"
            ),  # one assistant to name: no real names
            "CHL_PLUGINS_DIR": str(REPO / "plugins"),  # the repo's own code, read only
            "CHL_SKILLS_DIR": str(
                REPO / "skills"
            ),  # likewise (else the image's /app/skills)
            "CHL_HOST": "127.0.0.1",
            "CHL_PORT": str(port),
            "CHL_PUBLIC_URL": f"http://127.0.0.1:{port}",
            "CHL_ALLOWED_HOSTS": "127.0.0.1,localhost",
            "CHL_ALLOWED_ORIGINS": f"http://127.0.0.1:{port},http://127.0.0.1:{port + 1}",
            "CHL_COOKIE_SECURE": "false",
            "CHL_OWNER_USER_ID": OWNER,
        }
    )
    refuse_forbidden({**env, "cwd": str(root)}, SERVE_ARGV, SETUP_ARGV)
    return env, sock_dir


# The parent's own requests never go through a proxy (the setup password and the session are in them).
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Api:
    def __init__(self, port: int, cookie: str = "") -> None:
        self.base = f"http://127.0.0.1:{port}"
        self.cookie = cookie

    def call(
        self, method: str, path: str, body: object | None = None
    ) -> tuple[dict, list[str]]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        req.add_header("Origin", self.base)
        if self.cookie:
            req.add_header("Cookie", f"{COOKIE}={self.cookie}")
        try:
            with OPENER.open(req, timeout=20) as r:
                raw, cookies = r.read(), r.headers.get_all("Set-Cookie") or []
        except urllib.error.HTTPError as e:
            detail = ""
            with contextlib.suppress(Exception):  # the status is enough
                detail = str(json.loads(e.read()).get("error", {}).get("code", ""))
            raise Stop(f"{method} {path}: {e.code} {detail}") from None
        return (json.loads(raw) if raw else {}), cookies


def wait_up(api: Api, proc: subprocess.Popen) -> None:
    for _ in range(100):
        if proc.poll() is not None:
            raise Stop("the API stopped while starting; see <dir>/api.log")
        try:
            api.call("GET", "/api/setup/status")
            return
        except Stop:
            raise
        except OSError:
            time.sleep(0.3)
    raise Stop("the API did not answer in 30 s; see <dir>/api.log")


def first_owner(root: Path, env: dict[str, str], api: Api) -> None:
    """The setup token (printed by the API's own helper, read into memory) and the owner's account."""
    out = subprocess.run(
        SETUP_ARGV,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=root,
    )
    token = out.stdout.strip()
    if out.returncode != 0 or not token:
        raise Stop("no setup token (the database is not a fresh one?)")
    password = secrets.token_urlsafe(24)  # kept in memory, never stored or shown
    _, cookies = api.call(
        "POST",
        "/api/setup/admin",
        {"token": token, "id": OWNER, "name": "Alice", "password": password},
    )
    session = next(
        (
            c.split(";")[0].split("=", 1)[1]
            for c in cookies
            if c.startswith(f"{COOKIE}=")
        ),
        "",
    )
    if not session:
        raise Stop("the owner's session cookie did not come back")
    api.cookie = session
    write_new(root / "session.cookie", session)


# -- the board world's steps (CL-620 (c)): DATA, a list of calls the owner's session may make through the public API ------------------------
# (what, METHOD, path, body, save-as). `what` starts with the kind of object and a colon (INVENTORY counts them). `@t7.key` is a field of a made object: a whole-string body value takes its
# real type (a version stays a number), inside a path or a longer string it is its text. `t0`..`t8` are the nine tickets, `today.plus14` a date; `save-as` names the object a step makes.
T_REVIEW, T_PLANNED, T_PROGRESS = "@t7", "@t3", "@t5"
WORLD_STEPS: list[tuple[str, str, str, dict | None, str | None]] = [
    ("project: Acme Routes", "POST", "/api/projects", {"slug": "acme-routes", "key": "RT", "name": "Acme Routes", "leadId": LEAD}, None),
    ("project: Acme Map", "POST", "/api/projects", {"slug": "acme-map", "key": "AM", "name": "Acme Map", "leadId": LEAD}, None),
    ("ticket: Acme Routes weekly sheet", "POST", "/api/tickets", {"project": "acme-routes", "title": "Weekly route sheet for the drivers", "status": "backlog", "priority": "normal"}, None),
    ("ticket: Acme Routes crash", "POST", "/api/tickets", {"project": "acme-routes", "title": "Driver app closes on launch", "status": "in_progress", "priority": "high", "assigneeId": LEAD}, None),
    ("ticket: Acme Map offline tiles", "POST", "/api/tickets", {"project": "acme-map", "title": "Offline tiles for the field map", "status": "planned", "priority": "low"}, None),
    ("subtask: proof colours (in Review, waiting on the owner)", "POST", "/api/tickets", {"project": "acme-cards", "title": "Check the proof colours on the A6 card", "parent": f"{T_REVIEW}.key", "status": "review", "priority": "high", "assigneeId": LEAD, "waitingOnId": OWNER}, None),
    ("subtask: export notes (in Review)", "POST", "/api/tickets", {"project": "acme-cards", "title": "Read the export notes again", "parent": f"{T_REVIEW}.key", "status": "review", "priority": "normal"}, None),
    ("subtask: A5 template (done)", "POST", "/api/tickets", {"project": "acme-cards", "title": "Update the A5 template margins", "parent": f"{T_REVIEW}.key", "status": "done", "priority": "normal", "assigneeId": "bob"}, None),
    ("comment: first", "POST", f"/api/tickets/{T_REVIEW}.key/comments", {"bodyMarkdown": "The bleed is 3 mm on A4 and zero on A5. That is the whole bug."}, "c1"),
    ("comment: reply", "POST", f"/api/tickets/{T_REVIEW}.key/comments", {"bodyMarkdown": "Confirmed on my side: the A5 preset ignores the bleed field.", "parentId": "@c1.id"}, None),
    ("comment: second", "POST", f"/api/tickets/{T_REVIEW}.key/comments", {"bodyMarkdown": "I made a subtask for the proof colours; please look at it before Friday."}, None),
    ("link: review ticket to planned ticket", "POST", f"/api/tickets/{T_REVIEW}.key/links", {"type": "ticket", "ref": f"{T_PLANNED}.key"}, None),
    ("link: in-progress ticket to planned ticket", "POST", f"/api/tickets/{T_PROGRESS}.key/links", {"type": "ticket", "ref": f"{T_PLANNED}.key"}, None),
    ("feature: milestones on for acme-cards only", "PUT", "/api/projects/acme-cards/features", {"key": "milestones", "value": True, "revision": 0}, None),
    ("milestone: Release 2.3", "POST", "/api/projects/acme-cards/milestones", {"title": "Release 2.3", "targetDate": "@today.plus14"}, "m1"),
    ("ticket: in the milestone, first", "POST", "/api/tickets", {"project": "acme-cards", "title": "Print preview margins match the export", "status": "backlog", "priority": "normal", "milestoneId": "@m1.id", "held": True}, None),
    ("ticket: in the milestone, second", "POST", "/api/tickets", {"project": "acme-cards", "title": "Remember the last export folder", "status": "backlog", "priority": "low", "milestoneId": "@m1.id", "held": True}, None),
    ("ticket: archived one (made Done first)", "POST", "/api/tickets", {"project": "acme-cards", "title": "Old export dialog copy", "status": "done", "priority": "low"}, "a1"),
    ("archive: the Done ticket above", "POST", "/api/tickets/@a1.key/archive", {"version": "@a1.version"}, None),
    ("feature: releases on for acme-cards only", "PUT", "/api/projects/acme-cards/features", {"key": "releases", "value": True, "revision": 0}, None),
    ("ticket: a Done ticket for the release", "POST", "/api/tickets", {"project": "acme-cards", "title": "Export presets load faster", "status": "done", "priority": "normal"}, "r1"),
    ("release: draft of the Done ticket", "POST", "/api/projects/acme-cards/releases", {"title": "Print studio 2.3", "version": "2.3.0", "tickets": [{"id": "@r1.id", "version": "@r1.version"}]}, None),
    ("report: weekly", "POST", "/api/projects/acme-cards/reports", {"title": "Export errors this week", "summary": "Seven failed exports, six of them on the A5 preset.", "bodyMarkdown": "All seven came from the same preset. The bleed fix is in Review."}, None),
    ("chat: a message to the lead", "POST", f"/api/dm/threads/{LEAD}/messages", {"bodyMarkdown": "Can you look at the A5 export preset today?", "clientId": "seed-chat-1"}, None),
]
REF = re.compile(r"@(\w+)\.(\w+)")


def fill(value: object, made: Mapping[str, Mapping[str, object]]) -> object:
    """A step's path or body with the made objects put in (see WORLD_STEPS)."""
    if isinstance(value, str):
        whole = REF.fullmatch(value)
        if whole:
            return made[whole[1]][whole[2]]
        return REF.sub(lambda m: str(made[m[1]][m[2]]), value)
    if isinstance(value, dict):
        return {k: fill(v, made) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, made) for v in value]
    return value


def inventory(steps: Sequence[tuple]) -> dict[str, int]:
    """How many of what the steps make: the kind is the word before the colon of each step's name."""
    counts: dict[str, int] = {}
    for step in steps:
        kind = step[0].split(":")[0]
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def run_steps(api: Api, steps: Sequence[tuple], made: dict[str, dict]) -> None:
    """The steps in order. A step that fails ends the run as any failed seed step does (a Stop: one line naming the step, exit 2, the server stopped by the `finally`)."""
    for what, method, path, body, save in steps:
        try:
            got, _ = api.call(method, str(fill(path, made)), None if body is None else fill(body, made))
        except Stop as e:
            raise Stop(f"world step '{what}' failed: {e}") from None
        except KeyError as e:
            raise Stop(f"world step '{what}' names {e} before it exists") from None
        if save:
            made[save] = next(iter(got.values()))


def seed_board(api: Api) -> None:
    api.call("POST", "/api/setup/lead", {"name": LEAD, "session": SESSION_NAME})
    api.call(
        "POST", "/api/users", {"id": "bob", "displayName": "Bob", "role": "member"}
    )
    labels = {}
    for name, color in COLORS.items():
        made, _ = api.call("POST", "/api/labels", {"name": name, "color": color})
        labels[name] = made["label"]["id"]
    api.call(
        "POST",
        "/api/projects",
        {"slug": "acme-cards", "key": "CD", "name": "Acme Cards", "leadId": LEAD},
    )
    made: dict[str, dict] = {"today": {"plus14": (date.today() + timedelta(days=14)).isoformat()}}
    for index, (title, status, priority, assignee, names, kind, waiting) in reversed(
        list(enumerate(TICKETS))
    ):  # a new ticket sits on top of its column
        body: dict[str, object] = {
            "project": "acme-cards",
            "title": title,
            "status": status,
            "priority": priority,
            "labels": [labels[n] for n in names],
        }
        if assignee:
            body["assigneeId"] = assignee
        if kind:
            body["kind"] = kind
        if waiting:
            body["waitingOnId"] = waiting
        got, _ = api.call("POST", "/api/tickets", body)
        made[f"t{index}"] = got["ticket"]  # t0..t8 in the order of TICKETS (t7 is the one in Review)
    run_steps(api, WORLD_STEPS, made)


# A new install stores lane_wakes at revision 1 (migration 083); the other global flags have no row, revision 0. Chat bubbles are on already and are left as they are.
# -- the admin world's steps (CL-620 (d)): the same kind of list. Agents are rows only; no step path may hold /keys or password (a test reads that). ----------------
ADMIN_STEPS: list[tuple[str, str, str, dict | None, str | None]] = [
    ("agent: a second lead", "POST", "/api/agents", {"name": "map-lead", "displayName": "Map lead", "herdrSession": "map-lead", "role": "lead"}, None),
    ("agent: the lane probe", "POST", "/api/agents", {"name": "status-probe", "displayName": "Status probe", "herdrSession": "status-probe", "role": "probe"}, None),
    ("agent: an external read-only bot", "POST", "/api/agents", {"name": "qa-reader", "displayName": "QA reader", "external": True, "reader": True}, None),
    ("label: global customer", "POST", "/api/labels", {"name": "customer", "color": "coral"}, None),
    ("label: global regression", "POST", "/api/labels", {"name": "regression", "color": "tangerine"}, None),
    ("label: global docs", "POST", "/api/labels", {"name": "docs", "color": "mist"}, None),
    ("label: acme-cards proof", "POST", "/api/projects/acme-cards/labels", {"name": "proof", "color": "circle"}, None),
    ("label: acme-cards print", "POST", "/api/projects/acme-cards/labels", {"name": "print", "color": "ink"}, None),
    ("repo: acme-cards app", "POST", "/api/projects/acme-cards/repos", {"owner": "acme-cards-studio", "name": "acme-cards-app", "defaultBranch": "main"}, None),
    ("repo: acme-cards templates", "POST", "/api/projects/acme-cards/repos", {"owner": "acme-cards-studio", "name": "acme-templates", "defaultBranch": "main"}, None),
    ("rule: three review rounds", "PUT", "/api/projects/acme-cards/rules", {"changes": [{"key": "review_max_rounds", "value": 3, "revision": 0}]}, None),
    ("rule: docs reviewed by opus", "PUT", "/api/projects/acme-cards/rules", {"changes": [{"key": "reviewer_docs", "value": "opus", "revision": 0}]}, None),
    ("feature: the watchdog nudge for acme-cards only", "PUT", "/api/projects/acme-cards/features", {"key": "watchdog_nudge", "value": True, "revision": 0}, None),
    ("feature: lane wakes observe (this server)", "PUT", "/api/features/global/lane_wakes", {"value": "observe", "revision": 1}, None),
    ("feature: agents in all (this server)", "PUT", "/api/features/global/agent_limit_total", {"value": 12, "revision": 0}, None),
    ("feature: builders per lead (this server)", "PUT", "/api/features/global/agent_limit_builders", {"value": 4, "revision": 0}, None),
    ("feature: chat messages an hour (this server)", "PUT", "/api/features/global/dm_per_hour", {"value": 60, "revision": 0}, None),
    ("automation: label new tickets", "POST", "/api/projects/acme-cards/automations", {"name": "Label new tickets", "when": {"type": "created"}, "actions": [{"type": "add_label", "label": "proof"}]}, None),
    ("automation: label customer tickets", "POST", "/api/projects/acme-cards/automations", {"name": "Label customer tickets", "when": {"type": "created"}, "actions": [{"type": "add_label", "label": "print"}]}, None),
    ("setting: automations on for acme-cards", "PUT", "/api/projects/acme-cards/automations/settings", {"enabled": True, "version": 0}, None),
    ("task: the weekly look at the board", "POST", "/api/projects/acme-cards/scheduled-tasks", {"name": "Weekly look at the board", "agent": LEAD, "instruction": "Look at the board and say what moved.", "schedule": {"kind": "every_hours", "n": 6}, "state": "draft"}, None),
    ("task: the export check", "POST", "/api/projects/acme-cards/scheduled-tasks", {"name": "Export check", "agent": LEAD, "instruction": "Open the newest export report and say if anything failed.", "schedule": {"kind": "every_hours", "n": 12}, "state": "draft"}, None),
    ("setting: scheduled tasks on for acme-cards", "PUT", "/api/projects/acme-cards/scheduled-tasks-settings", {"enabled": True, "version": 0}, None),
]


def seed_admin(api: Api) -> None:
    api.call("POST", "/api/setup/lead", {"name": LEAD, "session": SESSION_NAME})
    api.call("POST", "/api/projects", {"slug": "acme-cards", "key": "CD", "name": "Acme Cards", "leadId": LEAD})
    run_steps(api, ADMIN_STEPS, {})


ONBOARDING_STEPS: list[tuple[str, str, str, dict | None, str | None]] = []  # the owner only: `up()` made the account; this world adds nothing


def seed_onboarding(api: Api) -> None:
    run_steps(api, ONBOARDING_STEPS, {})


WORLDS = {"board": seed_board, "admin": seed_admin, "onboarding": seed_onboarding}


class Interrupted(SystemExit):
    """Ctrl-C, SIGTERM or SIGHUP to this script: leave through the finally. Deliberately a SystemExit,
    not an Exception (Sonar asks for Exception): the signal handler raises it at any line, also inside
    `contextlib.suppress(Exception)` (Api.call), which an Exception subclass would swallow, so the
    signal would be lost; and main() does not catch it, so the exit code is 128 + the signal with no
    traceback."""


GOT = {
    "armed": False,
    "signal": 0,
}  # a signal before the server's pidfd exists waits until it does


def _interrupt(signum: int, _frame: object) -> None:
    GOT["signal"] = signum
    if GOT["armed"]:
        GOT["armed"] = False  # the first signal leaves; any later one only notes itself
        raise Interrupted(128 + signum)


def up(root: Path, world: str, port: int) -> None:
    if world not in WORLDS:
        raise Stop(f"no world {world}; known: {', '.join(WORLDS)}")
    if not API_PYTHON.exists():
        raise Stop(f"{API_PYTHON} is missing: run `uv sync` in services/api first")
    if not root.is_absolute():
        raise Stop("--dir must be an absolute path")
    check_port(port)
    check_port(
        port + 1, (47402, 47403)
    )  # the web's port beside the API's must be free too
    env, sock_dir = plan(
        root, port
    )  # the guard has run: nothing below starts if it refused
    try:
        root.mkdir(
            mode=0o700
        )  # its parent must exist; an existing folder is refused, atomically
    except FileExistsError:
        raise Stop(
            "--dir exists already: give a folder that does not exist yet"
        ) from None
    except OSError as e:
        raise Stop(
            f"--dir cannot be made ({e.strerror}): its parent must exist"
        ) from None
    for sub in ("state", "uploads", "run", "home", "secrets", "inv"):
        (root / sub).mkdir(mode=0o700)
    if sock_dir is not None:
        sock_dir.mkdir(mode=0o700)
        write_new(root / "socket-dir", f"{sock_dir}\n")
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _interrupt)
    log_fd = os.open(
        root / "api.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
    )
    try:
        proc = subprocess.Popen(
            SERVE_ARGV,
            env=env,
            cwd=root,
            stdout=log_fd,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        os.close(log_fd)
    try:
        pidfd = os.pidfd_open(
            proc.pid
        )  # the handle of OUR spawn: the only way this script signals anything
    except OSError as e:
        proc.kill()  # the ONE road not through a pidfd: Popen's own method on our own unreaped child
        proc.wait()
        raise Stop(
            f"no handle on the server it started ({e.strerror}): it was stopped"
        ) from None
    try:
        GOT["armed"] = True
        if GOT["signal"]:
            raise Interrupted(128 + GOT["signal"])
        api = Api(port)
        wait_up(api, proc)
        first_owner(root, env, api)
        WORLDS[world](api)
        write_new(root / "ready", "ok\n")
        print(
            f"up: world {world} on http://127.0.0.1:{port}; session cookie file {root}/session.cookie;"
            f" ready marker {root}/ready; stop this script with its own pid to stop the server"
            + (f"; socket folder {sock_dir}" if sock_dir else ""),
            flush=True,
        )
        select.select([pidfd], [], [])  # a pidfd is readable when its process ends
        print("up: the server ended", file=sys.stderr, flush=True)
    finally:
        GOT["armed"] = (
            False  # first: a signal between the lines below cannot raise into the stop
        )
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(
                sig, signal.SIG_IGN
            )  # a second Ctrl-C must not cut the stop short
        stop_own_child(proc, pidfd)
        os.close(pidfd)


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("action", choices=["up"])
    ap.add_argument("--dir", required=True, type=Path)
    ap.add_argument("--world", default="board")
    ap.add_argument("--port", type=int, default=47401)
    a = ap.parse_args()
    try:
        up(a.dir, a.world, a.port)
    except Stop as e:
        print(f"seed.py: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
