"""CL-248 Q2: the desktop app offers to install Claude Code for a tester (design note
for CL-248 Q2; the owner: yes, the channel `latest`, the question text as
written).

The owner's click makes the app's OWN code do what the vendor's `install.sh` does, with the check
the
vendor's script leaves out. It never runs the vendor's script and never pipes anything to a shell:

  1. `GET <base>/latest` (a version number), `GET <base>/<version>/manifest.json` and
  `manifest.json.sig`;
  2. the manifest's OpenPGP signature must verify against the PINNED vendor key
  (`claude_release_key`:
     the key text and its fingerprint, both pinned) or nothing else happens (`bad_signature`);
  3. the platform's `checksum` and `size` come from that VERIFIED manifest; the binary is downloaded
  into
     a new 0700 folder under the app's data folder; its size and sha256 must match (`bad_checksum`);
  4. on a Mac the file must carry Apple's code signature of the PINNED Team ID (`TEAM_ID`, read once
  by
     a person from a real release); a build without that pin refuses before any request
     (`not_ready`);
  5. only then the vendor's own last step runs, once: `<file> install` (it makes
  `~/.local/bin/claude`);
  6. `claude` must then be found and answer `--version` (`ok`), and the temporary folder is removed.

Who may do it: the owner's signed-in session on the desktop app only (the route, as the assistant's
setup). The tester's own account only: never `sudo` (refused as root), nothing outside `$HOME` and
the
app's data folder. No telemetry: the only peer is the vendor's download host; the page and the audit
hold fixed words only; the program's output is never read, logged or stored.

Everything that talks to the network or runs a program goes through `Env`, so the tests (and the
lab's
stub release server) replace it; the lab-only seam (`configure`) swaps the base URL and the key and
exists in no release (the release search needles, `apps/desktop/scripts/release-needles.txt`)."""

import contextlib
import hashlib
import http.client
import json
import logging
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, get_args

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import still
from crewhub_loops.contracts.desktop import ClaudeInstallAnswerWord
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, openpgp_verify
from crewhub_loops.domain.claude_release_key import RELEASE_KEY_ASC, RELEASE_KEY_FINGERPRINT
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.fault_record import outside
from crewhub_loops.settings import Settings

# Windows only (CL-457): Windows has no fcntl (no flock) and no effective uid. This module is
# imported by the API's start; its install run (the lock below, the root check) is not ported.
if sys.platform != "win32":
    import fcntl

log = logging.getLogger(__name__)

BASE_URL = "https://downloads.claude.ai/claude-code-releases"
# The Team ID of the certificate Anthropic signs the macOS binary with: read ONCE by a person from a
# real release (`codesign -dv`), written in the PR note, and pinned here. Empty = no pin = the
# install
# refuses before any request (`not_ready`). Never guessed.
# Read on 20/10/2026 by the Mac lab (TASK-29b) from the real release 2.1.305 darwin-arm64:
# checksum and size equal the signed manifest; `codesign -dv`: "Developer ID Application:
# Anthropic PBC (Q6L2SF6YDW)"; `codesign --verify --strict` valid. Nothing of it was run.
TEAM_ID = "Q6L2SF6YDW"
TEAM_ID_RE = re.compile(r"^[A-Z0-9]{10}$")
VERSION_RE = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
PLATFORMS = {("darwin", "arm64"): "darwin-arm64", ("darwin", "x86_64"): "darwin-x64"}
MAX_VERSION = 64
MAX_MANIFEST = 1_000_000
MAX_SIGNATURE = 4096
MAX_BINARY = 600 * 1024 * 1024
REQUEST_SECONDS = 60.0  # one socket wait
SMALL_SECONDS = 120.0  # a whole small download (latest, the manifest, its signature)
DOWNLOAD_SECONDS = 1500.0  # the whole binary download
INSTALL_SECONDS = 300.0
CHECK_SECONDS = 60.0
RUN_SECONDS = 1800
GROUP_SECONDS = 5.0  # how long the killed leader may take to be reaped
VENDOR_WORD = "timeout_vendor_may_run"
SWEEP_AFTER = 3600
LOCK_NAME = "claude-install.lock"
STATUS_NAME = "claude-install.json"
WORK_DIR = "claude-install"
STATUS_MAX_BYTES = 4096
ANSWER_WORDS = get_args(ClaudeInstallAnswerWord)
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
FIXED_NAMES = ("HOME", "USER", "LOGNAME", "LANG", "TMPDIR")
# the folders the doctor looks in for an agent program that a plain PATH misses (`find_program`)
PROGRAM_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "~/.cargo/bin", "~/.bun/bin")


