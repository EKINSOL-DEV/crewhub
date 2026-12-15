#!/usr/bin/env python3
"""crewhub-loops: the host CLI of a local install (CL-43 O1c, PLAN-crewhub-loops-onboarding §1.4 and §1.6).

CL-672 step 2: THE CONTAINER INSTALL (this program's road) IS RETIRED. What still runs: `gate-sync --deploy` and `folders report|check --deploy`
(a deploy host's two timers: `infra/user/crewhub-gate-sync-deploy.*`, `crewhub-folders-report-deploy.*`) and `backup` (the way off this road:
its archive is what `crewhub service restore` takes). Every other command, plain `gate-sync` and plain `folders check` answer ONE sentence
(`RETIRED`) with exit 6; their code is deleted in the next step. What follows describes the road as it was.

One file, Python stdlib, argv lists only (no shell, ever). This is the skeleton the later tickets build on:
`status` and `logs` now; `setup-token`, `doctor`, `update`, `backup`, `restore`, `uninstall`, `folders` and `lead`
are named but belong to O2a, O3b, O9a, O7 and O6c (`lead start` is here since O6c PR B).

What lives here, and what each rule is for:

- **Paths.** `XC` (settings, secrets, the manifest), `XD` (releases, `current`), `XS` (state, the lock, the
  journal). `CHL_HOST_CONFIG_DIR`, `CHL_HOST_DATA_DIR` and `CHL_HOST_STATE_DIR` move them (tests do).
- **The lock.** `XS/install.lock`, an advisory `flock` held for the whole of a command that changes the install.
  A second one waits `CHL_LOCK_WAIT_S` (30) seconds and then exits 6. The kernel drops it when the process dies, so a
  killed command never leaves a lock behind, EXCEPT that a compose child started with `lock=` inherits the lock's file
  descriptor: while that child lives the lock stays held, so a command started again after a kill waits (or is
  refused) instead of repeating its step beside a compose that is still running. Read-only commands (`status`,
  `logs`) do not take it.
- **The journal.** `XS/install.journal`: one JSON line per finished step, written (and flushed to disk) after
  the step and before the next one begins. It holds step names and short non-secret details, never a secret
  (`Journal.record` refuses a value that looks like one). A step runs again when the process was killed before
  its line was written, so a step must be safe to run twice. A kill in the middle of a line leaves a line without
  a newline, which is not a finished step and is ignored.
- **The manifest.** `XC/install-manifest.json`, replaced atomically (a temp file in the same directory, flushed,
  `os.replace`, the directory flushed), so a reader sees the old file or the new one, never half of one.
- **Which install is this.** A compose project name is not ownership: another daemon can hold a project of the same
  name. The manifest carries an `install_id`; `XC/compose.install.yaml` (a third `-f` of every call) labels the
  services `com.ekinsol.crewhub.install=<id>`; before `logs`, `status` and any command that changes something, the
  containers of the project are listed and every one must carry this id, else: refused ("not this install", exit 6).
  Every docker call also runs as `docker --context default` with `DOCKER_HOST`, `DOCKER_CONTEXT` and the TLS pair
  removed from its environment: v1 talks to the machine's default daemon only (a rootless or remote docker has to be
  that default context).
- **The compose project name.** `CHL_COMPOSE_PROJECT=crewhub-<8 hex>` from `XC/env`, passed as `-p` to **every**
  compose call; the name of the pc's production project (`crewhub-loops`, compose.yaml's own default) is refused
  whatever the env says. Every call is built by `compose_argv` and run by `_spawn`, the one place that starts a
  process (a test reads this file to prove it); `COMPOSE_*` variables of the caller's shell are dropped so that
  nothing but `-p`, `--env-file` and the `-f` files decides what compose touches.
- **Output.** Every line printed that this CLI did not write (container logs, errors of docker, what the server
  answers) goes through `redact_line`: no state between lines, no partial printing. A line over MAX_RAW_LINE bytes is
  `[line omitted: N bytes]`; a line whose case-folded whole (prefix included) holds a secret word (token, password,
  passwd, secret, key, authorization, bearer, cookie, cxt_, chl_ chp_ chh_ chs_) or a vendor key prefix is
  `[line redacted]`. A value that runs over several lines is NOT tracked (documented limit; the app never logs a secret).

- **The install phase.** `install-steps` (hidden: `install.sh` starts it from the staged, verified release) is the install
  itself: fresh, resumed from the journal, or repaired (same version, read only unless something differs); another
  version, files or a wrapper that are not this install's, and a foreign container are refused before anything changes.
  It starts no process of its own (`run_compose` and `_spawn` only). The one-time setup code is shown once and only when
  stdin and stdout are a terminal (`say_own`, the one other trusted line besides the doctor's report).

Exit codes (§1.4): 0 ok, 2 usage, 3 prerequisite, 4 not healthy, 5 integrity, 6 refused.
"""

import argparse
import contextlib
import errno
import fcntl
import hashlib
import http.client
import io
import json
import os
import re
import posixpath
import pwd
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tarfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import warnings
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
import types
from typing import Any, TypeVar


def ancestor_writable_ok(path: str, mode: int, uid: int, gid: int, platform: str) -> bool:
    """CL-384: may the ANCESTOR folder `path` (judged on its OPENED descriptor: `mode`, `uid`, `gid`) be part of the route to hostpath.py although it is writable by group or others?
    Yes for a sticky folder (as before: others cannot replace an entry they do not own), and for EXACTLY ONE more: on macOS, `/Applications` (the whole string, never a prefix), owned by root AND group 80
    (`admin`), writable by the group but NOT by others. Why: `/Applications` is root:admin 0775 on every Mac, and the admin group can become root anyway (sudo), so it adds no power over this
    check; without this every `crewhub` command refused when the app was installed there. Every other ancestor, and the folder that HOLDS hostpath.py (judged separately, after the walk), stay
    strict. The same function, word for word, is in clients/crewhub.py, clients/crewhub_host.py and clients/crewhub_skill.py (a test compares the three)."""
    permissions = stat.S_IMODE(mode)
    if not permissions & 0o022 or permissions & 0o1000:
        return True
    return platform == "darwin" and path == "/Applications" and uid == 0 and gid == 80 and not permissions & 0o002


def _load_sibling(name: str) -> Any:
    """CL-154: the route checks live in `clients/hostpath.py`, shared by the three host scripts. They run as `python3 -I -B <script>` (no script
    folder on `sys.path`), so it is loaded by its explicit path, next to the script's REAL file (`install.sh` runs the staged host program as
    `/dev/fd/N`, a link to the file: its folder is the stage; on macOS it is no link, and the file is asked of the descriptor). Nothing of it runs before its whole route has been judged, here, with the installer's
    rule inlined (hostpath is not loaded yet): the real folder is walked from `/` one directory descriptor at a time, never through a link, and every
    directory must belong to root or to this user and not be writable by group or others (a sticky one excepted, and `/Applications` on macOS: `ancestor_writable_ok`); in a REAL user namespace the
    overflow uid counts as root for `system` below and nowhere else (that list is `hostpath.HOME_USERNS_DIRS`). Then hostpath.py is
    opened relative to the last descriptor without following a link, must be a plain file of ours (or root's) that group and others cannot write,
    and the bytes read from THAT descriptor are what runs: no second lookup of any path. A refusal ends the process with its message (exit 1, nothing
    of the script has run). The gate uses the same checks to load instance.py."""
    filename = f"{name}.py"
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    real = os.path.realpath(__file__)
    # CL-208, macOS: a program started from a descriptor (`N` in the descriptors' directory beside the null device) is there the open file itself,
    # not a link to it, so `realpath` does not lead to its folder: the system is asked which file descriptor N is. Nothing is opened or written
    # through that name; it is only compared.
    getpath, number = getattr(fcntl, "F_GETPATH", None), os.path.basename(real)
    if getpath is not None and number.isdigit() and os.path.dirname(real) == os.path.join(os.path.dirname(os.devnull), "fd"):
        try:
            real = os.path.realpath(os.fsdecode(fcntl.fcntl(int(number), getpath, bytes(1024)).split(b"\0", 1)[0]))
        except (OSError, ValueError):
            pass  # no answer: the folder stays the descriptors' own, where no sibling is, and the load is refused below
    namespace, unmapped = False, 65534
    try:
        with open(os.path.join(os.sep + "proc", "self", "uid_map")) as handle:
            namespace = [" ".join(line.split()) for line in handle.read().splitlines() if line.strip()] != ["0 0 4294967295"]
        with open("/proc/sys/kernel/overflowuid") as handle:
            unmapped = int(handle.read().strip())
    except (OSError, ValueError):
        pass
    system = ("/", "/home", "/var", "/var/home")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd, here = -1, ""
    try:
        for part in ["", *[each for each in real.split("/") if each][:-1]]:
            opened = os.open(part or "/", flags, dir_fd=fd if part else None)
            if fd >= 0:
                os.close(fd)
            fd = opened
            here = os.path.join(here or "/", part)
            info = os.fstat(fd)
            owned = here in system if namespace and info.st_uid == unmapped else info.st_uid in (0, os.getuid())  # the overflow uid is root's ONLY there
            if not owned:
                raise SystemExit(f"{here} belongs to somebody else: {filename} is not loaded from there: refused")
            if not ancestor_writable_ok(here, info.st_mode, info.st_uid, info.st_gid, sys.platform):  # CL-384: sticky, or /Applications on macOS; the folder that holds it is judged below
                raise SystemExit(f"{here} is writable by group or others: {filename} is not loaded from there: refused")
        if stat.S_IMODE(info.st_mode) & 0o022:  # the folder that holds it: not even a sticky one others can write (they could put a file there first)
            raise SystemExit(f"{here} is writable by group or others: {filename} is not loaded from there: refused")
        leaf = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)  # NONBLOCK: a FIFO there must not hang us
    except OSError as exc:  # a missing directory or file, or a link where a directory or the file should be
        raise SystemExit(f"{filename} cannot be loaded from {real} ({exc.strerror}): refused") from None
    finally:
        if fd >= 0:
            os.close(fd)
    try:
        info = os.fstat(leaf)
        if not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid()) or stat.S_IMODE(info.st_mode) & 0o022 or info.st_nlink != 1:
            raise SystemExit(f"{here}/{filename} is not a plain file of ours (or root's), with one name, that others cannot write: refused")
        chunks = []
        while chunk := os.read(leaf, 1 << 16):
            chunks.append(chunk)
    finally:
        os.close(leaf)
    module = types.ModuleType(name)
    module.__file__ = os.path.join(here, filename)
    exec(compile(b"".join(chunks), module.__file__, "exec"), module.__dict__)  # noqa: S102
    sys.modules[name] = module
    return module


hostpath = _load_sibling("hostpath")

EXIT_OK, EXIT_USAGE, EXIT_PREREQ, EXIT_UNHEALTHY, EXIT_INTEGRITY, EXIT_REFUSED = 0, 2, 3, 4, 5, 6
EXIT_FOLDERS = 1  # `folders check`: the check ran and at least one folder has a problem

PROJECT_RE = re.compile(r"^crewhub-[0-9a-f]{8}$")
INSTALL_ID_RE = re.compile(r"[0-9a-f]{16}")
LABEL = "com.ekinsol.crewhub.install"  # the label that says a container belongs to THIS install (its install id)
FORBIDDEN_PROJECTS = frozenset({"crewhub-loops"})  # the pc's production project (F9), never an install's
SERVICES = ("api", "web")
LOCK_WAIT_DEFAULT_S = 30.0
MAX_RAW_LINE = 1_000_000  # bytes: a log line over this is omitted entirely
PLANNED_COMMANDS = {
    "setup-token": "O2a",
}  # fmt: skip
# CL-672 step 2: the container install road (road A) is retired. Its commands stay in the parser by name and take whatever follows, so an old habit or
# an old unit (`doctor --json`) gets this one sentence and exit 6, never "invalid choice". `backup` keeps working (the coordinator, 12/11): it is the
# step this sentence names. Plain `gate-sync` and plain `folders check` say it too; their `--deploy` modes run as before.
RETIRED_COMMANDS = ("status", "logs", "doctor", "install-steps", "restore", "update", "uninstall", "lead")
RETIRED = (
    "the container install is retired in this release: crewhub now runs as a service. To keep your data, take a backup (`crewhub-loops backup`),"
    " then `crewhub service install` and `crewhub service restore <that backup>` (docs/service.md)"
)


class HostError(Exception):
    """A refusal with an exit code; `main` prints the message to stderr and exits with it."""

    code = EXIT_REFUSED


class Prerequisite(HostError):
    code = EXIT_PREREQ


class SocketMissing(Prerequisite):
    """The API socket is not there (CL-205): the one prerequisite a short wait can fix (a deploy recreates the API for a few seconds)."""


class Unhealthy(HostError):
    code = EXIT_UNHEALTHY


class Integrity(HostError):
    code = EXIT_INTEGRITY


class Refused(HostError):
    code = EXIT_REFUSED


class Usage(HostError):
    code = EXIT_USAGE


def env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise Usage("the compose timeout setting must be a number of seconds") from None  # (no variable name: it has a CHL_ prefix, a secret word to the filter)
    if not 0 <= value <= 3600:
        raise Usage("the compose timeout setting must be between 0 and 3600")
    return value


# -- paths ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Layout:
    """Where an install keeps things. Nothing is created by constructing one."""

    config: Path  # XC
    data: Path  # XD
    state: Path  # XS

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Layout":
        env = os.environ if env is None else env
        home = Path(env.get("HOME") or Path.home())
        return cls(
            config=Path(env.get("CHL_HOST_CONFIG_DIR") or home / ".config" / "crewhub-loops"),
            data=Path(env.get("CHL_HOST_DATA_DIR") or home / ".local" / "share" / "crewhub-loops"),
            state=Path(env.get("CHL_HOST_STATE_DIR") or home / ".local" / "state" / "crewhub-loops"),
        )

    @property
    def lock(self) -> Path:
        return self.state / "install.lock"

    @property
    def journal(self) -> Path:
        return self.state / "install.journal"

    def images_override(self, tag: str) -> Path:
        """The compose file that names the images of ONE release (`write_images_override`): `XS/run/images-<tag>.yaml`."""
        return self.state / "run" / f"images-{tag}.yaml"

    @property
    def update_journal(self) -> Path:
        return self.state / "update.journal"

    @property
    def manifest(self) -> Path:
        return self.config / "install-manifest.json"

    @property
    def env_file(self) -> Path:
        return self.config / "env"

    @property
    def override(self) -> Path:
        """The compose file that labels this install's containers (`write_install_override`)."""
        return self.config / "compose.install.yaml"

    @property
    def current(self) -> Path:
        return self.data / "current"

    @property
    def database(self) -> Path:
        return self.state / "state" / "crewhub.db"

    def file_roots(self) -> list[Path]:
        """Where an install may have put files (the manifest records them): its three directories and the
        user's `~/.local/bin` (the wrappers). Nothing else: `uninstall` removes what the manifest records."""
        home = Path(os.environ.get("HOME") or Path.home())
        return [self.config, self.data, self.state, home / ".local" / "bin"]


# -- secrets -------------------------------------------------------------------------------------------

OWN_TOKEN_PREFIX = r"ch[lphs]_"  # chl_ chp_ chh_ chs_: the product's own tokens (pinned to auth/token_shapes.py by a test)
VENDOR_KEY = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]+|github" + "_pat_|lin" + "_api_|xox[abprs]-|AKIA[0-9A-Z]{12,}"  # (split: the tree's secret guard greps these names)
    r"|" + OWN_TOKEN_PREFIX + r"[A-Za-z0-9_-]{8,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"
)  # what a stored text must not look like (`key_like`)
TOKEN_RUN = re.compile(r"[A-Za-z0-9_+/=-]{32,}")
# what a LOG line must not hold (`redact_line`), matched on the case-folded WHOLE line: the secret words, and the vendor
# key prefixes alone (a prefix at the start of a word is enough: `sk-ab` is caught, no length needed)
SECRET_WORD = re.compile(
    r"token|password|passwd|secret|key|authorization|bearer|cookie|cxt_|" + OWN_TOKEN_PREFIX
    + r"|(?<![a-z0-9])(?:sk-|gh[pousr]_|github" + "_pat_|lin" + "_api_|xox[abprs]-|akia|eyj)"
)
CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]")
REDACTED_LINE = "[line redacted]"


def key_like(value: str) -> bool:
    """A string that looks like a key or a long token: a vendor prefix, or a 32+ character run that mixes
    letters and digits. Used to keep one out of the journal and the manifest."""
    if VENDOR_KEY.search(value):
        return True
    runs = TOKEN_RUN.findall(value)
    if value.startswith("/"):  # a path is judged by its parts: a long path is not a long token
        runs = [r for segment in value.split("/") for r in TOKEN_RUN.findall(segment)]
    return any(re.search(r"[0-9]", run) and re.search(r"[A-Za-z]", run) for run in runs)


def plain(text: str) -> str:
    """No control, format (bidi) or separator characters but the tab: a log line cannot carry an escape
    sequence (a title, the clipboard, a cursor move) or a second line to the terminal."""
    return "".join(
        c for c in text if c == "\t" or (unicodedata.category(c) not in ("Cc", "Cf", "Zl", "Zp") and c != "\x7f")
    )


def redact_line(raw: bytes) -> str:
    """THE rule for every line this CLI prints that it did not write itself (container logs, docker's and the server's
    answers). Line-local: no state between lines, no partial printing.

    - Over `MAX_RAW_LINE` BYTES: `[line omitted: N bytes]`, the whole line replaced (never clipped).
    - Else, with control and format characters removed, the case-FOLDED whole line (prefix included) is searched for a
      secret word (token, password, passwd, secret, key, authorization, bearer, cookie, chl_, chh_, cxt_, chs_) or a
      vendor key prefix (OpenAI, GitHub, Slack, AWS, JWT): found anywhere, the whole line is `[line redacted]`. Otherwise it is printed whole.

    THE LIMIT, on purpose: a value that runs over several lines is not tracked. A line that only continues a multi-line
    secret has no secret word and is printed. That is why the app never logs a secret (tested in the API); this is
    defence in depth for lines that name one, not a parser of what the containers write."""
    if len(raw) > MAX_RAW_LINE:
        return f"[line omitted: {len(raw)} bytes]"
    text = plain(CONTROL.sub("", raw.decode("utf-8", "replace")))
    if SECRET_WORD.search(text.casefold()):
        return REDACTED_LINE
    return text


def redact(text: str) -> str:
    """`redact_line` of a text (a string of the server, of docker, of systemd)."""
    return redact_line(text.encode("utf-8", "replace"))


# -- the lock ------------------------------------------------------------------------------------------


class Lock:
    """`XS/install.lock` for the whole of a command that changes the install (a context manager)."""

    def __init__(self, layout: Layout, *, command: str = "", wait_s: float | None = None) -> None:
        self.layout = layout
        self.command = command
        self.wait_s = wait_s if wait_s is not None else env_float("CHL_LOCK_WAIT_S", LOCK_WAIT_DEFAULT_S)
        self.fd: int | None = None

    def __enter__(self) -> "Lock":
        path = self.layout.lock
        state_fd = make_root(self.layout.state)  # XS: ancestry checked, ours, exactly 0700; the lock file is opened relative to it
        try:
            fd = os.open(path.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=state_fd)
        finally:
            os.close(state_fd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                raise Refused(f"{path} is not a regular file of this user")
            deadline = time.monotonic() + self.wait_s
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EAGAIN, errno.EACCES):
                        raise
                    if time.monotonic() >= deadline:
                        raise Refused(
                            f"another crewhub-loops command holds {path}{self._holder(fd)}"
                            f" (waited {self.wait_s:g} s)"
                        ) from None
                    time.sleep(0.05)
            holder = json.dumps({"pid": os.getpid(), "command": self.command[:40]}).encode()
            os.ftruncate(fd, 0)
            os.pwrite(fd, holder, 0)
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd
        return self

    @staticmethod
    def _holder(fd: int) -> str:
        try:
            info = json.loads(os.pread(fd, 200, 0) or b"{}")
            return f" (pid {int(info['pid'])}, {str(info.get('command', ''))[:40]})"
        except (ValueError, KeyError, TypeError):
            return ""

    def __exit__(self, *exc: object) -> None:
        if self.fd is not None:
            os.close(self.fd)  # closing drops the flock; a killed process drops it the same way
            self.fd = None


# -- the manifest --------------------------------------------------------------------------------------

UNIT_RE = re.compile(r"^[A-Za-z0-9@._-]{1,80}\.(service|timer)$")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
IMAGE_RE = re.compile(r"^(sha256:)?[0-9a-f]{12,64}$")
MANIFEST_SCHEMA = 1


MANIFEST_KEYS = frozenset({"schema", "version", "commit", "project", "install_id", "port", "files", "units", "images", "hashes", "host_label"})


def _inside(path: str, roots: Sequence[Path]) -> bool:
    return any(path.startswith(str(root).rstrip("/") + "/") for root in roots)


def validate_manifest(data: object, roots: Sequence[Path] | None = None) -> dict[str, Any]:
    """The manifest's shape (§1.3 step 16): version, commit, project name, port, files, units, image ids; nothing
    else (no free-text key: a secret has nowhere to go). With `roots` every file is a normalised absolute path
    strictly inside one of them."""
    if not isinstance(data, dict) or data.get("schema") != MANIFEST_SCHEMA:
        raise Integrity("the install manifest has no known schema")
    problems: list[str] = []
    if set(data) - MANIFEST_KEYS:
        problems.append("keys")
    if not VERSION_RE.fullmatch(str(data.get("version", ""))):
        problems.append("version")
    if not re.fullmatch(r"[0-9a-f]{7,64}", str(data.get("commit", ""))):
        problems.append("commit")
    if not PROJECT_RE.fullmatch(str(data.get("project", ""))) or data.get("project") in FORBIDDEN_PROJECTS:
        problems.append("project")
    if not INSTALL_ID_RE.fullmatch(str(data.get("install_id", ""))):
        problems.append("install_id")
    port = data.get("port")
    if not (isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535):
        problems.append("port")
    files = data.get("files")
    if not (
        isinstance(files, list)
        and len(files) <= 2000
        and all(
            isinstance(f, str)
            and f.startswith("/")
            and "\0" not in f
            and len(f) <= 4096
            and posixpath.normpath(f) == f
            and not key_like(f)
            and (roots is None or _inside(f, roots))
            for f in files
        )
    ):
        problems.append("files")
    units = data.get("units")
    if not (isinstance(units, list) and len(units) <= 50 and all(isinstance(u, str) and UNIT_RE.fullmatch(u) for u in units)):
        problems.append("units")
    hashes = data.get("hashes", {})  # sha256 of the files this install wrote and a repair must not overwrite if they changed
    if not (
        isinstance(hashes, dict)
        and len(hashes) <= 50
        and all(isinstance(k, str) and isinstance(files, list) and k in files and isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for k, v in hashes.items())
    ):
        problems.append("hashes")
    host_label_ = data.get("host_label", "x")  # the label this machine was enrolled under (CL-140): a repair keeps it when host.toml is lost
    if not (isinstance(host_label_, str) and HOST_LABEL_RE.fullmatch(host_label_)):
        problems.append("host_label")
    images = data.get("images")
    if not (isinstance(images, dict) and len(images) <= 20 and all(
        isinstance(k, str) and k in SERVICES and isinstance(v, str) and IMAGE_RE.fullmatch(v) for k, v in images.items()
    )):
        problems.append("images")
    if problems:
        raise Integrity(f"the install manifest is not valid: {', '.join(problems)}")
    return data


def read_manifest(layout: Layout) -> dict[str, Any] | None:
    try:
        raw = layout.manifest.read_text()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Integrity(f"{layout.manifest} cannot be read ({exc.__class__.__name__})") from None
    try:
        data = json.loads(raw)
    except ValueError:
        raise Integrity(f"{layout.manifest} is not valid JSON") from None
    return validate_manifest(data, layout.file_roots())