class AnswerError(Exception):
    """A run that ends in one fixed word."""

    def __init__(self, word: str) -> None:
        super().__init__(word)
        self.word = word


@dataclass(frozen=True)
class Release:
    """Where the release comes from and what it must be signed by. The constants below are the only
    value a release has; `configure` (the lab bundle) can replace them."""

    base: str = BASE_URL
    key_asc: str = RELEASE_KEY_ASC
    fingerprint: str = RELEASE_KEY_FINGERPRINT
    team_id: str = TEAM_ID
    codesign: str = "/usr/bin/codesign"  # the lab seam swaps it for a stub; a release never does


_release = Release()


def configure(release: Release) -> None:
    """The lab-only seam (`sidecar_lab.py`): another base URL and key. Never called in a
    release. The base must be the lab's loopback http base (refused here, and at every use)."""
    global _release
    if not loopback_base(release.base):
        raise ValueError("a lab release base is plain http to the literal 127.0.0.1 or ::1")
    _release = release


def current_release() -> Release:
    return _release


def _within(base: str, url: str) -> bool:
    return url == base or url.startswith(base + "/")


LOOPBACK = ("127.0.0.1", "::1")  # literal addresses only: never the name `localhost`
BASE_HOST = urllib.parse.urlsplit(BASE_URL).hostname


def loopback_base(base: str) -> bool:
    """The lab seam's base: plain http to the LITERAL 127.0.0.1 or ::1 and nothing else."""
    parts = urllib.parse.urlsplit(base)
    return parts.scheme == "http" and parts.hostname in LOOPBACK and not parts.username


def base_allowed(base: str) -> bool:
    """A base a download may use: the pinned release base exactly, or the lab's loopback base.
    Checked where the lab configures it AND at every use: the lab seam never points outside."""
    return base == BASE_URL or loopback_base(base)


class _Watchdog:
    """ONE timer per download. When the TOTAL deadline passes it closes the socket from the outside
    (shutdown, then close), so a read stuck in the headers, in a chunk-size line or in the body
    fails at once: nothing is left to a per-read time-out that a trickling answer can reset."""

    def __init__(self, seconds: float) -> None:
        self.fired = threading.Event()
        self._lock = threading.Lock()
        self._conn: http.client.HTTPConnection | None = None
        self._sock: socket.socket | None = None
        self._timer = threading.Timer(seconds, self._fire)
        self._timer.daemon = True

    def __enter__(self) -> "_Watchdog":
        self._timer.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._timer.cancel()
        with self._lock:
            self._close()

    def attach(self, conn: http.client.HTTPConnection) -> None:
        with self._lock:
            self._conn = conn
            if self.fired.is_set():
                self._close()

    def hold(self, sock: socket.socket | None) -> None:
        """The connection's own socket object. `http.client` hands the socket to the response (and
        sets `conn.sock` to None) when the answer is HTTP/1.0 or says `Connection: close`: the
        watchdog must hold the socket itself, not look it up on the connection."""
        with self._lock:
            self._sock = sock
            if self.fired.is_set():
                self._close()

    def _fire(self) -> None:
        self.fired.set()
        with self._lock:
            self._close()

    def _close(self) -> None:
        sock = self._sock or (self._conn.sock if self._conn is not None else None)
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()
        if self._conn is not None:
            with contextlib.suppress(Exception):
                self._conn.close()


def _open(url: str, seconds: float, dog: _Watchdog) -> http.client.HTTPResponse:
    """The answer of ONE GET: https only (plain http only to this machine, for the lab's stub), no
    redirect (a 3xx is an answer, never followed), no proxy from the environment (`http.client`
    reads none), the connection under the watchdog from before it is made."""
    parts = urllib.parse.urlsplit(url)
    outside()
    if parts.scheme == "https" and parts.hostname == BASE_HOST:
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            parts.hostname or "", parts.port, timeout=min(REQUEST_SECONDS, seconds),
            context=ssl.create_default_context(),
        )  # fmt: skip
    elif loopback_base(url):
        conn = http.client.HTTPConnection(
            parts.hostname or "", parts.port, timeout=min(REQUEST_SECONDS, seconds)
        )
    else:
        raise AnswerError("unknown")
    dog.attach(conn)
    conn.connect()
    dog.hold(conn.sock)
    if dog.fired.is_set():
        raise AnswerError("timeout")
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    conn.request(
        "GET", target or "/", headers={"User-Agent": "crewhub-app", "Accept-Encoding": "identity"}
    )
    reply = conn.getresponse()
    if reply.status != 200:
        raise AnswerError("no_network")
    return reply