# -- env file and compose ------------------------------------------------------------------------------


def read_env(layout: Layout) -> dict[str, str]:
    """`XC/env`: `KEY=VALUE` lines, `#` comments. Non-secret values only (it never holds a secret)."""
    try:
        raw = layout.env_file.read_text()
    except FileNotFoundError:
        return {}
    out: dict[str, str] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip().strip("\"'")
    return out


@dataclass(frozen=True)
class Install:
    """What identifies this install to docker: the compose project name AND the install id the containers carry as
    a label. A project name alone is not ownership: another daemon can hold a project of the same name."""

    project: str
    install_id: str


def compose_project(layout: Layout, manifest: dict[str, Any] | None = None) -> str:
    """The project name of this install: `CHL_COMPOSE_PROJECT` of `XC/env`, which must match the manifest."""
    name = read_env(layout).get("CHL_COMPOSE_PROJECT", "")
    if name in FORBIDDEN_PROJECTS:
        raise Refused(f"{name} is the production project of this machine, never an install's")
    if not PROJECT_RE.fullmatch(name):
        raise Integrity(f"the compose project name in {layout.env_file} is missing or not crewhub-<8 hex>")
    if manifest is not None and manifest["project"] != name:
        raise Integrity(f"{layout.env_file} and {layout.manifest} name different compose projects")
    return name


STATE_VOLUME = "chl-state"  # the named volume of compose.yaml (its top-level `volumes:`), a project's own: docker names it <project>_chl-state
STATE_VOLUME_TEXT = (
    "# macOS (CL-208): the database is in a docker volume, not in the install's state directory. Docker Desktop's file sharing damages a\n"
    "# SQLite database that two processes write. This entry replaces the bind of compose.local.yaml (same target).\n"
    "      volumes:\n"
    "        - type: volume\n"
    f"          source: {STATE_VOLUME}\n"
    "          target: /state\n"
)


def override_text(install_id: str, *, platform: str | None = None) -> str:
    """`XC/compose.install.yaml`. On Linux the labels and nothing else, byte for byte what it always was. On macOS also where `/state` is
    (`hostpath.state_in_volume`)."""
    if not INSTALL_ID_RE.fullmatch(install_id):
        raise ValueError("bad install id")
    labels = f'      labels:\n        {LABEL}: "{install_id}"\n'
    volume = STATE_VOLUME_TEXT if hostpath.state_in_volume(platform=platform) else ""
    return (
        "# Written by crewhub-loops (CL-43 O1c): labels this install's containers, so that a compose project of the\n"
        "# same name on another daemon is never taken for it. Do not edit.\n"
        "services:\n" + "".join(f"  {name}:\n{labels}{volume if name == 'api' else ''}" for name in SERVICES)
    )


def load_install(layout: Layout, manifest: dict[str, Any]) -> Install:
    """The install a manifest describes, checked against what is on disk: the env file names its project, and the
    override file labels with its install id (so the label docker will carry is the one the manifest says)."""
    project = compose_project(layout, manifest)
    install_id = str(manifest["install_id"])
    try:
        text = layout.override.read_text()
    except OSError:
        raise Integrity(f"{layout.override} is missing: the install's containers cannot be told from other projects'") from None
    if text != override_text(install_id):
        raise Integrity(f"{layout.override} does not carry this install's id")
    return Install(project, install_id)


def socket_route_dirs(path: Path) -> tuple[str, ...]:
    """The directories above a socket that a user namespace shows as root's (the overflow uid), chosen by WHERE the socket is: a socket under the caller's OWN
    home (both resolved) is a route under the home like any other (`hostpath.HOME_USERNS_DIRS`: `/`, `/home`, `/var`, `/var/home`; every directory from the home down
    must be ours, as the shared walk requires); any other socket keeps the API's default list (`hostpath.SOCKET_USERNS_DIRS`: `/run/crewhub-loops` is a system service's
    RuntimeDirectory). A deploy host keeps the socket under the home (`~/Work/crewhub-loops-data/run/api.sock`); a socket in `/tmp` or anywhere else gets no more than before."""
    home = os.path.realpath(os.environ.get("HOME") or Path.home())
    if home != "/" and Path(os.path.realpath(path)).is_relative_to(home):
        return hostpath.HOME_USERNS_DIRS
    return hostpath.SOCKET_USERNS_DIRS


LIVE: list[subprocess.Popen[str]] = []  # every process `_spawn` started that nobody has stopped yet
GROUPED: set[int] = set()  # those of them that lead a process group of their own (macOS, a call that changes the install)
UNSTOPPED: list[str] = []  # what a cancelled call may have left running: said on stderr at once, and the command does not end with 0
GROUP_GRACE_S = 2.0  # between SIGTERM and SIGKILL for such a group
UNSTOPPED_LINE = "docker compose was cancelled, but something of it may still be running and changing the install ({known}): look at `docker ps` and `ps` before you run a command again"


def stop_live() -> None:
    """Stop whatever `_spawn` started and nobody stopped: the backstop of every way out of the program (a signal that was delivered
    before the caller had the handle). Each is ended with its whole tree (`_stop`). Idempotent: a stopped child leaves `LIVE`, a second
    call touches only what is still registered. A cancellation that arrived meanwhile is raised AFTER every child is stopped."""
    pending: BaseException | None = None
    for proc in list(LIVE):
        try:
            _stop(proc)
        except (KeyboardInterrupt, SystemExit) as exc:
            pending = pending or exc
    if pending is not None:
        raise pending


def stop_live_uninterruptibly() -> BaseException | None:
    """`stop_live` retried until it has returned, however many signals arrive meanwhile (each retry only meets what is still
    registered). Returns the first cancellation seen, for the caller to turn into its exit."""
    pending: BaseException | None = None
    while True:
        try:
            stop_live()
            return pending
        except (KeyboardInterrupt, SystemExit) as exc:
            pending = pending or exc


def _children() -> dict[int, list[int]]:
    """parent pid -> child pids: from /proc (Linux), from the system's `ps` (macOS, which has no /proc: `hostpath.process_children`)."""
    if hostpath.is_macos():
        listed: dict[int, list[int]] = hostpath.process_children()
        return listed
    kids: dict[int, list[int]] = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return kids
    for name in names:
        if not name.isdigit():
            continue
        try:
            stat_line = Path(f"/proc/{name}/stat").read_text()
            ppid = int(stat_line.rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            continue
        kids.setdefault(ppid, []).append(int(name))
    return kids


def _descendants(pid: int) -> list[int]:
    kids, found, todo = _children(), [], [pid]
    while todo:
        for child in kids.get(todo.pop(), []):
            found.append(child)
            todo.append(child)
    return found


def _stop(proc: subprocess.Popen[str]) -> None:
    """Kill `proc` and everything under it (the docker CLI runs the compose plugin as a child), children first so
    nothing is orphaned out of reach, until none is left; reap it. Never waits for a pipe a grandchild still holds. A
    process that has already been reaped is left alone (its pid may belong to somebody else by now)."""
    # A signal during the cleanup does not cut it short: the steps are idempotent (an already reaped child is left alone, a dead pid
    # is skipped), so the cleanup is simply run again until it has completed, the child stays in `LIVE` until then, and the
    # cancellation is raised AFTER it, so the caller (a probe, the doctor) stops instead of carrying on.
    pending: BaseException | None = None
    while True:
        try:
            _stop_once(proc)
            break
        except (KeyboardInterrupt, SystemExit) as exc:
            pending = pending or exc
    if proc in LIVE:
        LIVE.remove(proc)
    GROUPED.discard(proc.pid)
    if pending is not None:
        raise pending


def _stop_group_once(proc: subprocess.Popen[str]) -> None:
    """macOS, a call that changes the install (the outside review on #472): its group is ended by the group's id and then CHECKED (`hostpath.stop_group`);
    no pid from a list is signalled. What the check could not see gone is said on stderr, once, and kept in `UNSTOPPED`."""

    def collect() -> None:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    # `returncode is None`: this program has not collected the leader, so the group's id is still its pid and nobody else's
    known = hostpath.stop_group(proc.pid, ours=proc.returncode is None, grace=env_float("CHL_GROUP_GRACE_S", GROUP_GRACE_S), collect=collect)
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    if known:
        line = UNSTOPPED_LINE.format(known=known)
        if line not in UNSTOPPED:
            UNSTOPPED.append(line)
            say(line, file=sys.stderr)


def _stop_once(proc: subprocess.Popen[str]) -> None:
    if proc.pid in GROUPED:
        _stop_group_once(proc)
        return
    if proc.poll() is not None:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        return
    # FREEZE first, then look, then kill: a process that is stopped cannot fork, so the tree below it stops growing while it is
    # being listed (killing as it was listed let a child that forked a moment before survive as an orphan, out of reach).
    frozen: set[int] = set()
    for _ in range(8):
        found = [pid for pid in [*_descendants(proc.pid), proc.pid] if pid not in frozen]
        if not found:
            break
        for pid in found:
            try:
                os.kill(pid, signal.SIGSTOP)
            except OSError:
                pass
        frozen.update(found)
    for pid in sorted(frozen, key=lambda one: one == proc.pid):  # `proc` LAST: while it lives, a retry still finds the tree below it
        try:
            os.kill(pid, signal.SIGKILL)  # a stopped process dies of SIGKILL like any other
        except OSError:
            pass
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


# -- status --------------------------------------------------------------------------------------------


HOST_DATABASE_LINE = "not available on macOS yet: the database lives in a docker volume, and this command still works on a database file on the host"


def needs_host_database(command: str) -> None:
    """CL-208: on macOS the API's database is in a docker volume (`hostpath.state_in_volume`), not at `XS/state/crewhub.db`. Everything that reads
    or replaces the database through that host path calls this FIRST and is refused there with one fixed line, before it touches anything: a
    file left at that path would be backed up, checked or swapped in place of the real database. Each command loses its refusal when it is
    ported to work through the container. Linux: nothing happens here."""
    if hostpath.state_in_volume():
        raise Refused(f"{command} is {HOST_DATABASE_LINE}")


# -- doctor (O3b) --------------------------------------------------------------------------------------
# What the machine has installed, read-only, sent to the server as the host report v1 (docs/hosts.md). Rules:
# every probe is an argv list run by `_spawn` (no second place starts a process, no shell but the one login-shell call
# below), 10 s, its output bounded WHILE it is read (64 KiB, then the process is stopped), ANSI stripped; a value is taken
# from the line that matches its pattern and every other line is ignored; raw output is never stored, logged or sent;
# credential files are never opened; nothing signs in and no prompt is sent. `installed` is True, False, or None when the
# lookup itself failed (a failed lookup is never "not installed"). The words on this block's lines avoid the secret words
# of `redact_line` (everything printed goes through `say`).

DOCTOR_TOOLS = ("claude", "codex", "opencode")  # the agent tools, with a sign-in state
REPORT_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
REPORT_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+~:-]{0,63}$")
HOST_ID_RE = re.compile(r"^hs_[0-9A-HJKMNP-TV-Z]{12}$")
CREDENTIAL_RE = re.compile(r"^ch" + r"h_[A-Za-z0-9_-]{43}$")  # the machine's report credential (docs/hosts.md)


SECRET_SHAPED = re.compile(r"[A-Za-z0-9_-]{32,}")  # what the server refuses in any report string (contracts/hosts.py)


def server_safe(text: str) -> bool:
    """A string the server will take in a report: no 32-character run, nothing shaped like a vendor key or one of ours."""
    return not (SECRET_SHAPED.search(text) or VENDOR_KEY.search(text) or re.search(OWN_TOKEN_PREFIX + r"[A-Za-z0-9_-]{8,}", text))


# -- where a tool is: host.toml ------------------------------------------------------------------------


def host_toml(layout: Layout) -> Path:
    return layout.config / "host.toml"


MAX_HOST_TOML = 64 * 1024


class _HostTomlUnusable(Exception):
    """host.toml cannot be read whole: it is unreadable or larger than `MAX_HOST_TOML`. Never parsed in part."""