def _failed(dog: _Watchdog) -> AnswerError:
    """The word for a download that broke: the deadline, or the network."""
    return AnswerError("timeout" if dog.fired.is_set() else "no_network")


def default_fetch(base: str, url: str, limit: int, seconds: float) -> bytes:
    """One GET of at most `limit` bytes, inside `base` only, under a TOTAL deadline of `seconds`
    that the watchdog enforces on the socket itself (headers and chunk lines included)."""
    if not base_allowed(base) or not _within(base, url):
        raise AnswerError("unknown")
    data = bytearray()
    with _Watchdog(seconds) as dog:
        try:
            reply = _open(url, seconds, dog)
            while chunk := reply.read(1 << 14):
                data += chunk
                if len(data) > limit:
                    raise AnswerError("bad_release")
        except (OSError, http.client.HTTPException, ValueError):
            raise _failed(dog) from None
    return bytes(data)


def default_fetch_file(base: str, url: str, target: Path, expected: int, seconds: float) -> None:
    """GET `url` into the new file `target` (0600, exclusive): exactly `expected` bytes, under a
    TOTAL deadline of `seconds` that the watchdog enforces on the socket itself."""
    if not base_allowed(base) or not _within(base, url):
        raise AnswerError("unknown")
    outside()
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    total = 0
    try:
        with _Watchdog(seconds) as dog:
            try:
                reply = _open(url, seconds, dog)
                while chunk := reply.read(1 << 20):
                    total += len(chunk)
                    if total > expected:
                        raise AnswerError("bad_checksum")
                    os.write(fd, chunk)
            except (OSError, http.client.HTTPException, ValueError):
                raise _failed(dog) from None
    finally:
        os.close(fd)
    if total != expected:
        raise AnswerError("bad_checksum")


# `os.waitid` (to wait for the child WITHOUT reaping it) exists on macOS from Python 3.13 on, the
# version the app is pinned to; where it is missing, a clean exit sends no signal at all.
_CAN_WAIT_UNREAPED = hasattr(os, "waitid") and hasattr(os, "WNOWAIT")


def default_run(argv: list[str], timeout: float, env: dict[str, str], cwd: Path) -> int:
    """One program, an argument list, no shell, a fixed environment, its output to /dev/null. It
    runs in a process group of its OWN.

    THE RULE: a signal goes to that group only while the child has NOT been reaped, on every path
    (also in a `finally`, also after an error): then its pid and group are still ours, whatever
    happens. `unreaped` is true from the moment the child exists until the moment anything reaps it
    or reports it gone (`ChildProcessError`: somebody else reaped it, the pid may be anybody's now).
    After that nothing is ever signalled, probed or killed: there is no check of the group after the
    reap either (it could be another process's). A child we lost track of is `install_failed`, never
    a success.

    KNOWN LIMIT, accepted by the coordinator: the program is the vendor's binary, verified against
    the pinned key and the pinned Team ID. A child of it that starts its own session or process
    group (setsid, setpgid) is outside what macOS lets us contain, and survives a time-out. A
    time-out of the vendor's step is therefore reported as its own word (`timeout_vendor_may_run`)
    and the numbers of what WAS killed are logged (pid and pgid, nothing else)."""
    outside()
    proc = subprocess.Popen(  # noqa: S603
        argv,
        env=env,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    stop = time.monotonic() + timeout
    # `may_signal` is true ONLY in the windows where the leader is PROVEN not reaped (waitid with
    # WNOWAIT said so a moment ago and nothing since could reap it). It is set to false BEFORE every
    # call that can reap (wait, poll, communicate): never after. Without waitid nothing proves it
    # once a wait has started, so there the group is never signalled.
    may_signal = _CAN_WAIT_UNREAPED
    lost = False
    timed_out = False
    try:
        if _CAN_WAIT_UNREAPED:
            while True:
                try:
                    exited = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
                except ChildProcessError:  # reaped by somebody else: the pid is no longer ours
                    may_signal, lost = False, True
                    break
                if exited is not None:
                    break  # exited and still a zombie: pid and group stay ours
                if time.monotonic() > stop:
                    timed_out = True
                    break
                time.sleep(0.05)
        else:
            try:
                proc.wait(timeout=timeout)  # may reap, and may be interrupted after it did
            except subprocess.TimeoutExpired:
                timed_out = True
    finally:
        if may_signal:  # inside this window only: nothing has been waited on yet
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            if timed_out:
                log.warning(
                    "claude install: time-out, killed process group %d (pid %d)", proc.pid, proc.pid
                )
            may_signal = False  # BEFORE the call that reaps
        elif timed_out:
            # no waitid: only the leader, through Popen, which looks again before it signals and
            # sends nothing to a child that was reaped; the group is not signalled
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                proc.kill()
            log.warning("claude install: time-out, killed pid %d (no process group)", proc.pid)
        try:
            code: int | None = proc.wait(timeout=GROUP_SECONDS)
        except ChildProcessError:
            code = None
        except (
            subprocess.TimeoutExpired
        ):  # the killed leader is not reaped yet: nothing more is sent
            code = None
    if timed_out:
        raise subprocess.TimeoutExpired(argv, timeout)
    if lost or code is None:
        raise AnswerError("install_failed")
    return code


@dataclass
class Env:
    """The outside world of one run: replaced by fakes in the tests and by the stub in the lab."""

    fetch: Callable[[str, str, int, float], bytes] = default_fetch
    fetch_file: Callable[[str, str, Path, int, float], None] = default_fetch_file
    run: Callable[[list[str], float, dict[str, str], Path], int] = default_run
    system: str = field(default_factory=lambda: platform.system().lower())
    machine: str = field(default_factory=platform.machine)
    geteuid: Callable[[], int] = os.geteuid if sys.platform != "win32" else (lambda: -1)
    home: Path = field(default_factory=Path.home)


# -- what is offered ---------------------------------------------------------------------------


def platform_key(env: Env) -> str | None:
    return PLATFORMS.get((env.system, env.machine))


def program_path(env: Env) -> str | None:
    """`claude` in the folders the doctor searches (a regular file we may execute), else None."""
    for directory in PROGRAM_DIRS:
        folder = Path(directory.replace("~", str(env.home), 1))
        candidate = folder / "claude"
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        except OSError:
            continue
    return None


def offer(env: Env, release: Release | None = None) -> tuple[dict[str, str] | None, str | None]:
    """(the offer the card shows, why there is none). The offer is the platform, the pinned key's
    fingerprint and a digest of what a click would do, so a card that changed installs nothing."""
    release = release or _release
    key = platform_key(env)
    if key is None:
        return None, "unsupported"
    if program_path(env) is not None:
        return None, "present"
    if TEAM_ID_RE.fullmatch(release.team_id) is None:
        return None, "not_ready"
    digest = hashlib.sha256(
        json.dumps(
            [key, release.fingerprint, release.base, release.team_id, release.codesign]
        ).encode()
    ).hexdigest()
    return {"platform": key, "fingerprint": release.fingerprint, "digest": digest}, None


# -- the install itself ------------------------------------------------------------------------


def _environment(env: Env) -> dict[str, str]:
    out = {name: os.environ[name] for name in FIXED_NAMES if name in os.environ}
    out["PATH"] = SYSTEM_PATH
    out["HOME"] = str(env.home)
    return out


def _work_folder(data: Path) -> Path:
    """A new folder (0700, exclusive) under `<data>/runtime/claude-install/`; old ones are swept."""
    root = data / "runtime" / WORK_DIR
    outside()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (
        root.is_symlink()
        or stat.S_IMODE(root.stat().st_mode) != 0o700
        or root.stat().st_uid != os.getuid()
    ):
        raise AnswerError("unknown")
    for old in root.iterdir():
        try:
            if (
                old.is_dir()
                and not old.is_symlink()
                and re.fullmatch(r"[0-9a-f]{16}", old.name)
                and time.time() - old.stat().st_mtime > SWEEP_AFTER
            ):
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            continue
    folder = root / secrets.token_hex(8)
    folder.mkdir(mode=0o700)
    return folder


def _requirement(team_id: str) -> str:
    return f'anchor apple generic and certificate leaf[subject.OU] = "{team_id}"'


def _remove_work(work: Path) -> bool:
    """Take the execute permission off everything in the staging folder, then remove it. False when
    something is left, or when the cleanup itself fails (it is then reported, never ignored, and
    never raises: the answer of the run must survive it)."""
    outside()
    try:
        for entry in work.rglob("*"):
            if not entry.is_symlink() and entry.is_file():
                entry.chmod(0o600)
    except OSError:
        pass
    try:
        shutil.rmtree(work, ignore_errors=True)
        return not work.exists()
    except Exception:  # noqa: BLE001 - e.g. PermissionError from exists(): a cleanup that failed
        return False


def install(env: Env, data: Path, release: Release | None = None) -> str:
    """One run, start to end. Returns the fixed answer word; every step that does not hold stops the
    run with its word and leaves nothing behind. The downloaded file is made executable only AFTER
    every check has passed, and the staging folder is always taken apart (a failure to do so is
    `cleanup_failed`, never silent)."""
    release = release or _release
    if env.geteuid() == 0:
        return "unsupported"  # the tester's own account only: never root
    key = platform_key(env)
    if key is None:
        return "unsupported"
    if program_path(env) is not None:
        return "already_present"  # found: nothing is requested, nothing is installed
    if TEAM_ID_RE.fullmatch(release.team_id) is None:
        return "not_ready"
    deadline = time.monotonic() + RUN_SECONDS

    def left(cap: float) -> float:
        """The time a step may take: its own cap, and never more than the run has left."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AnswerError("timeout")
        return min(cap, remaining)

    stage = _Stage()
    answer = "unknown"
    cleaned = True
    try:
        answer = _install(env, data, release, key, left, stage)
    except AnswerError as stop:
        answer = stop.word
    except subprocess.TimeoutExpired:
        answer = "timeout"
    except Exception as exc:  # noqa: BLE001 - one fixed word, never an exception out of the run
        log.warning("claude install: stopped (%s)", type(exc).__name__)
    finally:
        # whatever happened, an interruption too: the staging folder loses its execute bits, goes
        if stage.work is not None:
            try:
                cleaned = _remove_work(stage.work)
            except Exception:  # noqa: BLE001 - never replaces the answer of the run
                cleaned = False
    if not cleaned:
        log.warning(
            "claude install: the staging folder could not be removed (answer was %s)", answer
        )
        if answer == "timeout_vendor_may_run":
            return answer  # the vendor's installer may still run: that word must stay visible
        return "cleanup_failed"  # said whatever else failed: a file may be left that should not be
    return answer


class _Stage:
    """The staging folder of one run, so the cleanup knows it however the run ended."""

    work: Path | None = None


def _install(
    env: Env,
    data: Path,
    release: Release,
    key: str,
    left: Callable[[float], float],
    stage: _Stage,
) -> str:
    version = (
        env.fetch(release.base, f"{release.base}/latest", MAX_VERSION, left(SMALL_SECONDS))
        .decode("ascii", "replace")
        .strip()
    )
    if VERSION_RE.fullmatch(version) is None:
        return "bad_release"
    root = f"{release.base}/{version}"
    manifest_raw = env.fetch(
        release.base, f"{root}/manifest.json", MAX_MANIFEST, left(SMALL_SECONDS)
    )
    signature = env.fetch(
        release.base, f"{root}/manifest.json.sig", MAX_SIGNATURE, left(SMALL_SECONDS)
    )
    if not openpgp_verify.verify_detached(
        release.key_asc, signature.decode("ascii", "replace"), manifest_raw, release.fingerprint
    ):
        return "bad_signature"
    try:
        entry = json.loads(manifest_raw)["platforms"][key]
        checksum, size = entry["checksum"], entry["size"]
    except (ValueError, KeyError, TypeError):
        return "bad_release"
    if (
        not isinstance(checksum, str)
        or SHA256_RE.fullmatch(checksum) is None
        or type(size) is not int
        or not 0 < size <= MAX_BINARY
    ):
        return "bad_release"
    work = _work_folder(data)
    stage.work = work
    binary = work / "claude"
    env.fetch_file(release.base, f"{root}/{key}/claude", binary, size, left(DOWNLOAD_SECONDS))
    binary.chmod(0o600)  # whatever made the file: it is not executable until every check has passed
    digest = hashlib.sha256()
    with open(binary, "rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    if digest.hexdigest() != checksum:
        return "bad_checksum"
    environment = _environment(env)
    # the file is NOT executable yet (0600): the code signature is checked on the bytes first
    check = [
        release.codesign,
        "--verify",
        "--strict",
        f"-R={_requirement(release.team_id)}",
        str(binary),
    ]
    if env.run(check, left(CHECK_SECONDS), environment, work) != 0:
        return "bad_codesign"
    binary.chmod(0o700)  # only now, after EVERY check has passed

    def vendor(argv: list[str], cap: float) -> int:
        """Run a program of the vendor (its setup, or `claude --version`). From the moment it
        starts, a time-out or ANY unexpected failure of the run itself means a vendor process may
        still be running (the group is not always signalled): the hold `timeout_vendor_may_run`,
        never `timeout`, `unknown` or a bare `install_failed`. An exit code stays the caller's."""
        seconds = left(
            cap
        )  # no time left BEFORE it starts: nothing was started, an ordinary `timeout`
        try:
            return env.run(argv, seconds, environment, work)
        except Exception:  # noqa: BLE001 - TimeoutExpired, a lost child, anything: the same hold
            raise AnswerError(VENDOR_WORD) from None

    if vendor([str(binary), "install"], INSTALL_SECONDS) != 0:
        return "install_failed"
    found = program_path(env)
    if found is None or vendor([found, "--version"], CHECK_SECONDS) != 0:
        return "install_failed"
    return "ok"


# -- the run as the page sees it (the assistant's model: a lock, a status file, fixed words) ----


def available(settings: Settings) -> bool:
    return (
        settings.command_tool != Path() or settings.service_profile
    )  # CL-536: on a service the table (`service_profile.py`) lets it through on macOS only


def data_dir(settings: Settings) -> Path:
    if settings.service_profile:
        return settings.state_dir.parent  # XS
    return settings.command_tool.parent.parent


def status_path(settings: Settings) -> Path:
    return data_dir(settings) / "runtime" / STATUS_NAME


def _open_lock(settings: Settings, create: bool = False) -> int:
    path = data_dir(settings) / "runtime" / LOCK_NAME
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
    if create:
        outside()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags |= os.O_CREAT
    return os.open(path, flags, 0o600)


def try_lock(settings: Settings) -> int | None:
    fd = _open_lock(settings, create=True)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def running(settings: Settings) -> bool:
    try:
        fd = _open_lock(settings)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def write_state(path: Path, state: str, started: int, answer: str | None = None) -> None:
    body = json.dumps(
        {"v": 1, "state": state, "startedAt": started, "answer": answer}, separators=(",", ":")
    ).encode()
    outside()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, body)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _held(started: int = 1) -> dict[str, Any]:
    """The status of a run that cannot be judged: the vendor's installer may still be running."""
    return {"state": "finished", "answer": VENDOR_WORD, "startedAt": started}