def _host_toml_bytes(layout: Layout) -> bytes | None:
    """The whole file, or None when there is none. A file larger than 64 KiB is refused (never its first 64 KiB: a setting after a
    long comment would be dropped and the home would be approved in its place)."""
    try:
        with open(host_toml(layout), "rb") as handle:
            raw = handle.read(MAX_HOST_TOML + 1)
    except FileNotFoundError:
        return None
    except OSError:
        raise _HostTomlUnusable("cannot be read") from None
    if len(raw) > MAX_HOST_TOML:
        raise _HostTomlUnusable("is larger than 64 KiB")
    return raw


# -- the probes ----------------------------------------------------------------------------------------


REPORT_WORD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$")
REPORT_TIME = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
AUTH_VALUES = frozenset({"configured", "not_authenticated", "missing", "unknown"})
ERROR_CODES = re.compile(r"^(?:timeout|unparsable|too_large|unresolved|exit_-?\d{1,3})$")


LABEL_PATTERN = re.compile(r"^[a-z0-9][a-z0-9.-]{0,62}$")  # the shape of a name: no space, no `=`, no punctuation


def label_ok(value: Any) -> bool:
    """The host label in a report: a tight name (what the server's own label rule is a superset of), and no secret word
    (`password=x`, `my-token`): a label the installer wrote is shown to the admin, so it is held to the names' standard."""
    return isinstance(value, str) and bool(LABEL_PATTERN.fullmatch(value)) and server_safe(value) and not SECRET_WORD.search(value.casefold())


def validate_report(body: dict[str, Any]) -> dict[str, Any]:
    """Fail closed: the report is what a PUT sends and what `--json` prints verbatim, so EVERY string in it must come from an
    allowlist or a pattern (a tool name of the fixed list, an enum, a version, a regex-checked name or word), and the key set is
    exact. Anything else raises `Integrity` and nothing is printed or sent."""
    def bad(what: str) -> Integrity:
        return Integrity(f"the report would hold something that is not allowlisted ({what}): not sent, not printed")

    def name(value: Any, what: str) -> None:
        if not (isinstance(value, str) and REPORT_NAME.fullmatch(value) and server_safe(value)):
            raise bad(what)

    def version(value: Any, what: str) -> None:
        if value is not None and not (isinstance(value, str) and REPORT_VERSION.fullmatch(value) and server_safe(value)):
            raise bad(what)

    def flag(value: Any) -> None:
        if value is not None and not isinstance(value, bool):
            raise bad("installed")

    def exact(obj: Any, keys: set[str], what: str) -> dict[str, Any]:
        if not isinstance(obj, dict) or set(obj) != keys:
            raise bad(what)
        return obj

    keys = {"v", "seq", "observedAt", "doctorVersion", "host", "herdr", "docker", "tailscale", "tools"}
    extra = {"folders"} if isinstance(body, dict) and body.get("v") == 2 else set()
    top = exact(body, keys | extra, "keys")
    if top["v"] not in (1, 2) or type(top["v"]) is not int or type(top["seq"]) is not int or not 1 <= top["seq"] < 2**53:
        raise bad("v or seq")
    if top["v"] == 2:
        if not isinstance(top["folders"], list) or len(top["folders"]) > MAX_REPORT_FOLDERS:
            raise bad("folders")
        for f in top["folders"]:
            exact(f, {"project", "projectRevision", "role", "path", "ok", "problem"}, "folder")
            if not (isinstance(f["project"], str) and PROJECT_SLUG_RE.fullmatch(f["project"]) and type(f["projectRevision"]) is int and 1 <= f["projectRevision"] < 2**53):
                raise bad("folder project")
            if f["role"] not in ("root", "extra") or not folder_syntax_ok(f["path"]) or type(f["ok"]) is not bool:
                raise bad("folder")
            if f["problem"] not in (*FOLDER_PROBLEMS, None) or f["ok"] != (f["problem"] is None):
                raise bad("folder problem")
    if not (isinstance(top["observedAt"], str) and REPORT_TIME.fullmatch(top["observedAt"])):
        raise bad("observedAt")
    version(top["doctorVersion"], "doctorVersion")
    if top["doctorVersion"] is None:
        raise bad("doctorVersion")
    h = exact(top["host"], {"label", "os", "arch"}, "host")
    if not label_ok(h["label"]):
        raise bad("label")
    for key in ("os", "arch"):
        if not (isinstance(h[key], str) and REPORT_WORD.fullmatch(h[key]) and server_safe(h[key])):
            raise bad(key)
    herdr = exact(top["herdr"], {"installed", "version", "sessions"}, "herdr")
    flag(herdr["installed"])
    version(herdr["version"], "herdr version")
    if not isinstance(herdr["sessions"], list) or len(herdr["sessions"]) > 64:
        raise bad("sessions")
    for s in herdr["sessions"]:
        exact(s, {"name", "running"}, "session")
        name(s["name"], "session name")
        if not isinstance(s["running"], bool):
            raise bad("running")
    docker = exact(top["docker"], {"installed", "version"}, "docker")
    flag(docker["installed"])
    version(docker["version"], "docker version")
    tail = exact(top["tailscale"], {"installed", "version", "serving"}, "tailscale")
    flag(tail["installed"])
    version(tail["version"], "tailscale version")
    if not isinstance(tail["serving"], bool):
        raise bad("serving")
    if not isinstance(top["tools"], list) or len(top["tools"]) > 64:
        raise bad("tools")
    for t in top["tools"]:
        exact(t, {"tool", "profile", "installed", "version", "auth", "authMethod", "providers", "capabilities", "errorCode"}, "tool")
        if t["tool"] not in DOCTOR_TOOLS or t["profile"] != "default":
            raise bad("tool")
        flag(t["installed"])
        version(t["version"], "tool version")
        if t["auth"] not in AUTH_VALUES:
            raise bad("auth")
        if t["authMethod"] is not None:
            name(t["authMethod"], "authMethod")
        if not isinstance(t["providers"], list) or len(t["providers"]) > 16:
            raise bad("providers")
        for p in t["providers"]:
            name(p, "provider")
        if t["capabilities"] != []:
            raise bad("capabilities")
        if t["errorCode"] is not None and not (isinstance(t["errorCode"], str) and ERROR_CODES.fullmatch(t["errorCode"])):
            raise bad("errorCode")
    return body


def report_bytes(body: dict[str, Any]) -> bytes:
    """The exact bytes of a report: what a PUT sends and what `--json` prints (one line)."""
    return json.dumps(validate_report(body), separators=(",", ":")).encode()


def report_body(label: str, version: str, seq: int, collected: dict[str, Any], observed_at: str | None = None, folders: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The one place a report is put together (the install's doctor and the deploy host's folder report both use it)."""
    import platform
    from datetime import datetime, timezone

    body = {
        "v": 1 if folders is None else 2,
        "seq": seq,
        "observedAt": observed_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
        "doctorVersion": version if REPORT_VERSION.fullmatch(version) else "0",
        "host": {
            "label": label if label_ok(label) else "local",
            "os": (platform.system() or "unknown").lower(),
            "arch": platform.machine() or "unknown",
        },
        "herdr": collected["herdr"],
        "docker": collected["docker"],
        "tailscale": collected["tailscale"],
        "tools": collected["tools"],
    }
    if folders is not None:
        body["folders"] = folders
    return body


# -- project folders (CL-43 O7) --------------------------------------------------------------------------


FOLDER_PROBLEMS = ("missing", "not_directory", "unreadable", "symlink", "not_owned", "outside_roots")
MAX_APPROVED_ROOTS = hostpath.MAX_APPROVED_ROOTS
MAX_REPORT_FOLDERS = hostpath.MAX_REPORT_FOLDERS
folder_syntax_ok = hostpath.folder_syntax_ok  # CL-592.6: the judge and its constants live in hostpath.py, one copy for this script and crewhub.py


def approved_roots(layout: Layout, env: dict[str, str] | None = None) -> list[str]:
    """`[folders] approved_roots = ["/home/ann", ...]` in `host.toml`; the user's home only when the file does not exist or has no such
    setting. Set on the machine only: no API and no key writes it. ANYTHING invalid (a file that cannot be read or parsed, `folders`
    that is not a table, a value that is not a list of at most 16 valid, normalised folders) is NO root at all (every folder is then
    `outside_roots`): a typo never widens what is allowed."""
    env = os.environ if env is None else env
    home = env.get("HOME") or str(Path.home())
    try:
        raw = _host_toml_bytes(layout)
    except _HostTomlUnusable:
        return []
    return hostpath.roots_from_host_toml(raw, home)  # CL-592.6 C: the rule lives in hostpath.py; reading the file stays here


parse_folder_lines = hostpath.parse_folder_lines  # CL-592.6 B2: the parser lives in hostpath.py, one copy for this script and crewhub.py


# -- the gate slots (CL-118): the owner's number, applied as the load guard's target ------------------------------------------


GATE_POOLS = {"gateSlots": ("gate-slots", 2), "lightSlots": ("light-slots", 1)}  # settings key -> (pool directory, the pool's floor)
GATE_SLOT_MAX = 9  # one digit, in the guard and in `ekinsol-gate-slot` alike


def gate_state_root(env: dict[str, str] | None = None) -> Path:
    """`~/.local/state/<instance>`, where the gate semaphores keep their pools (not this install's directories: the deploy lead's guard owns them)."""
    env = os.environ if env is None else env
    try:
        default = _load_sibling("instance").state_root(env)
    except ValueError as exc:
        # say() redacts the entire line if it contains the CHL_ prefix.
        raise Usage(str(exc).replace("CHL_INSTANCE", "the installation name")) from None
    return Path(env.get("CHL_GATE_STATE_ROOT") or default)


def _own_directory(path: Path | str, dir_fd: int | None = None) -> int:
    """Open a directory without following a link and check it is ours and writable by us alone. Returns the descriptor."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022:
            raise PermissionError(errno.EACCES, "not a directory of this user, or writable by others")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _read_target(fd: int) -> str | None:
    try:
        tfd = os.open("target", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=fd)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(tfd).st_mode):
            return None
        return os.read(tfd, 16).decode("ascii", "replace")
    finally:
        os.close(tfd)


def apply_gate_pool(root_fd: int, pool: str, floor: int, wanted: int) -> str:
    """Make `<pool>/target` say `wanted` (never below the pool's floor) and return what happened, one short sentence.

    Only `target` is written: the guard (the deploy lead, every five minutes) decides `slots`, so the load guard stays in charge: it lowers
    the count in force at once when the machine is overloaded and raises it to the target only when the load allows. The slot
    lock files that a count above the current one needs are created first (a Codex lane has a read-only state directory and
    cannot make them), with the mode the gate script gives them. The write is a temporary file of our own name in the same directory
    and a rename, the guard's own way; the format is one digit and a newline."""
    wanted = max(wanted, floor)
    try:
        fd = _own_directory(pool, root_fd)
    except OSError:
        return f"{pool}: not applied (the directory is missing, a link, or not private to this user)"
    made_tmp = False  # unlink only what THIS run created: a leftover of the same name is not ours to remove
    try:
        if _read_target(fd) == f"{wanted}\n":
            return f"{pool}: target {wanted} already"
        for n in range(1, wanted + 1):
            for name in (f"slot-{n}.lock", f"slot-{n}.lock.who"):
                try:
                    made = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=fd)
                except FileExistsError:
                    continue
                try:
                    os.fchmod(made, 0o644)  # a user unit's umask (0077) must not make them unreadable to the gate script
                finally:
                    os.close(made)
        tmp = f"target.tmp.{os.getpid()}"
        tfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=fd)
        made_tmp = True
        try:
            os.write(tfd, f"{wanted}\n".encode())
            os.fchmod(tfd, 0o644)
            os.fsync(tfd)
        finally:
            os.close(tfd)
        os.rename(tmp, "target", src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
        return f"{pool}: target set to {wanted}"
    except OSError as exc:
        if made_tmp:
            with contextlib.suppress(OSError):
                os.unlink(f"target.tmp.{os.getpid()}", dir_fd=fd)
        return f"{pool}: not applied ({errno.errorcode.get(exc.errno or 0, 'error')})"
    finally:
        os.close(fd)


def _plain_file_of_ours(info: os.stat_result, what: str) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid()) or stat.S_IMODE(info.st_mode) & 0o022:
        raise Refused(f"{what} is not a plain file of ours (or root's) that others cannot write")


def _no_link_route(path: Path, what: str) -> None:
    """The route to `path` has no symbolic link anywhere (every ancestor included), and no `..`."""
    if not path.is_absolute() or ".." in path.parts:
        raise Refused(f"{what} {path} must be an absolute path with no `..` in it")
    if os.path.realpath(path) != str(path):
        raise Refused(f"{what} {path} goes through a symbolic link: gate-sync works only on a route with none")


def gate_sync_preflight(home: Path | None = None, here: Path | None = None) -> None:
    """Judged BEFORE anything is read or written (CL-118, the outside review #298 P2/P1): the user's home, the checkout this script runs from (no link on its
    route, under the home, every module and any bytecode a plain file of ours that others cannot write) and the configuration directory that
    holds the host key. The unit starts python with -I -B (no script directory, no PYTHON* variables, no user site, no bytecode written), so
    nothing of the checkout runs before this; the entry script itself runs before any check can, which is accepted (the checkout is in the
    user's own home: changing it takes the same user). Defence in depth against another local user: a loose ancestor, a link, a loose module."""
    home = Path(os.environ.get("HOME") or Path.home()) if home is None else home
    _no_link_route(home, "the home")
    check_ancestry(home)
    clients = Path(__file__).absolute().parent if here is None else here
    _no_link_route(clients, "the checkout")
    if not clients.is_relative_to(home):
        raise Refused(f"{clients} is not under {home}")
    check_ancestry(clients)
    for module in sorted(clients.glob("*.py")):
        _plain_file_of_ours(os.lstat(module), str(module))
    cache = clients / "__pycache__"  # bytecode python would load instead of the source
    if os.path.lexists(cache):
        if not stat.S_ISDIR(os.lstat(cache).st_mode):
            raise Refused(f"{cache} is not a plain directory (a link?)")
        check_ancestry(cache)
        for pyc in sorted(cache.iterdir()):
            _plain_file_of_ours(os.lstat(pyc), str(pyc))


def check_gate_route(root: Path, home: Path | None = None) -> None:
    """The gate state directory (`~/.local/state/<instance>`): under the home, no link on the route, every ancestor from `/` down ours or root's
    and not writable by group or others. Only then is it opened (`_own_directory`, O_NOFOLLOW) and everything below it done relative to
    that descriptor. Without this a link or a writable ancestor could send the write to another user's tree (the outside review #298 P1)."""
    home = Path(os.environ.get("HOME") or Path.home()) if home is None else home
    _no_link_route(root, "the gate state directory")
    if not root.is_relative_to(home):
        raise Refused(f"the gate state directory {root} is not under {home}")
    check_ancestry(root)


def apply_managed(managed: dict[str, int]) -> int:
    """Write the numbers the owner set (a pool whose number is not set is not in `managed`: untouched) as the guard's `target`, under the gate state
    directory judged first. Never `slots`."""
    root = gate_state_root()
    if not os.path.lexists(root):
        raise Prerequisite(f"the gate state directory ({root}) is missing")
    check_gate_route(root)
    try:
        root_fd = _own_directory(root)
    except OSError:
        raise Prerequisite(f"the gate state directory ({root}) is missing, a link, or not private to this user") from None
    try:
        for key, value in managed.items():
            pool, floor = GATE_POOLS[key]
            say(f"gate-sync: {apply_gate_pool(root_fd, pool, floor, value)}", sys.stdout)
    finally:
        os.close(root_fd)
    return EXIT_OK


def cmd_gate_sync(layout: Layout, args: argparse.Namespace) -> int:
    """`gate-sync --deploy`: pull the owner's gate-slot numbers and apply the ones that are set (CL-118, CL-156), on a DEPLOY host, by a small user
    timer every five minutes. A pool the owner does not manage (null) is left exactly as it is. Plain `gate-sync` (an install's) is retired (CL-672)."""
    if not getattr(args, "deploy", False):
        raise Refused(RETIRED)  # CL-672 step 2: plain gate-sync was the container install's (road A)
    gate_state_root()  # refuse an invalid pin even when the API is down or no pools are managed
    gate_sync_preflight()
    return cmd_gate_sync_deploy(args)


# -- gate-sync on a DEPLOY host (CL-156) ---------------------------------------------------------------------------------------
#
# A deploy host (crewhub-loops-deploy.sh) has no install manifest and no host key. It reads the owner's two numbers through the LOCAL api socket with an
# agent key, by path only, on a route that already exists: `GET /api/features/global/{gate_slots,light_slots}`. The key is the DEDICATED agent `gate-sync`'s
# (auth/gate_sync.py on the server: a probe pinned by name to exactly those two reads, everything else 403), named in the unit's ExecStart (`--key-file`); it is
# made by the operator on the owner's word, never here. No new route.

DEPLOY_FEATURES = {"gateSlots": "gate_slots", "lightSlots": "light_slots"}  # the pool key -> the api's global feature key
DEPLOY_KEY_MAX = 128


KEY_OUTSIDE_HOME = (
    "the key file is not in a folder under your home: inside this unit's sandbox a key is read only from a folder under your own home "
    "(for example ~/.config/crewhub-loops/secrets, mode 0700); move the key there and name it with --key-file"
)


def key_route_dirs(folder: Path, *, realpath: Callable[[str], str] = os.path.realpath) -> tuple[str, ...]:
    """CL-491 A2, line 201 step B: the directories a user namespace may show as root's (the overflow uid) on the route to a KEY folder.
    Threat model (as in `hostpath`): inside the namespace another user's folder shows as the same unmapped owner as root's. THE ONE INVARIANT of step B:
    no route refused before is accepted; inside a namespace a key folder outside the caller's own real home gets NO unmapped-owner exception at all.
    A key folder that lies STRICTLY below the real home (whole components, both as written and resolved; the home from the password database,
    `pwd.getpwuid(os.getuid()).pw_dir`, never `$HOME`) is judged with the home list (`hostpath.HOME_USERNS_DIRS`); every other key folder, and every folder
    when the home cannot be taken at its word (no entry; empty, relative or with `.`/`..` parts), with NO list: `()`. Outside a namespace no list is ever
    used (`hostpath.check_route` decides with the strict rule alone), so nothing changes there."""
    try:
        home = pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        return ()
    # #1634 r1: a home that is empty, not absolute, or holds `.`/`..` parts (anything normalisation could move: `realpath("")` is the WORKING directory)
    # is no home. Judged BEFORE any normalisation.
    if not isinstance(home, str) or not home.startswith("/") or any(part in (".", "..") for part in home.split("/")):
        return ()
    homes = {os.path.normpath(home), realpath(home)} - {"", "/"}
    written, real = Path(os.path.normpath(folder)), Path(realpath(str(folder)))
    under = lambda p, roots: any(p != Path(h) and p.is_relative_to(h) for h in roots)  # noqa: E731
    if under(written, homes) and under(real, {realpath(home)} - {"", "/"}):
        return hostpath.HOME_USERNS_DIRS
    return ()


# CL-757: the four refusals of the key reader's stricter reading, in fixed words: exit 6, no path of the machine, never a part of the key.
KEY_SHARED_FOLDER = "a folder on the way to the key file can be written by others (a shared folder such as /tmp): keep the key in a folder under your home, mode 0700"
KEY_LINK = "a part of the key file's path is a link: name the key by its real path in --key-file"
KEY_HARD_LINK = "the key file has more than one name (a hard link): make a fresh key with gen-agent-key.sh and name that one"
KEY_TOO_BIG = "the key file holds more than a key: it must hold the key alone, as gen-agent-key.sh writes it"


def key_read_path(path: Path, *, realpath: Callable[[str], str] = os.path.realpath) -> Path:
    """CL-757: the path the key is READ by (every part opened without following a link). Only a home the password database names THROUGH a link (a distro's
    `/home -> /var/home`) is taken resolved, as step A takes it (`key_route_dirs`: the home as written and resolved): a key STRICTLY below the written home
    is read below the resolved home. Every other path is read as given, so a link anywhere else (below the home too) is refused by the reading."""
    try:
        home = pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        return path
    if not isinstance(home, str) or not home.startswith("/") or any(part in (".", "..") for part in home.split("/")):
        return path
    written, real = os.path.normpath(home), realpath(home)
    if written in ("", "/") or real in ("", "/") or written == real:
        return path
    given = Path(os.path.normpath(path))
    if given == Path(written) or not given.is_relative_to(written):
        return path
    return Path(real) / given.relative_to(written)


def _key_dir_rule(_name: str, info: os.stat_result) -> None:
    """CL-757: a folder the key reading holds may not be writable by group or others, sticky or not (the shared rules' sticky exception is for other roads)."""
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise Refused(KEY_SHARED_FOLDER)


def _resolved_once(realpath: Callable[[str], str]) -> Callable[[str], str]:
    """CL-757 r1: each path is resolved ONCE per key reading; every later question about it gets that first answer (a link retargeted meanwhile changes nothing)."""
    answers: dict[str, str] = {}

    def once(given: str) -> str:
        if given not in answers:
            answers[given] = realpath(given)
        return answers[given]

    return once


def _judge_key_route(folder: Path, resolve: Callable[[str], str]) -> None:
    """The route to a key folder: every directory ours or root's and not writable by others, with the shared rule (`hostpath`, CL-154). Inside the unit's user
    namespace root's directories show as the overflow uid, and only the directories of ONE fixed list are taken for root's: `key_route_dirs` (CL-491 A2)."""
    dirs = key_route_dirs(folder, realpath=resolve)
    try:
        hostpath.check_route(folder, dirs, include_self=True)
    except hostpath.Refused as exc:
        # CL-491 A2 step B: inside a namespace a key outside the home has no exception: when the refusal's REASON is an unmapped owner (the one case this
        # step creates), ONE fixed sentence that says where a key belongs (no path, no key). Every other refusal (outside a namespace: the strict rule; under
        # the home: the home list; a writable directory, a foreign owner, a link) keeps today's sentence, word for word. The walk goes from `/` down and the
        # FIRST failing directory decides, as on main; within one directory the unmapped-owner test comes first.
        if not dirs and hostpath.in_user_namespace() and isinstance(exc, hostpath.UnmappedOwner):
            raise Refused(KEY_OUTSIDE_HOME) from None
        raise Refused(str(exc)) from None


def read_agent_key_file(path: Path, shape: "re.Pattern[str] | None" = None, *, realpath: Callable[[str], str] | None = None) -> str:
    """An agent key from its file: absolute, no `..`; opened without following a link; a regular file of this user with mode 0400 (the mode `gen-agent-key.sh`
    writes), at most 128 bytes, a plain token. Errors name the path and the reason, never the content; the key is never printed."""
    if not path.is_absolute() or ".." in path.parts:
        raise Usage("--key-file must be an absolute path with no `..` in it")
    # The route to the key: every directory ours or root's and not writable by others, with the shared rule (`hostpath`, CL-154). Inside the unit's user
    # namespace root's directories show as the overflow uid, and only the directories of ONE fixed list are taken for root's: `key_route_dirs` (CL-491 A2).
    # CL-757 r1: the path is resolved ONCE (`key_read_path`: only a home named through a link). r2: the route AS WRITTEN is judged exactly as on main (its
    # links and their owners included: every refusal of main stays), THEN, when the home was resolved, the resolved route too; only then is the key read,
    # through the resolved path.
    resolve = _resolved_once(realpath or os.path.realpath)
    reading = key_read_path(path, realpath=resolve)
    for folder in (path.parent,) if reading == path else (path.parent, reading.parent):
        _judge_key_route(folder, resolve)
    # CL-757: then the reading itself, through the ONE reader of a secret file (`hostpath.read_private`): every part from `/` opened without following a
    # link (a link refused: KEY_LINK), every held folder not writable by others, sticky or not (KEY_SHARED_FOLDER), the file regular, ours, 0400 and with
    # ONE link (KEY_HARD_LINK), and a bounded read: more than a key and a line end (`\n` or `\r\n`) is refused (KEY_TOO_BIG). A failed open keeps today's kind.
    def refuse(reason: str, os_error: bool) -> HostError:
        if " is a link. " in reason:
            return Refused(KEY_LINK)
        if reason == "more than one link to the file":
            return Refused(KEY_HARD_LINK)
        if os_error:
            return Prerequisite(f"the key file {path} cannot be opened ({reason})")
        return Refused(f"the key file {path} must be a regular file of this user with mode 0400")

    raw = hostpath.read_private(reading, str(reading.parent), (0o400,), DEPLOY_KEY_MAX + 3, refuse, "--key-file", check_dir=_key_dir_rule)
    if len(raw) > DEPLOY_KEY_MAX + 2:
        raise Refused(KEY_TOO_BIG)
    text = raw.decode("ascii", "replace").strip()
    if not 16 <= len(text) <= DEPLOY_KEY_MAX or not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise Refused(f"the key file {path} does not hold a key of the right shape")
    if shape is not None and not shape.fullmatch(text):
        raise Refused("the credential file does not hold the kind of credential this command needs (a host credential, not an agent one)")  # (no path: its name holds a word the output filter blanks)
    return text