# a failed write of the vendor word is kept HERE, in memory, so `start` still refuses (fail closed)
_MEMORY_HOLD = [False]


def read_state(path: Path, alive: bool) -> dict[str, Any]:
    """`{state, answer, startedAt}` in fixed words. FAIL CLOSED: no file is `idle`; but a file that
    cannot be read, is not a plain regular file of this user, is too big or is not exactly what
    `write_state` writes, and a file that says `running` with nobody holding the lock (a run that
    died, an app that was stopped mid-install), all count as `timeout_vendor_may_run`: a hold that
    only the owner's `retry` wipes. A held lock is a run that goes on."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return {"state": "idle", "answer": None, "startedAt": None}
    except OSError:
        return _held()
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_size > STATUS_MAX_BYTES
        ):
            return _held()
        data = json.loads(os.read(fd, STATUS_MAX_BYTES + 1).decode("utf-8"))
    except (OSError, ValueError):
        return _held()
    finally:
        os.close(fd)
    if (
        not isinstance(data, dict)
        or data.get("v") != 1
        or data.get("state") not in ("running", "finished")
    ):
        return _held()
    started = data.get("startedAt")
    if not isinstance(started, int) or isinstance(started, bool) or not 0 < started < 4_102_444_800:
        return _held()
    if alive:
        return {"state": "running", "answer": None, "startedAt": started}
    if data["state"] == "running" or data.get("answer") not in ANSWER_WORDS:
        return _held(started)  # a run that never finished, or a word nobody wrote
    return {"state": "finished", "answer": data["answer"], "startedAt": started}


def current_run(settings: Settings) -> dict[str, Any]:
    run = read_state(status_path(settings), running(settings))
    if _MEMORY_HOLD[0] and run["state"] != "running" and run["answer"] != VENDOR_WORD:
        return _held(run["startedAt"] or 1)  # the write of the vendor word failed: still held
    return run


def _finish(
    settings: Settings, db: Database, bus: Bus | None, owner: str, started: int, answer: str
) -> None:
    try:
        write_state(status_path(settings), "finished", started, answer)
    except OSError as exc:
        log.warning("claude install: the status file could not be written (%s)", type(exc).__name__)
        if answer == VENDOR_WORD:
            _MEMORY_HOLD[0] = True  # fail closed: no new install until the owner retries
    try:
        with write_tx(db, bus) as tx:
            audit.record(
                tx,
                actor_id=owner,
                action="desktop.claude_install",
                target_id="claude-code",
                evidence={"answer": answer},
                outcome="finished",
            )
    except Exception as exc:  # noqa: BLE001 - an audit failure must not leave the lock held
        log.warning("claude install: the audit entry could not be written (%s)", type(exc).__name__)
    log.info("claude install: finished, answer %s", answer)


def _run(
    settings: Settings,
    db: Database,
    bus: Bus | None,
    owner: str,
    started: int,
    lock_fd: int,
    env: Env,
) -> None:
    try:
        try:
            answer = install(env, data_dir(settings))
        except Exception as exc:  # noqa: BLE001 - one fixed word, never a crash of the thread
            log.warning("claude install: stopped (%s)", type(exc).__name__)
            answer = "unknown"
        _finish(settings, db, bus, owner, started, answer)
    finally:
        os.close(lock_fd)


def start(
    settings: Settings,
    db: Database,
    bus: Bus | None,
    owner: str,
    digest: str,
    env: Env | None = None,
) -> dict[str, Any]:
    """The owner's click: the card's digest must be the one now offered (409 `stale`), no run may be
    going (409 `running`). The run goes on a thread of this process; the answer is the status."""
    env = env or Env()
    offered, _why = offer(env)
    if offered is None or offered["digest"] != digest:
        raise ApiError(
            "stale", "The offer changed since it was shown: look at it again", status=409
        )
    lock_fd = try_lock(settings)
    if lock_fd is None:
        raise ApiError("running", "An install is going", status=409)
    try:
        # judged UNDER the lock, so a second click cannot overwrite the word: the vendor's
        # installer may still be running, and it stays that way (no time limit, a restart does not
        # clear it) until the owner chooses `retry`
        if _MEMORY_HOLD[0] or read_state(status_path(settings), False)["answer"] == VENDOR_WORD:
            raise ApiError(VENDOR_WORD, "The vendor's installer may still be running", status=409)
        still.last_look(db)  # before the file: refused after it, it would say `running` for ever
        started = int(time.time())
        write_state(status_path(settings), "running", started)
        with write_tx(db, bus) as tx:
            audit.record(
                tx,
                actor_id=owner,
                action="desktop.claude_install",
                target_id="claude-code",
                evidence={},
                outcome="started",
            )
        db.workers.start_daemon(
            "claude-install", lambda: _run(settings, db, bus, owner, started, lock_fd, env)
        )
        # The descriptor now belongs to the thread, which closes it after the final audit.
    except BaseException:
        os.close(lock_fd)
        raise
    return read_state(status_path(settings), True)


def retry(settings: Settings, db: Database, bus: Bus | None, owner: str) -> dict[str, Any]:
    """The owner's `Try again` after `timeout_vendor_may_run`: the status is wiped (the only way it
    goes), so a new install may be started. Under the run lock; any other status is left alone."""
    lock_fd = try_lock(settings)
    if lock_fd is None:
        raise ApiError("running", "An install is going", status=409)
    try:
        held = read_state(status_path(settings), False)
        if _MEMORY_HOLD[0] or held["answer"] == VENDOR_WORD:
            still.last_look(db)
            outside()
            with contextlib.suppress(FileNotFoundError):
                status_path(settings).unlink()
            _MEMORY_HOLD[0] = False
            with write_tx(db, bus) as tx:
                audit.record(
                    tx,
                    actor_id=owner,
                    action="desktop.claude_install",
                    target_id="claude-code",
                    evidence={},
                    outcome="retry",
                )
        return read_state(status_path(settings), False)
    finally:
        os.close(lock_fd)