class _UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


T = TypeVar("T")
SOCKET_WAIT_S = 20.0  # CL-205: how long a request waits for an API socket that is missing or refusing
_sleep = time.sleep  # the two the wait uses, in one place so a test can drive the clock
_now = time.monotonic


def socket_wait_s() -> float:
    """`CREWHUB_SOCKET_WAIT_S` (0 to 30; 0 = never wait), else SOCKET_WAIT_S."""
    try:
        return min(max(float(os.environ.get("CREWHUB_SOCKET_WAIT_S", SOCKET_WAIT_S)), 0.0), 30.0)
    except ValueError:
        return SOCKET_WAIT_S


def while_socket_absent(action: Callable[[], T]) -> T:
    """Run `action`; when the API socket is not there (`SocketMissing`) or refuses the connection, wait and run it again, for at most `socket_wait_s()` (one line on stderr
    when a wait was needed). The attempt that fails this way never reached the API, so repeating it is safe; an answer of the API and every other failure end it at once."""
    deadline = _now() + socket_wait_s()
    delay, told = 1.0, False
    while True:
        try:
            return action()
        except (SocketMissing, FileNotFoundError, ConnectionRefusedError) as exc:
            left = deadline - _now()
            if left <= 0:
                raise
            if not told:
                told = True
                say(f"crewhub: the API socket is not ready ({type(exc).__name__}); retrying for up to {int(left)} s")  # the one output point; our own words
            _sleep(min(delay, left))
            delay = min(delay * 2, 8.0)


def judge_api_socket(socket_path: Path) -> None:
    """The API socket of a deploy host, judged before it is opened: absolute, no `..`; the route to it by the shared rule with the system directories chosen by where it is
    (`socket_route_dirs`: under the caller's home, or the API's default `/run/crewhub-loops`); a socket (not a link) of this user or root."""
    if not socket_path.is_absolute() or ".." in socket_path.parts:
        raise Usage("--socket must be an absolute path with no `..` in it")
    _as_refused(hostpath.check_route, socket_path.parent, socket_route_dirs(socket_path), include_self=True)
    try:
        info = os.lstat(socket_path)
    except OSError as exc:
        raise (SocketMissing if exc.errno in (errno.ENOENT, errno.ENOTDIR) else Prerequisite)(f"the api socket {socket_path} is not there") from None
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid not in (0, os.getuid()):
        raise Refused(f"{socket_path} is not a socket of this user (or root)")


def fetch_deploy_settings(socket_path: Path, key: str) -> dict[str, int | None] | None:
    """The two numbers through the api socket: `{gateSlots, lightSlots}`, each 1 to 9 or None. The socket is judged first (absolute, no `..`, a socket of this user
    or root, not a link); the answer must be exactly the feature shape with a number the gate script takes, else the whole answer is not trusted (None).

    CL-600: each request goes through `unix_request`, so the judge, the connect and the request are ALL inside the CL-205 wait (a deploy's API swap leaves a socket that is
    missing or refusing for a few seconds). When the wait runs out with no answer at all, `SocketMissing`, `FileNotFoundError` or `ConnectionRefusedError` is RAISED to the caller
    (no answer is not "an answer that cannot be used"); an answer that is a refusal, an older server's 404, a bad shape, and any other failure (a timeout, a reset) stay `None`."""
    out: dict[str, int | None] = {}
    for pool, feature in DEPLOY_FEATURES.items():
        try:
            status, raw = unix_request(socket_path, "GET", f"/api/features/global/{feature}", key, limit=4097)
        except (SocketMissing, FileNotFoundError, ConnectionRefusedError):
            raise
        except (OSError, http.client.HTTPException):
            return None
        if status != 200 or len(raw) > 4096:
            return None
        try:
            data = json.loads(raw)
            value = data["feature"]["value"]
            if data["feature"]["key"] != feature:
                return None
        except (ValueError, KeyError, TypeError):
            return None
        if value is not None and not (type(value) is int and 1 <= value <= GATE_SLOT_MAX):
            return None
        out[pool] = value
    return out


def cmd_gate_sync_deploy(args: argparse.Namespace) -> int:
    socket_arg, key_arg = getattr(args, "socket", None), getattr(args, "key_file", None)
    if not socket_arg or not key_arg:
        raise Usage("gate-sync --deploy needs --socket PATH and --key-file PATH (the unit names them)")
    for given, name in ((socket_arg, "--socket"), (key_arg, "--key-file")):  # both judged before anything is opened
        if not Path(given).is_absolute() or ".." in Path(given).parts:
            raise Usage(f"{name} must be an absolute path with no `..` in it")
    key = read_agent_key_file(Path(key_arg))
    try:
        wanted = fetch_deploy_settings(Path(socket_arg), key)
    except (SocketMissing, FileNotFoundError, ConnectionRefusedError):
        # CL-600: the API did not answer at all, after the whole wait (a deploy's swap that took longer than the wait, or no API): nothing was written and the unit stays green;
        # the next run (5 minutes) tries again. An answer that cannot be used is NOT this: it stays `Unhealthy` below.
        say("gate-sync (deploy): the server did not answer; nothing changed; the next run tries again", sys.stdout)
        return EXIT_OK
    if wanted is None:
        raise Unhealthy("the server gave no gate settings (an older server, a refusal, or none answered)")
    managed = {pool: value for pool, value in wanted.items() if value is not None}
    if not managed:
        say("gate-sync (deploy): the owner manages no gate slots; nothing to do", sys.stdout)
        return EXIT_OK
    say("gate-sync (deploy): the numbers set in Settings now override the manual pool targets; only `target` is written, never `slots` (the load guard stays in charge)", sys.stdout)
    return apply_managed(managed)


# -- the folder check on a DEPLOY host (CL-183) --------------------------------------------------------------------------------
#
# A deploy host has no install, no doctor and no host.toml, so no folder check was ever reported and every NEW lane create failed `folder_unverified`. This mode
# asks the LOCAL api (through its unix socket, never TCP) which folders to check, checks them with the install doctor's own `check_folder` and `approved_roots`
# (the home, with no host.toml), and reports ONLY that. The key is a host key whose host is enrolled under the label `deploy-folders`: the server pins such a host
# to folder-only reports (`domain/hosts.FOLDERS_ONLY_LABEL`), so the key cannot write tools or executors and cannot read the gate numbers. Made by the operator on
# the owner's word (`scripts/gen-agent-key.sh --scope host`, then `crewhub-hosts enroll --label deploy-folders --local --digest-stdin`), named by path only.

FOLDERS_ONLY_COLLECTED: dict[str, Any] = {
    "herdr": {"installed": None, "version": None, "sessions": []},  # null: "the lookup itself failed": this mode did not look
    "docker": {"installed": None, "version": None},
    "tailscale": {"installed": None, "version": None, "serving": False},
    "tools": [],
}
DEPLOY_FOLDERS_LABEL = "deploy-folders"
DEPLOY_REPORT_VERSION = "0"


def unix_request(socket_path: Path, method: str, path: str, key: str, body: bytes | None = None, *, limit: int = 4096) -> tuple[int, bytes]:
    """One request through the API's unix socket with a bearer key; (status, at most `limit` bytes). The socket is judged first (`judge_api_socket`)."""
    headers = {"Host": "localhost", "Authorization": f"Bearer {key}"}
    if body is not None:
        headers["Content-Type"] = "application/json"

    def once() -> tuple[int, bytes]:
        judge_api_socket(socket_path)
        conn = _UnixHTTP(str(socket_path), 10.0)
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.read(limit)
        finally:
            conn.close()

    return while_socket_absent(once)  # CL-205: a deploy that recreates the API leaves no socket for a few seconds


def deploy_folder_check(args: argparse.Namespace, *, send: bool) -> int:
    """`folders check|report --deploy`: ask, check, print; with `send` also report. Everything judged before anything is opened."""
    if not getattr(args, "deploy", False):
        raise Usage("this needs --deploy (on an install the doctor reports the folders)")
    socket_arg, key_arg, host_id = getattr(args, "socket", None), getattr(args, "key_file", None), getattr(args, "host_id", None)
    if not socket_arg or not key_arg or not host_id:
        raise Usage("--deploy needs the api socket, the credential file and the host id as arguments (--socket, --host-id and the file option: the unit names them)")
    if not HOST_ID_RE.fullmatch(host_id):
        raise Usage("--host-id is not a host id (hs_ and twelve characters)")
    for given, name in ((socket_arg, "--socket"), (key_arg, "--key-file")):
        if not Path(given).is_absolute() or ".." in Path(given).parts:
            raise Usage(f"{name} must be an absolute path with no `..` in it")
    gate_sync_preflight()  # the checkout and the home, as every unit of this program: nothing runs from a place others could have changed
    key = read_agent_key_file(Path(key_arg), CREDENTIAL_RE)
    try:
        status, raw = unix_request(Path(socket_arg), "GET", f"/api/hosts/{host_id}/folders", key, limit=64 * 1024 + 1)
    except (OSError, http.client.HTTPException):
        raise Unhealthy("the api did not answer on its socket") from None
    lines = parse_folder_lines(raw) if status == 200 else None
    if lines is None:
        raise Unhealthy("the server did not give the list of folders (a refusal, an older server, or none answered)")
    checked = check_folders(lines, approved_roots(Layout.from_env()))  # the install doctor's rule: the home only when there is no host.toml
    if getattr(args, "json", False):
        say(json.dumps(redact_json({"folders": checked}), separators=(",", ":")), sys.stdout)
    else:
        say(render_folders(checked), sys.stdout)
    if send:
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        body = report_body(DEPLOY_FOLDERS_LABEL, DEPLOY_REPORT_VERSION, int(now.timestamp()), FOLDERS_ONLY_COLLECTED, now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z", checked)
        try:
            code, _ = unix_request(Path(socket_arg), "PUT", f"/api/hosts/{host_id}/report", key, report_bytes(body))
        except (OSError, http.client.HTTPException):
            raise Unhealthy("the api did not answer on its socket") from None
        if code == 409:
            raise Unhealthy("a newer report is stored already (the clock of this machine went back?): nothing was changed")
        if code == 429:
            raise Unhealthy("the server takes one report in five seconds: try again")
        if code != 204:
            raise Unhealthy(f"the server did not take the report (status {code}): is this host enrolled as {DEPLOY_FOLDERS_LABEL}?")
        say(f"folders report (deploy): {len(checked)} folder(s) checked, {sum(1 for c in checked if c['ok'])} ok; reported", sys.stdout)
        return EXIT_OK  # the report is the result; a folder with a problem is in it and in the output, not a failed run
    return EXIT_OK if all(c["ok"] for c in checked) else EXIT_FOLDERS


PROJECT_SLUG_RE = hostpath.PROJECT_SLUG_RE
check_folders = hostpath.check_folders


FOLDER_WORDS = {
    "missing": "missing", "not_directory": "not a directory", "unreadable": "cannot be read", "symlink": "a symbolic link on the way",
    "not_owned": "not owned by you, or under a directory somebody else can change", "outside_roots": "outside the approved folders (approved_roots in host.toml)",
}


def render_folders(checked: Sequence[dict[str, Any]]) -> str:
    if not checked:
        return "no project folders to check"
    return "\n".join(f"{c['project']} {c['role']} {c['path']}: {'ok' if c['ok'] else FOLDER_WORDS[c['problem']]}" for c in checked)


def cmd_folders(layout: Layout, args: argparse.Namespace) -> int:
    """`folders check`: the same questions the doctor asks the server and the same checks on this machine, printed. Sends NOTHING. `--deploy` is the mode of a
    deploy host (CL-183); `folders report --deploy` is the one that reports."""
    if getattr(args, "folders_command", "check") == "report":
        return deploy_folder_check(args, send=not args.dry_run)
    if getattr(args, "deploy", False):
        return deploy_folder_check(args, send=False)
    raise Refused(RETIRED)  # CL-672 step 2: plain `folders check` was the container install's (road A)


# -- the command ---------------------------------------------------------------------------------------


HOST_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")  # the server's LABEL_RE (auth/hosts.py): checked here before it goes into argv


# -- the command line ----------------------------------------------------------------------------------


def say(text: str, file: Any = None, *, trusted: bool = False) -> None:
    """THE output point of this program, stdout and stderr alike (a test reads this file to prove nothing else prints):
    every line of `text` passes `redact_line` (the whole message, no clipping first), so a name or a value that docker,
    the server or the shell put into it cannot be printed.

    `trusted=True` prints ONE line as it is: the doctor's `--json` report body, which is built only from allowlisted,
    validated fields (`validate_report` refuses anything else before it gets here) and must be the exact bytes a PUT would
    send. A test pins that this is the only call that uses it."""
    file = file or sys.stderr
    if trusted:
        if "\n" in text:
            raise ValueError("a trusted line is one line")
        print(text, file=file)
    else:
        for line in text.splitlines() or [""]:
            print(redact(line), file=file)
    file.flush()


def redact_json(value: Any) -> Any:
    """The same JSON with EVERY string (values and keys, at any depth) passed through `redact`."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {redact(str(k)): redact_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_json(v) for v in value]
    return value


def say_own(text: str, file: Any = None) -> None:
    """One line made of this program's own words and its own paths, never of what docker, the server or a file said:
    the install's progress, and the one-time setup code on a terminal. It is printed as it is (made plain), because the
    log filter would take the word it has to say for a secret. A test lists every caller."""
    say(plain(text), file or sys.stdout, trusted=True)


def nearest_existing(path: Path) -> Path:
    while not os.path.lexists(path):
        path = path.parent
    return path


def _as_refused(call: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """The shared checks (`clients/hostpath.py`, CL-154) raise `hostpath.Refused`; here a refusal is a `Refused` with its exit code (6)."""
    try:
        return call(*args, **kwargs)
    except hostpath.Refused as exc:
        raise Refused(str(exc)) from None


def check_ancestry(path: Path) -> None:
    """The installer's ancestry rule for a route under the user's home or a state directory (`hostpath.check_route`): every directory on the route,
    a link's targets too, belongs to root or to this user and is not writable by group or others (a sticky one excepted); `path` itself too. Inside a
    REAL user namespace (a sandboxed user unit: the doctor, gate-sync) root's directories show as the overflow uid, and there only `/`, `/home`, `/var`
    and `/var/home` may be taken for root's (`hostpath.HOME_USERNS_DIRS`). Else `Refused` (exit 6), before anything is written."""
    _as_refused(hostpath.check_route, path, hostpath.HOME_USERNS_DIRS, include_self=True)


def make_root(path: Path) -> int:
    """XC, XD or XS as an open descriptor, made when missing: its parent's ancestry is checked, a missing parent chain is made
    (0755, ours), the directory itself is made 0700 relative to its parent's descriptor, and then it is opened and judged
    (`open_dir`: no link, ours, exactly 0700). Every later write goes through the descriptor."""
    if ".." in path.parts or not path.is_absolute():
        raise Refused(f"{path} must be an absolute path with no `..` in it")
    check_ancestry(nearest_existing(path.parent))
    parent = path.parent
    missing: list[Path] = []
    while not os.path.lexists(parent):
        missing.append(parent)
        parent = parent.parent
    for each in reversed(missing):
        os.mkdir(each, 0o755)  # ours, made inside a directory that was just checked: not writable by anyone else
    check_ancestry(path.parent)
    parent_fd = os.open(os.path.realpath(path.parent), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        try:
            os.mkdir(path.name, 0o700, dir_fd=parent_fd)
        except FileExistsError:
            pass
    finally:
        os.close(parent_fd)
    return open_dir(path)


def open_dir(path: Path, *, exact: int | None = 0o700) -> int:
    """Open a directory ONCE, as a file descriptor, and judge THE OPENED DIRECTORY (fstat), not the path: no link at the last
    component (O_NOFOLLOW), a directory (O_DIRECTORY), this user's, and mode EXACTLY `exact` (0700; None: not writable by
    group or others, for the user's `~/.local/bin`: the user fixes a 0775 one with `chmod go-w`). Everything below is then done relative to this descriptor
    (openat, renameat, unlinkat), never through the path again. The reasoning that makes this enough: a process of the SAME user can do
    anything with this user's files anyway, so the one thing to rule out is another user's write access, and that is what
    owner, mode and no-link establish (docs/install.md, the threat model)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise Refused(f"{path} must be a real directory (not a link) of this user, mode 0700: it is not, or cannot be opened") from None
    info = os.fstat(fd)
    mode = stat.S_IMODE(info.st_mode)
    if info.st_uid != os.getuid() or (mode != exact if exact is not None else bool(mode & 0o022)):
        os.close(fd)
        if exact is None and info.st_uid == os.getuid():
            raise Refused(f"{path} is writable by group or others: run this, then run the installer again:\n    chmod go-w {path}")
        if exact == 0o700 and info.st_uid == os.getuid() and mode & 0o077:
            raise Refused(f"{path} must not be accessible by others (chmod 700 {path}); it is mode {mode:04o}")
        want = "mode 0700" if exact is not None else "not writable by group or others"
        raise Refused(f"{path} must belong to this user and be {want} (it is owner {info.st_uid}, mode {mode:04o})")
    return fd


def _remove_contents(dfd: int) -> None:
    for name in [e.name for e in os.scandir(dfd)]:
        info = os.lstat(name, dir_fd=dfd)
        if stat.S_ISDIR(info.st_mode):
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
            try:
                _remove_contents(child)
            finally:
                os.close(child)
            os.rmdir(name, dir_fd=dfd)
        else:
            os.unlink(name, dir_fd=dfd)


# -- backup, restore, uninstall (CL-43 O9a, PR A) -----------------------------------------------------------
#
# `backup`: the database (an online SQLite backup read from the host side, then integrity-checked) and the uploads, in ONE tar under
# XS/backup with a BACKUP.json that says what version and schema made it and the sha256 of each part. Never the secrets, the env file
# or anything of XC: the password hashes and key digests are in the database, the key FILES are not. `restore`: verifies the file
# first, stops the stack, KEEPS what it replaces under XS/backup/replaced-<time>, and starts the CURRENT release again; if that does
# not become healthy it stops it, puts the replaced files back and starts again. `uninstall`: removes only what the manifest records
# (and only unmodified files); data and secrets stay unless `--purge-data` AND the project name typed.
#
# The threat model is the installer's: another local user is in scope, the same user inside their own 0700 directories is not. So every
# directory these commands work in is opened once, judged on the descriptor (`open_dir`: no link, ours, exactly 0700) and the work is done
# relative to it; a file is read with `O_NOFOLLOW`, a link is never followed, nothing is removed by a pattern: only names the manifest records,
# a work directory of a fixed name that this command makes, and (`--purge-data`) the contents of the install's own three directories.

BACKUP_SCHEMA = 1
BACKUP_DB, BACKUP_UPLOADS, BACKUP_META = "crewhub.db", "uploads.tar", "BACKUP.json"
BACKUP_MAX_ENTRIES = 1_000_000  # files and directories of an uploads tree
BACKUP_WORK = ".work"  # the one work directory of backup and restore (they never run together: the lock); a killed run's is replaced
OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC


def now_stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def need_install(layout: Layout) -> tuple[dict[str, Any], Install]:
    """The manifest of this install and the install it names, or a refusal: these commands act on an install that exists."""
    manifest = read_manifest(layout)
    if manifest is None:
        raise Refused("there is no install here (no manifest): nothing to do")
    return manifest, load_install(layout, manifest)


def _ro_uri(path: Path) -> str:
    return "file:" + urllib.parse.quote(str(path)) + "?mode=ro"


def database_facts(path: Path) -> int:
    """The `user_version` of a SQLite file, after `integrity_check` said ok. Opened read-only; anything else is an `Integrity`."""
    try:
        conn = sqlite3.connect(_ro_uri(path), uri=True, timeout=5)
        try:
            ok = conn.execute("PRAGMA integrity_check").fetchall()
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise Integrity(f"the database is not a usable SQLite file ({exc.__class__.__name__})") from None
    if ok != [("ok",)]:
        raise Integrity("the database failed its integrity check")
    return version


def _safe_member_name(name: str) -> bool:
    parts = name.split("/")
    return bool(name) and len(name) <= 1024 and not name.startswith("/") and all(p not in ("", ".", "..") and len(p) <= 255 and not CONTROL.search(p) for p in parts)


def remove_tree_at(parent_fd: int, name: str) -> None:
    """A directory directly under `parent_fd`, emptied and removed through descriptors: a link is removed as a link, never followed.
    Only ever called with a name this program made (the work directory, a release directory the manifest records)."""
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent_fd)
    try:
        if os.fstat(fd).st_uid != os.getuid():
            raise Refused(f"{name} is not this user's: not removed")
        _remove_contents(fd)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent_fd)


def check_data_dirs(layout: Layout) -> int:
    """XS/state, XS/uploads and XS/backup (made 0700 when it is the one missing) are real directories of this user, exactly 0700, and
    the database is a plain file of this user. Returns the descriptor of XS/backup."""
    needs_host_database("this command")
    for path in (layout.state, layout.state / "state", layout.state / "uploads"):
        os.close(open_dir(path))
    try:
        info = os.lstat(layout.database)
    except OSError:
        raise Integrity(f"there is no database at {layout.database}") from None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise Integrity(f"{layout.database} is not a plain file of this user")
    xs_fd = open_dir(layout.state)
    try:
        try:
            os.mkdir("backup", 0o700, dir_fd=xs_fd)
        except FileExistsError:
            pass
    finally:
        os.close(xs_fd)
    return open_dir(layout.state / "backup")


def fresh_work_dir(layout: Layout, backups_fd: int, folder: Path | None = None) -> tuple[Path, int]:
    """`XS/backup/.work`, made empty (the leftover of a killed run is this command's own and is replaced) and opened: its descriptor too."""
    try:
        info = os.lstat(BACKUP_WORK, dir_fd=backups_fd)
    except FileNotFoundError:
        info = None
    if info is not None:
        if stat.S_ISDIR(info.st_mode):
            remove_tree_at(backups_fd, BACKUP_WORK)
        else:
            os.unlink(BACKUP_WORK, dir_fd=backups_fd)
    os.mkdir(BACKUP_WORK, 0o700, dir_fd=backups_fd)
    fd = os.open(BACKUP_WORK, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=backups_fd)
    return (folder or layout.state / "backup") / BACKUP_WORK, fd


def drop_work_dir(backups_fd: int) -> None:
    try:
        remove_tree_at(backups_fd, BACKUP_WORK)
    except (OSError, HostError):
        pass  # what is left is replaced by the next run


def make_uploads_tar(uploads: Path, out: Any) -> list[str]:
    """The uploads tree as a tar written to `out`: directories and regular files only. A link, a socket, a FIFO or a device is NOT followed
    or read (a FIFO would hang): it is skipped and named in the returned list. Entries are 0700 and 0600. A directory that cannot be read
    is an error, not a silent gap."""
    skipped: list[str] = []
    count = 0

    def unreadable(exc: OSError) -> None:
        raise Integrity(f"the uploads cannot be read for the backup ({exc.__class__.__name__})")

    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for dirpath, dirnames, filenames in os.walk(uploads, followlinks=False, onerror=unreadable):
            dirnames.sort()
            here = Path(dirpath)
            for name in [*dirnames, *sorted(filenames)]:
                path = here / name
                rel = path.relative_to(uploads).as_posix()
                count += 1
                if count > BACKUP_MAX_ENTRIES:
                    raise Refused("the uploads tree has too many entries to back up")
                if not _safe_member_name(rel):
                    skipped.append(rel)
                    continue
                try:
                    info = os.lstat(path)
                except OSError:
                    skipped.append(rel)
                    continue
                entry = tarfile.TarInfo(rel)
                entry.mtime, entry.uid, entry.gid, entry.uname, entry.gname = int(info.st_mtime), 0, 0, "", ""
                if stat.S_ISDIR(info.st_mode):
                    entry.type, entry.mode = tarfile.DIRTYPE, 0o700
                    tar.addfile(entry)
                elif stat.S_ISREG(info.st_mode):
                    try:
                        fd = os.open(path, OPEN_FLAGS | os.O_NONBLOCK)
                    except OSError:
                        skipped.append(rel)
                        continue
                    with os.fdopen(fd, "rb") as handle:
                        now = os.fstat(handle.fileno())
                        if not stat.S_ISREG(now.st_mode):
                            skipped.append(rel)
                            continue
                        entry.size, entry.mode = now.st_size, 0o600  # the size of the file as it is opened: what is read is what is said
                        tar.addfile(entry, handle)
                else:
                    skipped.append(rel)
    return skipped


def _tar_member(tar: "tarfile.TarFile", name: str, size: int, data: Any) -> None:
    entry = tarfile.TarInfo(name)
    entry.size, entry.mode, entry.mtime, entry.uname, entry.gname = size, 0o600, int(time.time()), "", ""
    tar.addfile(entry, data)


def make_backup(layout: Layout, manifest: dict[str, Any], backups_fd: int, folder: Path | None = None) -> tuple[Path, list[str]]:
    """The one tar. Built in the work directory, flushed, then linked into place under a name that does not exist yet (a link, not a
    rename: an existing backup is never overwritten): nobody sees a half file."""
    needs_host_database("backup")
    work, work_fd = fresh_work_dir(layout, backups_fd, folder)
    try:
        db_copy = work / BACKUP_DB
        try:
            src = sqlite3.connect(_ro_uri(layout.database), uri=True, timeout=10)
            try:
                dst = sqlite3.connect(db_copy)
                try:
                    src.backup(dst)
                    dst.execute("PRAGMA journal_mode=DELETE")  # one self-contained file, no write-ahead log of its own
                finally:
                    dst.close()
            finally:
                src.close()
        except sqlite3.Error as exc:
            raise Integrity(f"the database could not be read for the backup ({exc.__class__.__name__})") from None
        user_version = database_facts(db_copy)
        parts: dict[str, dict[str, Any]] = {}
        uploads_fd = os.open(BACKUP_UPLOADS, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=work_fd)
        with os.fdopen(uploads_fd, "w+b") as uploads_file:
            skipped = make_uploads_tar(layout.state / "uploads", uploads_file)
            uploads_file.flush()
            parts[BACKUP_UPLOADS] = {"sha256": _hash_file(uploads_file), "size": os.fstat(uploads_file.fileno()).st_size}
        db_fd = os.open(BACKUP_DB, OPEN_FLAGS, dir_fd=work_fd)
        with os.fdopen(db_fd, "rb") as db_file:
            parts[BACKUP_DB] = {"sha256": _hash_file(db_file), "size": os.fstat(db_file.fileno()).st_size}
        meta = {
            "schema": BACKUP_SCHEMA, "version": manifest["version"], "commit": manifest["commit"], "install_id": manifest["install_id"],
            "user_version": user_version, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "parts": parts,
        }  # fmt: skip
        meta_bytes = json.dumps(meta, sort_keys=True, indent=1).encode()
        out_fd = os.open("out.tar", os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=work_fd)
        with os.fdopen(out_fd, "w+b") as out_file:
            with tarfile.open(fileobj=out_file, mode="w", format=tarfile.PAX_FORMAT) as tar:
                for name in (BACKUP_DB, BACKUP_UPLOADS):
                    fd = os.open(name, OPEN_FLAGS, dir_fd=work_fd)
                    with os.fdopen(fd, "rb") as handle:
                        _tar_member(tar, name, parts[name]["size"], handle)
                _tar_member(tar, BACKUP_META, len(meta_bytes), io.BytesIO(meta_bytes))
            out_file.flush()
            os.fsync(out_file.fileno())
        stamp = now_stamp()
        counter = 0
        while True:
            name = f"crewhub-backup-{manifest['version']}-{stamp}" + (f"-{counter}" if counter else "") + ".tar"
            try:
                os.link("out.tar", name, src_dir_fd=work_fd, dst_dir_fd=backups_fd)
                break
            except FileExistsError:
                counter += 1
        os.fsync(backups_fd)
        return (folder or layout.state / "backup") / name, skipped
    finally:
        os.close(work_fd)
        drop_work_dir(backups_fd)


def _hash_file(handle: Any) -> str:
    digest = hashlib.sha256()
    handle.seek(0)
    for block in iter(lambda: handle.read(1 << 20), b""):
        digest.update(block)
    return digest.hexdigest()


def cmd_backup(layout: Layout, args: argparse.Namespace) -> int:
    needs_host_database("backup")
    need_install(layout)
    with Lock(layout, command="backup"):
        manifest, _install = need_install(layout)  # again, under the lock
        backups_fd = check_data_dirs(layout)
        try:
            final, skipped = make_backup(layout, manifest, backups_fd)
        except OSError as exc:
            raise Unhealthy(f"the backup could not be written ({exc.__class__.__name__}: is the disk full?): nothing was kept") from None
        finally:
            os.close(backups_fd)
    say_own(f"ok: backup written to {final}")
    for rel in skipped[:20]:
        say(f"crewhub-loops: left out of the backup (not a plain file or directory): {rel}")
    return EXIT_OK


# -- the installer's own units, the host key and its enrolment (CL-43 O1b PR3) ------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    """argparse echoes what the user typed in its errors (`invalid choice: 'password=...'`): those go through `say`."""

    def error(self, message: str) -> Any:
        say(self.format_usage().rstrip() + "\n" + f"{self.prog}: error: {message}")
        raise SystemExit(EXIT_USAGE)

    def _print_message(self, message: str, file: Any = None) -> None:  # help, usage, version: argparse's own output
        if not message:
            return
        file = file or sys.stdout
        if message in (self.format_help(), self.format_usage()):  # static text built from this file's own constants, never from input
            for line in message.rstrip("\n").splitlines() or [""]:  # split FIRST: `plain` would take the newlines out
                say(plain(line), file, trusted=True)  # the filter would take a command's NAME (setup-token) for a secret
        else:
            say(message.rstrip("\n"), file)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="crewhub-loops", description="Host CLI of a local crewhub-loops install.")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    gate_sync = sub.add_parser("gate-sync", help="apply the owner's gate-slot numbers")
    gate_sync.add_argument("--deploy", action="store_true", help="a DEPLOY host (no install): read them through the api socket with an existing agent key")
    gate_sync.add_argument("--socket", help="with --deploy: the api's unix socket (absolute path)")
    gate_sync.add_argument("--key-file", help="with --deploy: the agent key file, by path only (absolute, 0400, ours)")
    folders = sub.add_parser("folders", help="the project folders this machine is asked to check")
    folders_sub = folders.add_subparsers(dest="folders_command", metavar="COMMAND")
    folders_check = folders_sub.add_parser("check", help="check them here and print the result; sends nothing")
    folders_check.add_argument("--json", action="store_true", help="the result as JSON")
    for sp in (folders_check, folders_sub.add_parser("report", help="a DEPLOY host: check the folders and report only that (needs --deploy)")):
        sp.add_argument("--deploy", action="store_true", help="a DEPLOY host (no install): through the api socket with a host key enrolled as deploy-folders")
        sp.add_argument("--socket", help="with --deploy: the api's unix socket (absolute path)")
        sp.add_argument("--key-file", help="with --deploy: the host key file, by path only (absolute, 0400, ours)")
        sp.add_argument("--host-id", help="with --deploy: the host id `crewhub-hosts enroll` printed (hs_...)")
        if sp.prog.endswith("report"):
            sp.add_argument("--dry-run", action="store_true", help="check and print; send nothing")
            sp.add_argument("--json", action="store_true", help="the result as JSON")
    sub.add_parser("backup", help="the database and the uploads in one file under the state directory")
    for name in RETIRED_COMMANDS:  # CL-672 step 2: named in the list only; `_main` answers them before anything is parsed
        if name == "install-steps":
            sub.add_parser(name)  # started by install.sh only: no help= keeps it out of the list, as before
        else:
            sub.add_parser(name, help="retired: the container install is retired (see `backup`)")
    for name, ticket in PLANNED_COMMANDS.items():
        sub.add_parser(name, help=f"not in this version ({ticket})")
    return parser


def _terminate(signum: int, frame: Any) -> None:
    raise KeyboardInterrupt  # SIGTERM ends a command the way Ctrl-C does: its children are stopped first


def main(argv: Sequence[str] | None = None) -> int:
    code = EXIT_UNHEALTHY
    try:
        code = _main(argv)
    except (KeyboardInterrupt, SystemExit):
        code = 130  # a signal that escaped even `_main`'s own handlers (a second one inside its `except KeyboardInterrupt`)
    finally:
        pending = stop_live_uninterruptibly()  # nothing this command started is left running: EVERY way out of `_main` passes here
    if isinstance(pending, SystemExit) and isinstance(pending.code, int):
        code = pending.code
    elif pending is not None:
        code = 130  # a cancellation during the final cleanup is the exit, never a traceback
    return EXIT_UNHEALTHY if UNSTOPPED and code == EXIT_OK else code  # never 0 when a cancelled call may have left something running


def _main(argv: Sequence[str] | None = None) -> int:
    warnings.simplefilter("ignore")  # a warning would carry text of its own to stderr
    parser = build_parser()
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _terminate)
    words = list(sys.argv[1:] if argv is None else argv)
    if words and words[0] in RETIRED_COMMANDS:  # CL-672 step 2: before parsing, so ANY arguments of the old command (`doctor --json`) get the sentence
        say(f"crewhub-loops: {RETIRED}")
        return EXIT_REFUSED
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code else EXIT_OK
    try:
        if args.command is None:
            say(parser.format_usage())
            return EXIT_USAGE
        if args.command in PLANNED_COMMANDS:
            say("crewhub-loops: this command is not available in this version")  # (its name may hold a secret word: not echoed)
            return EXIT_USAGE
        if args.command == "folders" and getattr(args, "folders_command", None) not in ("check", "report"):
            say("crewhub-loops folders: use one of these (the second on a deploy host):\n    crewhub-loops folders check\n    crewhub-loops folders report --deploy")
            return EXIT_USAGE
        layout = Layout.from_env()
        return {"gate-sync": cmd_gate_sync, "folders": cmd_folders, "backup": cmd_backup}[args.command](layout, args)
    except HostError as exc:
        say(f"crewhub-loops: {exc}")  # only the redacted message: never a traceback
        return exc.code
    except BrokenPipeError:
        _silence_stdout()  # the reader went away: nothing more to say, and no error at exit
        return EXIT_OK
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - a command line never ends in a traceback
        say(f"crewhub-loops: unexpected {exc.__class__.__name__}")
        return EXIT_UNHEALTHY


def _silence_stdout() -> None:
    try:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except (OSError, ValueError):
        pass


if __name__ == "__main__":
    sys.exit(main())
