"""The sidecar program of the crewhub desktop app (CL-297 S2): ONE frozen program with several modes.

    crewhub-sidecar serve --data-dir DIR [--port N] [--parent-pid PID] [--updater on|off] [--listen-fd N] [--secret-fd N]  the API (+ the web build when CHL_WEB_DIR names one)
    crewhub-sidecar cli ARGS ...                                             the `crewhub` command (clients/crewhub.py)
    crewhub-sidecar host-watch | postman-watch | team-probe                  the three background jobs
    crewhub-sidecar check-schema --data-dir DIR                              exit 0 ok, 3 data newer than this program, 4 unreadable
    crewhub-sidecar claim-data --data-dir DIR                                make the folder the app's own (marker) or refuse it (exit 6)
    crewhub-sidecar backup --data-dir DIR                                    an online, integrity-checked copy of the database
    crewhub-sidecar copy-data --data-dir DIR [--if-migrating] [--parent-pipe] [--parent-pid PID]  the verified copy of the data before an update, into <data>/backup/ (exit 4: no copy was kept;
                                                                             exit 7: its parent went away or it was told to stop: no copy was kept, nothing left behind; exit 8: not enough free space, stdout `copy-data: no room: need N bytes`;
                                                                             exit 9: uploaded files are missing, stdout `copy-data: files gone: N of M`; `--without-files N` is the person's yes to go on without that many; exit 10: there is data and no
                                                                             database, stdout `copy-data: no database`)
    crewhub-sidecar setup-code --data-dir DIR                                the first-run setup code, on stdout ONLY (exit 3: setup is closed)
    crewhub-sidecar provision --data-dir DIR                                 make and register the keys (fixed words only; exit 5: waiting for the account or the lead, 4: attention)
    crewhub-sidecar supervise --data-dir DIR [--owner-id ID] [--parent-pid PID]  the three background jobs, restarted and stopped (exit 3: another supervisor is running)
    crewhub-sidecar install-command --data-dir DIR [--command FILE] [--replace-dead-wrapper FINGERPRINT]  write the `crewhub` command (default ~/.local/bin/crewhub); the option is the
                                                                             person's yes to replace a DEAD wrapper (CL-332), nothing else
    crewhub-sidecar selftest | --version

The program also starts ITSELF the way the repo's scripts start `sys.executable`: `<exe> [-I -B] <script> args`. Only four scripts shipped in the
bundle are accepted that way (the decode worker, the CLI, the postman watcher, the team probe), by name AND by the folder they sit in; any other
path is refused (exit 2): this program is not a way to run arbitrary Python.

Paths come from the folder the program was unpacked to (`sys._MEIPASS`) or, unfrozen, from the repo. Nothing here uses a key: the keys are the
CLI's and the jobs' business, each its own. The program binds 127.0.0.1 only. `CHL_PARENT_PID` / `--parent-pid` makes every mode stop when that
process is gone (the app crashed or was killed).
"""

import argparse
import contextlib
import errno
import importlib
import os
import re
import runpy
import signal
import socket
import sqlite3
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

EXIT_USAGE, EXIT_NEWER, EXIT_UNREADABLE = 2, 3, 4
EXIT_STOPPED = 7  # copy-data: its parent went away (or it was told to stop): no copy was kept
EXIT_NO_ROOM = 8  # copy-data: not enough free space: no copy was kept; stdout says `copy-data: no room: need N bytes` (the number is all the shell reads)
EXIT_NO_DATABASE = 10  # copy-data: data of an earlier database is there, and no database; stdout says `copy-data: no database`
EXIT_FILES_GONE = 9  # copy-data: uploaded files are missing: no copy was kept; stdout says `copy-data: files gone: N of M` (the numbers are all the shell reads)
MODES = (
    "serve",
    "cli",
    "host-watch",
    "postman-watch",
    "team-probe",
    "check-schema",
    "backup",
    "copy-data",
    "setup-code",
    "provision",
    "install-command",
    "supervise",
    "selftest",
)
# the scripts the program may start itself with, by file name -> the bundle folder it must sit in
SCRIPTS = {
    "decode_worker.py": "crewhub_loops/uploads",
    "crewhub.py": "resources/clients",
    "postman-watch": "resources/scripts",
    "team-probe.py": "resources/scripts",
}
SOCKET_PATH_LIMIT = 100  # AF_UNIX paths are short on macOS (104)


def root() -> Path:
    """The bundle folder when frozen, else the repo."""
    frozen = getattr(sys, "_MEIPASS", None)
    return Path(frozen) if frozen else Path(__file__).resolve().parents[3]


def resource(name: str) -> Path:
    """`resources/<name>` in the bundle; unfrozen, the repo's own folder of that name."""
    frozen = root() / "resources" / name
    if frozen.exists():
        return frozen
    return root() / {"clients": "clients", "scripts": "scripts"}.get(name, name)


def script_folder(name: str) -> Path:
    """Where a whitelisted script sits: in the bundle `<folder>`, unfrozen in the repo."""
    folder = SCRIPTS[name]
    if getattr(sys, "_MEIPASS", None):
        return root() / folder
    repo = {
        "crewhub_loops/uploads": "services/api/src/crewhub_loops/uploads",
        "resources/clients": "clients",
        "resources/scripts": "scripts",
    }
    return root() / repo[folder]


def parent_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def watch_parent(pid: int, on_gone: Callable[[], None], interval: float = 0.5) -> threading.Thread:
    """A daemon thread that calls `on_gone` once when `pid` is gone, or when this process was re-parented to init."""

    def loop() -> None:
        while True:
            time.sleep(interval)
            if not parent_alive(pid) or os.getppid() == 1:
                on_gone()
                return

    thread = threading.Thread(target=loop, daemon=True, name="parent-watch")
    thread.start()
    return thread


def stop_myself() -> None:
    signal.raise_signal(signal.SIGTERM)


def app_defaults(kind: str = "cli", expected: str | None = None) -> None:
    """For EVERY road of the app that presents an identity - the `cli` mode, the whitelisted `crewhub.py` script, and the jobs (postman-watch, team-probe, host-watch,
    by mode or by script): reach this install's API on its loopback port (from `<data>/settings.json`), then decide WHO runs (CL-335, one place every road passes).
    `kind` is "cli" (a person's command or a pane) or "job" (a job of the app's supervisor). The data folder is `CHL_APP_DATA` (the command wrapper sets it)."""
    import json

    data = os.environ.get("CHL_APP_DATA")
    if not data:
        return
    port = 8091
    try:
        value = json.loads((Path(data) / "settings.json").read_text()).get("port")
        if isinstance(value, int) and 1024 <= value <= 65535:
            port = value
    except (OSError, ValueError, AttributeError):
        pass
    os.environ.setdefault("CREWHUB_LOOPBACK_PORT", str(port))
    os.environ.setdefault(
        "CREWHUB_NO_AUTOSTART", "1"
    )  # the app manages its own API; the CLI never starts a docker stack for it
    job = take_job_credential(Path(data))
    if kind == "job":
        if job is None or job != expected:
            # a job started by hand from a terminal is nobody: the identity it would present is a variable of that terminal
            print("crewhub: this job is started by the app's supervisor; it was not started by it here", file=sys.stderr)
            raise SystemExit(3)
    if kind == "job" and job == "postman-watch":
        install_in_process_delivery()
    app_identity(Path(data), job=job)


NO_LEAD_HINT = "Name your assistant first: in the app, Setup, step Your assistant. Then run crewhub setup again."


def lead_of(data: Path) -> tuple[str, str] | None:
    """The crewhub lead of THIS app's database and the herdr session the owner chose for it (read only): the same row `provision` looks for."""
    import sqlite3

    db = data / "state" / "crewhub.db"
    if not db.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute(
                "SELECT principal_id, herdr_session FROM agents WHERE is_crewhub_lead = 1 AND disabled = 0 AND successor_id IS NULL"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if row is None or not NAME_PATTERN.fullmatch(str(row[0])):
        return None
    return str(row[0]), str(row[1] or "")


NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def record_in(data: Path, parts: tuple[str, ...], name: str, limit: int = 4096) -> bytes | None:
    """A record file of the app, read RELATIVE to the data folder's descriptor, every component opened with O_NOFOLLOW (a linked `runtime` or `panes` is nothing): a
    regular file of ours, mode exactly 0600, one name, at most `limit` bytes. None on any doubt."""
    try:
        fd = os.open(data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        for part in parts:
            try:
                nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            except OSError:
                return None
            os.close(fd)
            fd = nxt
            if os.fstat(fd).st_uid != os.getuid():
                return None
        try:
            ffd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
        except OSError:
            return None
        try:
            info = os.fstat(ffd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or info.st_size > limit:
                return None
            return os.read(ffd, limit + 1)
        except OSError:
            return None
        finally:
            os.close(ffd)
    finally:
        os.close(fd)


def pane_is_vouched_for(data: Path, agent: str) -> bool:
    """CL-335: is THIS process the pane the app started `agent` in? `agent start` wrote `<data>/runtime/panes/<agent>.json` naming the herdr pane(s) it started the agent in,
    and herdr itself sets `HERDR_PANE_ID` in every pane. An ordinary terminal that merely exports `CREWHUB_AGENT` has no such pane id. No secret is compared (the record
    holds a name and pane ids). Honest limit: the variable is the caller's claim; this stops a forged `CREWHUB_AGENT`, not a deliberate copy of a pane id."""
    import json

    pane = os.environ.get("HERDR_PANE_ID", "")
    raw = record_in(data, ("runtime", "panes"), f"{agent}.json") if pane else None
    if raw is None:
        return False
    try:
        record = json.loads(raw)
    except ValueError:
        return False
    return isinstance(record, dict) and record.get("agent") == agent and pane in (record.get("panes") or [])


# the identity of each job, decided by its MODE and never by the environment (None: the job presents a host key, no agent)
JOB_AGENT = {"postman-watch": "postman", "team-probe": "team-probe", "host-watch": None}


def take_job_credential(data: Path) -> str | None:
    """CL-335: did THIS app's supervisor start this process as one of its jobs? The supervisor hands each job a random credential over an inherited pipe
    (`CHL_JOB_CRED_FD`, the job's name in `CHL_JOB_NAME`) and records only its sha256 under the job's name in `<data>/runtime/jobs.json`. Read ONCE, here, before anything
    is dispatched: both variables are removed, the descriptor is closed, the credential is compared (constant time) with the record. Valid: the job's name, and the credential
    is dropped at once: no child of the job ever receives it (`install_in_process_delivery`). Anything else - no descriptor, a wrong name, no record, a stale one - is None:
    this process is not one of the app's jobs, whatever its environment says. No pid, no process ancestry is trusted."""
    import hashlib
    import hmac
    import json

    raw_fd, name = os.environ.pop("CHL_JOB_CRED_FD", ""), os.environ.pop("CHL_JOB_NAME", "")
    credential = b""
    if raw_fd.isdigit() and int(raw_fd) > 2:
        try:
            credential = os.read(int(raw_fd), 33)
        except OSError:
            credential = b""
        finally:
            with contextlib.suppress(OSError):
                os.close(int(raw_fd))
    if name not in JOB_AGENT or len(credential) != 32:
        return None
    raw = record_in(data, ("runtime",), "jobs.json", 4096)
    try:
        wanted = json.loads(raw).get("jobs", {}).get(name) if raw is not None else None
    except (ValueError, AttributeError):
        wanted = None
    if not isinstance(wanted, str) or not hmac.compare_digest(wanted, hashlib.sha256(credential).hexdigest()):
        return None
    return name


DELIVER_FLAGS = {"--json", "--no-drain"}


def is_the_deliver_helper(args: object, kwargs: dict) -> bool:
    """Is this EXACTLY the postman's one helper call, `crewhub deliver next`, that the job runs in its own process? argv = this program, the bundled `crewhub.py` (the fixed path),
    `deliver`, `next`, then only `--reason dm|lane`, `--json`, `--no-drain`; no shell, no other `executable`. Anything else - `python -c`, another mode, a script, an
    `executable=`, a shell - gets nothing."""
    if not isinstance(args, (list, tuple)) or len(args) < 4 or any(not isinstance(a, str) for a in args):
        return False
    if kwargs.get("shell") or kwargs.get("executable") is not None:
        return False
    try:
        fixed = (script_folder("crewhub.py") / "crewhub.py").resolve()
        if args[0] != sys.executable or Path(args[1]).resolve() != fixed or list(args[2:4]) != ["deliver", "next"]:
            return False
    except OSError:
        return False
    rest = list(args[4:])
    while rest:
        flag = rest.pop(0)
        if flag == "--reason":
            if not rest or rest.pop(0) not in ("dm", "lane"):
                return False
        elif flag not in DELIVER_FLAGS:
            return False
    return True


DELIVER_DEADLINE_S = 300.0  # the old child's timeout (scripts/postman-watch DM_RUN_TIMEOUT); the caller's own `timeout=` wins when it passes one (CL-338)
MAX_STUCK_DELIVERIES = 2  # calls given up on that still hang: more than this and no new one is started (no pile of threads behind a dead socket)


class _ThreadStdout:
    """sys.stdout that writes to the CURRENT THREAD's capture buffer when it has one, else to the real stream: an in-process `deliver next` that was given up on keeps writing to ITS OWN buffer
    for as long as it hangs, never into a later run's capture or the job's log."""

    def __init__(self, real, local) -> None:  # noqa: ANN001
        self._real = real
        self._local = local

    def write(self, text: str) -> int:
        buf = getattr(self._local, "buf", None)
        return buf.write(text) if buf is not None else self._real.write(text)

    def __getattr__(self, name: str):  # noqa: ANN204 - flush, encoding, isatty ...: the real stream's
        return getattr(self._real, name)


def install_in_process_delivery() -> None:
    """The postman's job runs `crewhub deliver next` as `subprocess.run([this program, crewhub.py, deliver, next, ...], timeout=300)`. In the app that exact call is run IN THIS PROCESS
    instead (`is_the_deliver_helper` decides: nothing else is touched): no child process is started, so NO child ever needs, gets or could replay the job's credential. Its stdout is
    captured and returned as a CompletedProcess, its exit code is the script's. Every other `subprocess.run` of the job is the ordinary one and passes nothing.

    CL-338: the call has the DEADLINE the child had (the caller's `timeout=`, else 300 s): it runs on a worker thread and the job waits at most that long. On expiry ONE line goes to
    stderr and `subprocess.TimeoutExpired` is raised, exactly what the job already handles for a child that ran out of time (it logs `... delivery failed: TimeoutExpired`, counts the run as
    failed, holds its fast path for 30 s and goes on with the next delivery: no retry here, the job's own back-off is the only one). A call that hangs cannot be killed in-process, so it is
    ABANDONED (a daemon thread with its own capture buffer); at most MAX_STUCK_DELIVERIES of them are tolerated at a time, then a new call is refused at once, with one line."""
    import io
    import subprocess
    import threading

    original = subprocess.run
    local = threading.local()
    stuck: list[threading.Thread] = []
    gate = threading.Lock()
    if not isinstance(sys.stdout, _ThreadStdout):
        sys.stdout = _ThreadStdout(sys.stdout, local)  # type: ignore[assignment]

    def run(args, *a, **k):  # noqa: ANN001, ANN002, ANN003, ANN202
        if not is_the_deliver_helper(args, k):
            return original(args, *a, **k)
        deadline = float(k.get("timeout") or DELIVER_DEADLINE_S)
        with gate:
            stuck[:] = [t for t in stuck if t.is_alive()]
            if len(stuck) >= MAX_STUCK_DELIVERIES:
                print(f"sidecar: {len(stuck)} earlier `deliver next` calls are still stuck: not starting another (the job goes on)", file=sys.stderr, flush=True)
                raise subprocess.TimeoutExpired(args, deadline)
        out = io.StringIO()
        result: dict[str, int] = {}

        def work() -> None:
            local.buf = out
            try:
                result["code"] = int(run_main(script_folder("crewhub.py") / "crewhub.py", list(args[2:])) or 0)
            except Exception:  # noqa: BLE001 - what a child's crash would have been: a failed run, the job goes on
                result["code"] = 1

        worker = threading.Thread(target=work, name="deliver-next", daemon=True)
        worker.start()
        worker.join(deadline)
        if worker.is_alive():
            with gate:
                stuck.append(worker)
                count = len(stuck)
            print(
                f"sidecar: `deliver next` did not finish within {deadline:g} s: given up on it ({count} still stuck); the run counts as failed and the job goes on",
                file=sys.stderr,
                flush=True,
            )
            raise subprocess.TimeoutExpired(args, deadline)
        return subprocess.CompletedProcess(args, result.get("code", 1), out.getvalue(), "")

    subprocess.run = run  # type: ignore[assignment]


def app_identity(data: Path, job: str | None = None) -> None:
    """CL-335: who the app's CLI is, on EVERY road (`app_defaults`). `CREWHUB_SECRETS_DIR` is ALWAYS the app's recorded folder, whatever was exported. A process that
    descends from the app's supervisor (a job, or a script a job started) keeps the identity the app gave it. A pane the app started an agent in
    (`pane_is_vouched_for`) keeps its own. Everything else is a PERSON's shell - also a terminal that exports a valid `CREWHUB_AGENT` without being that pane (it is
    dropped, like `CREWHUB_ADMIN`): the admin identity is the crewhub lead of THIS app's database, its herdr session is the one the owner chose; `CREWHUB_ADMIN`,
    `CREWHUB_SECRETS_DIR` and `CREWHUB_HERDR_SESSION` of that shell are ignored (a checkout install shares them: CL-326). No lead yet: a hint says where to name it.
    A pane that carries another keys folder than the recorded one (started before the app moved its keys) is refused with one sentence."""
    agent = os.environ.get("CREWHUB_AGENT", "")
    recorded = str(appkeys().secrets_dir(data))
    given = os.environ.get("CREWHUB_SECRETS_DIR")
    if job is not None:  # one of the app's jobs (or the helper it started): its identity is decided by its MODE, never by what the environment says
        os.environ["CREWHUB_SECRETS_DIR"] = recorded
        agent_of_job = JOB_AGENT[job]
        if agent_of_job is None:
            os.environ.pop("CREWHUB_AGENT", None)
        else:
            os.environ["CREWHUB_AGENT"] = agent_of_job
        return
    if NAME_PATTERN.fullmatch(agent):
        if pane_is_vouched_for(data, agent):
            if given is not None and given != recorded:
                # a pane the app started, carrying another keys folder than the recorded one: never served silently from the old folder
                print("crewhub: this pane was started before the app moved its keys: start it again", file=sys.stderr)
                raise SystemExit(3)
            os.environ["CREWHUB_SECRETS_DIR"] = recorded
            return
        os.environ.pop("CREWHUB_AGENT", None)  # not vouched for: a person, whatever the variable says; the folder it exported is not honoured either
    for name in ("CREWHUB_ADMIN", "CREWHUB_SECRETS_DIR", "CREWHUB_HERDR_SESSION", "CREWHUB_ADMIN_HINT"):
        os.environ.pop(name, None)
    os.environ["CREWHUB_SECRETS_DIR"] = str(appkeys().secrets_dir(data))
    lead = lead_of(data)
    if lead is None:
        os.environ["CREWHUB_ADMIN_HINT"] = NO_LEAD_HINT
        return
    os.environ["CREWHUB_ADMIN"] = lead[0]
    from crewhub_loops.settings import LEAD_SESSION_PATTERN

    if lead[1] and re.fullmatch(LEAD_SESSION_PATTERN, lead[1]):  # the naming route's own rule: a value that could be read as a flag is not passed on
        os.environ["CREWHUB_HERDR_SESSION"] = lead[1]


def _exit_code(exc: SystemExit) -> int:
    code = exc.code
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    print(code, file=sys.stderr)
    return 1


def run_script(path: Path, args: list[str]) -> int:
    """Run a bundled script as `__main__` with these arguments; its SystemExit is its exit code."""
    sys.argv = [str(path), *args]
    try:
        runpy.run_path(str(path), run_name="__main__")
    except SystemExit as exc:
        return _exit_code(exc)
    return 0


def run_main(path: Path, args: list[str]) -> int:
    """Run a bundled script's `main(argv)` with EXACTLY these arguments, never through the process-global `sys.argv` (CL-338, the outside review): the in-process `deliver next` can have a stalled call
    resume while another one runs, and each must parse only its own words. The file is run as a fresh module namespace (not `__main__`, so its `if __name__` guard does not fire), and `main`
    is called with the list. Its SystemExit is its exit code."""
    namespace = runpy.run_path(str(path), run_name="crewhub_in_process")
    try:
        return int(namespace["main"](list(args)) or 0)
    except SystemExit as exc:
        return _exit_code(exc)


def script_form(argv: list[str]) -> tuple[Path, list[str]] | None:
    """`<exe> [-I -B] <script> args` -> (script, args) when <script> is one of the whitelisted bundle scripts; None when argv is not that form;
    raises SystemExit(2) when it is that form with a script that is not allowed."""
    rest = argv[1:]
    while rest[:1] in (["-I"], ["-B"]):
        rest = rest[1:]
    if not rest or not (rest[0].endswith(".py") or Path(rest[0]).name in SCRIPTS):
        return None
    candidate = Path(rest[0])
    if not candidate.is_absolute():
        return None
    name = candidate.name
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        resolved = None
    if (
        name not in SCRIPTS
        or resolved is None
        or resolved.parent != script_folder(name).resolve()
        or candidate.is_symlink()
    ):
        print(f"sidecar: {rest[0]} is not a script this program starts", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)
    return resolved, rest[1:]


def socket_dir(data: Path, port: int) -> Path:
    """AF_UNIX limits the encoded path, including the socket name. A custom TMPDIR can also
    be too long. Every choice still goes through make_private before serving."""
    inside = data / "run"
    if len(os.fsencode(inside / "api.sock")) <= SOCKET_PATH_LIMIT:
        return inside
    leaf = f"chl-{os.getuid()}-{port}"
    for root in (Path(tempfile.gettempdir()), Path("/tmp")):
        folder = root / leaf
        if len(os.fsencode(folder / "api.sock")) <= SOCKET_PATH_LIMIT:
            return folder
    raise SystemExit("sidecar: cannot find a short enough socket path")


OWNER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
DEFAULT_OWNER = "owner"


UPDATER_WORDS = ("on", "off")  # the shell's fact "this build has an update key" (serve --updater)


def owner_id(text: str) -> str:
    if not OWNER_RE.fullmatch(text):
        raise argparse.ArgumentTypeError("the owner id is a-z, 0-9 and '-', 2 to 32 characters")
    return text


def lab_module() -> Any:
    """The lab build's own extra options live in ONE module, `sidecar_lab`, that only the lab bundle contains (build-sidecar.sh --kind lab). A release has no such file, so this answers None
    and the release sidecar does not know any lab option: an unknown argument is argparse's exit 2."""
    try:
        return importlib.import_module("sidecar_lab")
    except ModuleNotFoundError as exc:
        if exc.name != "sidecar_lab":  # the module is there but broke on an import of its own: that is a bug, not "no lab"
            raise
        return None


def listen_fd(text: str) -> int:
    """`serve --listen-fd N`: a descriptor of 3 or more (0, 1 and 2 are the standard streams)."""
    value = int(text)
    if value < 3:
        raise argparse.ArgumentTypeError("the listening socket is a descriptor of 3 or more")
    return value


LISTEN_BACKLOG = 128  # what macOS silently limits listen() to (listen(2)); the shell's own socket has this or more


def make_listening(sock: socket.socket) -> None:
    """Make sure `sock` listens, WITHOUT depending on being able to ask. Linux answers `SO_ACCEPTCONN`; macOS does not (READ xnu `sogetoptlock`: no
    SO_ACCEPTCONN case, the default is ENOPROTOOPT, measured as [Errno 42] by the Mac agent), so an unreadable answer is not an error: `listen()` is
    called. READ xnu `solisten` and `tcp_usr_listen`: on a socket that already listens it only sets the state and the backlog again (it rejects only a
    connected, connecting, disconnecting or defunct socket, EINVAL); on a socket that is merely bound it makes it listen. A connected socket (for
    instance an accepted one, whose local address is the same 127.0.0.1:port) is therefore refused by the kernel itself (listen(2): EINVAL, "already
    connected"). Nothing queued is lost and no connection is accepted by this check."""
    try:
        if sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 1:
            return  # Linux: it listens already, nothing to do
    except OSError:
        pass  # macOS: ENOPROTOOPT (unknown option there): the question is not asked, the call below settles it
    sock.listen(LISTEN_BACKLOG)


def read_secret_fd(fd: int) -> bytes:
    """`serve --secret-fd N` (CL-321): the 48 bytes (secret 32, start id 16) the shell wrote ONCE into a pipe and closed. Read to EOF, exactly that many
    (anything else is refused, exit 2); the descriptor is closed afterwards. The bytes are never printed, logged or put in the environment."""
    chunks: list[bytes] = []
    total = 0
    try:
        while total <= 48:
            chunk = os.read(fd, 64)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    except OSError as exc:
        print(f"serve: --secret-fd {fd} cannot be read ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(EXIT_USAGE) from None
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)
    data = b"".join(chunks)
    if len(data) != 48:
        print(f"serve: --secret-fd {fd} did not hold exactly 48 bytes", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)
    return data


def adopt_listener(fd: int, port: int, _wrap: Callable[..., socket.socket] = socket.socket) -> socket.socket:
    """The socket the SHELL bound and handed over (CL-297 step A2: no gap between the shell's free-port probe and this program's own bind, in which
    another local process could take the port and answer the shell's health and setup probes). Taken over only when it is exactly what the shell
    promised: an IPv4 TCP socket bound to 127.0.0.1:`port`, which then listens (`make_listening`); anything else is refused (exit 2) and closed, so a
    wrong descriptor never serves. The security claim is the ADDRESS (nobody else can hold that port while this socket exists), not whether the shell
    had called listen() already. The descriptor is made non-inheritable (the decode worker and every other child of this program must not hold the
    API's port) and non-blocking, like the socket `bind_tcp` makes. `_wrap` is the test's seam (a socket class that imitates another OS)."""
    try:
        sock = _wrap(fileno=fd)
    except OSError as exc:
        print(f"serve: --listen-fd {fd} is not a socket ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(EXIT_USAGE) from None
    problem = ""
    try:
        if sock.family != socket.AF_INET or sock.type != socket.SOCK_STREAM:
            problem = "not an IPv4 TCP socket"
        elif sock.getsockname() != ("127.0.0.1", port):
            problem = (
                f"bound to {sock.getsockname()[0]}:{sock.getsockname()[1]}, not 127.0.0.1:{port}"
            )
        else:
            make_listening(sock)
    except OSError as exc:
        problem = f"cannot listen ({type(exc).__name__}: {exc.strerror or exc})"
    if problem:
        sock.close()
        print(f"serve: --listen-fd {fd} is {problem}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)
    os.set_inheritable(sock.fileno(), False)
    sock.setblocking(False)
    print(f"sidecar: adopted the listening socket fd {fd} on 127.0.0.1:{port}", flush=True)
    return sock


def serve_environment(
    data: Path, port: int, owner: str = DEFAULT_OWNER, updater: str = ""
) -> dict[str, str]:
    """The CHL_* settings the API reads, from the data folder and the bundle. Names and paths only. The GENERIC profile (nobody is seeded: the first
    account is made on first run), dispatch gated until the owner opens it, and the owner id the first account must carry (the installers' answer)."""
    env = {
        "CHL_OWNER_USER_ID": owner,  # the PLACEHOLDER until the first account exists (CL-327)
        # CL-327: in the desktop app the first account's id BECOMES the owner id. This is the ONE place that sets the flag; no compose file, installer
        # script or document may (a guard test in the API's tests reads them).
        "CHL_OWNER_FROM_SETUP": "1",
        "CHL_DISPATCH_INITIAL": "gated",
        "CHL_MIGRATION_COPY": "off",  # CL-926: the app made its own copy before this program was started
        "CHL_AGENT_HOME": str(
            Path.home()
        ),  # the generic profile refuses to start without the folder the agents work under
        "CHL_STATE_DIR": str(data / "state"),
        "CHL_UPLOADS_DIR": str(data / "uploads"),
        "CHL_CONFIG_DIR": str(resource("config") / "generic"),
        "CHL_SKILLS_DIR": str(resource("skills")),
        "CHL_PLUGINS_DIR": str(resource("plugins")),
        "CHL_SOCKET_PATH": str(socket_dir(data, port) / "api.sock"),
        "CHL_PLUGIN_SECRETS_KEY_FILE": str(appkeys().secrets_dir(data, record=False) / "plugin-secrets.key"),
        "CHL_HOST": "127.0.0.1",
        "CHL_PORT": str(port),
        "CHL_JOBS_STATUS_FILE": str(data / "jobs-status.json"),  # the status page reads what the supervisor wrote (S8)
        "CHL_COMMAND_STATUS_FILE": str(data / "bin" / "command-status.json"),  # CL-332: what `install-command` found at ~/.local/bin/crewhub
        "CHL_COMMAND_TOOL": str(data / "bin" / "crewhub-sidecar"),  # CL-332: the app's own link to this program: the owner's yes runs `install-command --replace-dead-wrapper` through it
        "CHL_PUBLIC_URL": f"http://127.0.0.1:{port}",
        "CHL_ALLOWED_HOSTS": "127.0.0.1,localhost",
        "CHL_ALLOWED_ORIGINS": f"http://127.0.0.1:{port}",
        # CL-347: `auto` = Secure only for a request that came over https (the owner's Tailscale name, when shared): the window on http://127.0.0.1 keeps its plain cookie
        "CHL_COOKIE_SECURE": "auto",
    }
    if updater in UPDATER_WORDS:
        # the shell's own fact "this build has an update key: on|off" (CL-297 S9c), only for the two words; the status page prints it, nothing else uses it
        env["CHL_DESKTOP_UPDATER"] = updater
    if sys.platform == "darwin":
        # macOS accepts no memory limit for the decode worker (setrlimit RLIMIT_AS/DATA/RSS all refused), so the API watches the worker's size itself
        # and stops it above idle + 1 GiB (CL-297 S2b). ONLY here: on an OS that accepts the limit the worker's greeting says so and the watchdog
        # path is never used, so even a stray value elsewhere would do nothing; and it is not put in the environment of any other platform at all.
        env["CHL_DECODE_WATCHDOG"] = "1"
    web = resource("web")
    if web.is_dir():
        env["CHL_WEB_DIR"] = str(
            web
        )  # the API's static mount (CL-297 S1) reads this; an API without S1 ignores it
    return env


def sibling(name: str):  # noqa: ANN201
    """A module that sits next to this file (frozen: collected with it)."""
    try:
        return __import__(name)
    except ImportError:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).resolve().with_name(f"{name}.py")
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module


def appkeys():  # noqa: ANN201
    return sibling("appkeys")


# THE RULE OF THE DATA FOLDER (CL-297 S5c). One rule; the same list, in the same words, is at the top of src-tauri/src/datadir.rs.
#  1. The path is used AS SUPPLIED: it is never resolved; it must be absolute (a relative one is joined to the working folder, textually) and holds no `..`.
#  2. It is opened ONCE, component by component from `/`, each step relative to the descriptor of the step before, with O_NOFOLLOW: a link anywhere
#     in the path refuses. A missing part is made 0700. Every folder ABOVE the data folder is ours or root's and not writable by group or others (a sticky
#     one excepted). Everything the rule does afterwards (listing, the marker) is done relative to THAT descriptor.
#  3. The data folder itself is ours and its mode is EXACTLY 0700. A wider mode is refused, never tightened.
#  4. Its own = it holds `.crewhub-loops-app`: opened without following a link, a regular file of ours, mode EXACTLY 0600, at most 256 bytes (at most
#     257 are read), first line (it ends at the first LF; a CR before the LF makes it invalid) exactly `crewhub-loops-app v1`. The marker is written only by the app, when it makes the folder or adopts an empty one.
#  5. No valid marker: the folder is adopted only if it is EMPTY (every name counts, `.DS_Store` too) and 0700 and ours; the marker is then created with
#     O_EXCL and, if anything else appeared meanwhile, taken away again and the folder refused.
#  6. Otherwise the folder is refused. A refusal, and every filesystem failure on the way, prints the supplied path, writes/changes/makes NOTHING in
#     the folder, and exits 6.
#  7. Modes that only READ the folder (`check-schema`) accept an ABSENT or EMPTY folder as "no data" and otherwise need rule 4: they never adopt, never
#     create, and open no database before that. The CLI and the jobs WRITE (cursors, locks, receipts), so they need `CHL_APP_DATA` to name an existing
#     folder that is the app's own (rule 4, not even an empty unmarked one), and before either dispatch branch runs every place they write is set by
#     the sidecar INSIDE that folder (see `bind_write_destinations`).
#  8. The refusal guards what is found at each start and every link on the path. A race by processes of the same user that swap folders while the app runs
#     is outside the threat model: whoever can do that can change the data directly.
DATA_MARKER = ".crewhub-loops-app"
DATA_MARKER_LINE = "crewhub-loops-app v1"
EXIT_FOREIGN = 6
_CLAIMED: list[
    int
] = []  # the descriptors of the claimed folders, kept open for the life of the process


def refuse_folder(path: Path, why: str) -> None:
    print(
        f"sidecar: {path}: {why}: nothing was written there (this folder belongs to something else, or cannot be used)",
        file=sys.stderr,
    )
    raise SystemExit(EXIT_FOREIGN)


def supplied(text: str) -> Path:
    """Rule 1: absolute, textual, no `..`, never resolved."""
    path = Path(text)
    if not path.is_absolute():
        path = Path.cwd() / path
    if ".." in path.parts:
        refuse_folder(path, "the path contains ..")
    return path


def _open_data_chain(path: Path, create: bool) -> int | None:
    """Rule 2. Returns the descriptor of the data folder, or None when it does not exist (and `create` is false)."""
    open_dir = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError as exc:
        refuse_folder(path, f"/ cannot be opened ({type(exc).__name__})")
    parts = path.parts[1:]
    try:
        for index, part in enumerate(parts):
            try:
                next_fd = os.open(part, open_dir, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    os.close(fd)
                    return None
                made = True
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    made = False
                next_fd = os.open(part, open_dir, dir_fd=fd)
                if made:
                    os.fchmod(next_fd, 0o700)  # a folder WE made: 0700 whatever the umask said
            os.close(fd)
            fd = next_fd
            if index < len(parts) - 1:  # a folder above the data folder
                info = os.fstat(fd)
                if info.st_uid not in (0, os.getuid()) or (
                    stat.S_IMODE(info.st_mode) & 0o022 and not info.st_mode & stat.S_ISVTX
                ):
                    refuse_folder(
                        path, f"a folder above it ({part}) is somebody else's or writable by others"
                    )
        return fd
    except SystemExit:
        os.close(fd)
        raise
    except OSError as exc:
        os.close(fd)
        refuse_folder(path, f"cannot be opened without following a link ({type(exc).__name__})")
    return None


def _names(fd: int) -> list[str]:
    """Every name in the folder, listed through a FRESH open of it relative to the descriptor (its own file offset: re-reading a duplicate of the same
    open file does not start again on every filesystem, e.g. btrfs)."""
    fresh = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=fd)
    try:
        return os.listdir(fresh)
    finally:
        os.close(fresh)


def _marker_state(fd: int) -> str:
    """Rule 4: `ok`, `none` (no such name) or `bad`."""
    try:
        mfd = os.open(
            DATA_MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=fd
        )
    except FileNotFoundError:
        return "none"
    except OSError:
        return "bad"
    try:
        info = os.fstat(mfd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            return "bad"
        data = os.read(mfd, 257)
    finally:
        os.close(mfd)
    if len(data) > 256:
        return "bad"
    return "ok" if data.decode("utf-8", "replace").split("\n", 1)[0] == DATA_MARKER_LINE else "bad"


def _check_folder(fd: int, path: Path) -> None:
    """Rule 3."""
    info = os.fstat(fd)
    if info.st_uid != os.getuid():
        refuse_folder(path, "not a folder of yours")
    if stat.S_IMODE(info.st_mode) != 0o700:
        refuse_folder(path, f"its mode is {stat.S_IMODE(info.st_mode):04o}, not 0700")


class _Undo(Exception):
    pass


def claim_data_dir(folder: Path) -> int:
    """Rules 2 to 6: make the folder the app's own or refuse it. Returns the open descriptor (kept open for the life of the process)."""
    fd = _open_data_chain(folder, create=True)
    assert fd is not None
    appkeys().pin(str(folder), fd)  # the keys record is read and written through THIS checked descriptor
    try:
        _check_folder(fd, folder)
        state = _marker_state(fd)
        if state != "ok":
            if state != "none" or _names(fd):
                refuse_folder(folder, "no valid marker and not empty")
            created = -1
            try:
                mfd = os.open(
                    DATA_MARKER,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                    0o600,
                    dir_fd=fd,
                )
                created = os.fstat(mfd).st_ino
                os.fchmod(mfd, 0o600)  # exactly 0600 whatever the umask said
                with os.fdopen(mfd, "w") as out:
                    out.write(f"{DATA_MARKER_LINE}\ncreated={int(time.time())}\n")
                    out.flush()
                    os.fsync(out.fileno())
                if _names(fd) != [DATA_MARKER]:
                    raise _Undo("it changed while it was claimed")
                if _marker_state(fd) != "ok":  # rule 4 holds for the marker we just made too
                    raise _Undo("the new marker is not valid")
            except (OSError, _Undo) as exc:
                if (
                    created >= 0
                ):  # take away the marker THIS attempt made (same inode only), so a refused adoption leaves nothing
                    try:
                        if os.stat(DATA_MARKER, dir_fd=fd, follow_symlinks=False).st_ino == created:
                            os.unlink(DATA_MARKER, dir_fd=fd)
                    except OSError:
                        pass
                refuse_folder(
                    folder,
                    str(exc)
                    if isinstance(exc, _Undo)
                    else f"the marker could not be written ({type(exc).__name__})",
                )
        _CLAIMED.append(fd)
        return fd
    except OSError as exc:  # rule 6: every filesystem failure is a refusal that names the path
        os.close(fd)
        refuse_folder(folder, f"a filesystem error on the way ({type(exc).__name__})")
        raise
    except BaseException:
        os.close(fd)
        raise


def require_own_folder(folder: Path, *, allow_empty: bool) -> bool:
    """Rule 7. True when the folder exists and is ours (valid marker); False when it is absent (or, with `allow_empty`, empty: no data). A
    folder that is neither is refused. Nothing is created, adopted or written. A filesystem error is a refusal (exit 6), never a traceback."""
    fd = _open_data_chain(folder, create=False)
    if fd is None:
        return False
    try:
        _check_folder(fd, folder)
        if _marker_state(fd) == "ok":
            return True
        if allow_empty and not _names(fd):
            return False
        refuse_folder(folder, "no valid marker")
    except OSError as exc:
        refuse_folder(folder, f"a filesystem error on the way ({type(exc).__name__})")
    finally:
        os.close(fd)
    return False


def bind_write_destinations(data: Path) -> None:
    """Everything the CLI and the jobs WRITE goes inside the claimed data folder, set here before either dispatch branch runs and overriding what the
    environment brought. (Nothing of them lands under the real HOME except what S5 defines: the secrets folder and ~/.local/bin/crewhub.)
      CREWHUB_CACHE_DIR      <data>/cache                      the CLI's cursors and downloaded attachments
      XDG_RUNTIME_DIR        <data>/runtime                    the CLI's runtime folder and its locks (`crewhub-lanes/...`)
      POSTMAN_RECEIPTS_DIR   <data>/postman/receipts           the postman's receipts (and, in direct mode, its lock under `locks/`)
      POSTMAN_WATCH_STATE    <data>/postman/watch-state.json   what the postman last prompted
    """
    make_private(data / "cache", data / "runtime", data / "postman", data / "postman" / "receipts")
    os.environ["CREWHUB_CACHE_DIR"] = str(data / "cache")
    os.environ["XDG_RUNTIME_DIR"] = str(data / "runtime")
    os.environ["POSTMAN_RECEIPTS_DIR"] = str(data / "postman" / "receipts")
    os.environ["POSTMAN_WATCH_STATE"] = str(data / "postman" / "watch-state.json")


def make_private(*folders: Path) -> None:
    """Each folder exists, is a real folder (no link) of this user, and is mode 0700 (an existing wider mode is tightened)."""
    for folder in folders:
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = folder.lstat()
        except OSError:
            raise SystemExit("sidecar: a folder of the data folder cannot be made") from None
        if (
            stat.S_ISLNK(info.st_mode)
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
        ):
            raise SystemExit(
                "sidecar: a folder of the data folder is not a folder of yours (a link, a file or somebody else's)"
            )
        if stat.S_IMODE(info.st_mode) != 0o700:
            folder.chmod(0o700)


def revoke_outstanding_setup_code(db_path: Path) -> bool:
    """CL-297 step A3: EVERY start of `serve` drops a setup code that is still outstanding BEFORE it listens, so a code that was ever shown (the window's
    URL fragment, a page that was not ours) is worthless after the program that showed it is gone: the start then issues the one code that is valid for it
    (`setup-code`, ten minutes, single use). No database yet, or one that is not migrated (no `meta` table), holds no code. Anything else that goes wrong
    REFUSES the start (exit 4): serving with a code that could not be dropped would keep the very window this closes. A database newer than this program is
    left to the API's own refusal."""
    if not db_path.is_file():
        return False
    from crewhub_loops.auth import setup_token
    from crewhub_loops.db.connection import Database
    from crewhub_loops.db.migrate import SchemaNewer

    try:
        db = Database(db_path)
    except SchemaNewer:
        return False
    except sqlite3.Error as exc:
        print(f"serve: the database cannot be opened to drop an outstanding setup code ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(EXIT_UNREADABLE) from None
    try:
        if db.query_one("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'") is None:
            return False
        dropped = setup_token.revoke(db)
        if dropped:
            # a print, not log.info (logging is not set up this early): the sidecar log says it; never the code or its digest
            print("serve: an outstanding setup code was dropped", flush=True)
        return dropped
    except sqlite3.Error as exc:
        print(f"serve: an outstanding setup code could not be dropped ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(EXIT_UNREADABLE) from None
    finally:
        db.close()


def mode_serve(args: argparse.Namespace) -> int:
    data = supplied(args.data_dir)
    claim_data_dir(data)
    make_private(data, data / "state", data / "uploads", socket_dir(data, args.port))
    os.environ.pop("CHL_WEB_DIR", None)  # an inherited value never decides what the API serves
    os.environ.pop(
        "CHL_DECODE_WATCHDOG", None
    )  # nor whether the decode watchdog is on: only this program decides, and only on macOS
    os.environ.pop(
        "CHL_DESKTOP_UPDATER", None
    )  # nor whether the updater is "on": only the shell's --updater argument says so
    ensure_plugin_secrets_key(data)
    os.environ.update(serve_environment(data, args.port, args.owner_id, args.updater))
    lab = lab_module()
    if lab is not None:
        lab.apply_serve(args)  # the lab build's extra options (CL-401); a release has none
    from crewhub_loops.serve import Server, bind_tcp, bind_unix, make_config, serve
    from crewhub_loops.settings import Settings

    settings = Settings()
    revoke_outstanding_setup_code(settings.db_path)  # BEFORE anything listens (step A3): a code shown earlier is worthless from here on
    server = Server(make_config(settings))
    if getattr(args, "secret_fd", -1) >= 0:  # CL-321: the proof secret, before anything listens; without it the proof route does not exist
        from crewhub_loops import desktop_proof

        desktop_proof.set_material(read_secret_fd(args.secret_fd))
    # the shell's listening socket first (a wrong one stops here, before anything is bound); else the ordinary bind (a terminal, the tests)
    tcp = (
        adopt_listener(args.listen_fd, settings.port)
        if getattr(args, "listen_fd", -1) >= 0
        else None
    )
    unix = bind_unix(settings.socket_path)
    if tcp is None:
        tcp = bind_tcp(settings.host, settings.port)
    if args.parent_pid:

        def gone() -> None:
            server.should_exit = True

        watch_parent(args.parent_pid, gone)
    print(f"sidecar: pid {os.getpid()} listening on http://127.0.0.1:{settings.port}", flush=True)
    serve(server, unix, tcp)
    return 0


def highest_migration() -> int:
    folder = Path(
        __import__("crewhub_loops.db.migrate", fromlist=["MIGRATIONS_DIR"]).MIGRATIONS_DIR
    )
    numbers = [int(p.name[:3]) for p in folder.glob("[0-9][0-9][0-9]_*.sql")]
    if not numbers:
        raise SystemExit(EXIT_UNREADABLE)
    return max(numbers)


def read_schema(db: Path) -> int:
    """The database's `user_version`, read-only. The ONE read that `check-schema` and `copy-data --if-migrating` both decide on."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def mode_check_schema(args: argparse.Namespace) -> int:
    """Read-only: the database's `user_version` against the highest migration this program ships. Opens nothing for writing."""
    data = supplied(args.data_dir)
    known = highest_migration()
    if not require_own_folder(
        data, allow_empty=True
    ):  # rule 7: the ownership gate comes before any SQLite open or any "success"
        print(f"schema: no database yet (this program knows {known})")
        return 0
    db = data / "state" / "crewhub.db"
    if not db.is_file():
        print(f"schema: no database yet (this program knows {known})")
        return 0
    try:
        found = read_schema(db)
    except (sqlite3.Error, ValueError) as exc:
        print(f"schema: the database cannot be read ({type(exc).__name__})", file=sys.stderr)
        return EXIT_UNREADABLE
    if found > known:
        print(
            f"schema: NEWER: your data is at schema {found} but this program only knows schema {known}"
        )
        return EXIT_NEWER
    print(f"schema: ok {found} (this program knows {known})")
    return 0


def mode_backup(args: argparse.Namespace) -> int:
    """An online copy of the database next to it (`state/backup/`): SQLite's backup API, integrity-checked, journal mode DELETE; older copies are
    NOT pruned here (the caller decides after it has verified the new one)."""
    from crewhub_loops.backup import backup

    data = supplied(args.data_dir)
    claim_data_dir(data)
    try:
        path = backup(data / "state" / "crewhub.db", data / "state" / "backup", keep=10**6)
    except (OSError, sqlite3.Error) as exc:
        print(f"backup failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(f"backup ok: {path}")
    return 0


def stdout_is_gone() -> None:
    """The reader of our stdout has closed it (the shell was killed): point fd 1 at /dev/null so the exit-time flush does not turn a kept copy into a failure."""
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)


def stop_with_parent(parent_pid: int, pipe: bool, fd: int = 0) -> None:
    """copy-data must not outlive the shell that started it (CL-297 S9c: a Dock Quit, a logout or a shutdown in the middle of the copy). macOS has no
    PR_SET_PDEATHSIG, so: (1) `pipe`: fd 0 is a pipe whose write end the shell holds; the shell never writes, so EOF on it means the shell is gone, for any
    reason, SIGKILL included (the kernel closes its end): event-driven, no polling, no pid reuse. (2) `parent_pid`: the same `watch_parent` the serve mode has,
    as the second line. Both end the copy the same way: SIGTERM to ourselves, whose handler raises SystemExit in the MAIN thread, so the `finally` blocks of
    copydata run (the work folder is cleared, a copy that is not verified is removed). The handler is one-shot: a second signal during the cleanup is ignored.
    Not started at all when neither is asked for (a run from a terminal or a test reads nothing from fd 0). `fd` is 0 in the program; a test gives its own pipe."""
    if not pipe and parent_pid <= 1:
        return

    def handler(_signum: int, _frame: Any) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        print("copy-data: stopped: its parent went away; no copy was kept", file=sys.stderr)
        raise SystemExit(EXIT_STOPPED)

    signal.signal(signal.SIGTERM, handler)
    if pipe:

        def wait_for_eof() -> None:
            try:
                while os.read(fd, 4096):
                    pass  # the shell never writes: only the end of the pipe means something
            except OSError:
                pass
            stop_myself()

        threading.Thread(target=wait_for_eof, daemon=True, name="parent-pipe").start()
    if parent_pid > 1:
        watch_parent(parent_pid, stop_myself)


def no_database(exc: Exception) -> int:
    print(f"copy-data: {exc}", file=sys.stderr)
    print("copy-data: no database")
    return EXIT_NO_DATABASE


def mode_copy_data(args: argparse.Namespace) -> int:
    """S9b: the verified copy of the data before an update, in the Linux backup format, into `<data>/backup/` and nowhere else (copydata.py has the rules).
    The data folder must already be the app's own (rule 7: nothing is claimed or adopted here); no data yet is "nothing to copy", exit 0. Failure: exit 4."""
    data = supplied(args.data_dir)
    if not require_own_folder(data, allow_empty=True):
        print("copy-data: no data folder yet: nothing to copy")
        return 0
    from crewhub_loops import __version__

    stop_with_parent(int(getattr(args, "parent_pid", 0) or 0), bool(getattr(args, "parent_pipe", False)))
    mod = sibling("copydata")
    if getattr(args, "if_migrating", False):
        # CL-248 step 2: the app's own copy before an update runs ONLY when this program is about to migrate older data. The decision is read by copydata's own walk
        # (no link, ours) and the 100-byte header, never by opening SQLite. Fail closed: anything unreadable is exit 4, never "not needed"; a side file beside the
        # database (the header can be stale) means COPY; data NEWER than this program is exit 3 and is not copied.
        try:
            seen = mod.stored_schema(data)
        except mod.NoDatabase as exc:
            return no_database(exc)
        except mod.Failure as exc:
            print(f"copy-data: {exc}", file=sys.stderr)
            return EXIT_UNREADABLE
        if seen is not None:
            found, side = seen
            known = highest_migration()
            if found > known:
                print(f"copy-data: NEWER: your data is at schema {found} but this program only knows schema {known}; no copy was made", file=sys.stderr)
                return EXIT_NEWER
            if found == known and not side:
                mod.see_who_came_back(data)
                print(f"copy-data: not needed (schema {found} is current)")
                return 0
    try:
        made, gone, warning = mod.copy_data(data, version=__version__, without=int(getattr(args, "without_files", 0) or 0))
    except mod.FilesGone as exc:
        print(f"copy-data: {exc}", file=sys.stderr)
        print(f"copy-data: files gone: {exc.missing} of {exc.known}")
        return EXIT_FILES_GONE
    except mod.NoDatabase as exc:
        return no_database(exc)
    except mod.NoRoom as exc:
        print(f"copy-data: {exc}", file=sys.stderr)
        print(f"copy-data: no room: need {exc.need} bytes")
        return EXIT_NO_ROOM
    except mod.Failure as exc:
        print(f"copy-data: {exc}", file=sys.stderr)
        return EXIT_UNREADABLE
    except (OSError, sqlite3.Error) as exc:
        print(f"copy-data: failed ({type(exc).__name__}); no copy was kept", file=sys.stderr)
        return EXIT_UNREADABLE
    if made is None:
        print("copy-data: no database yet: nothing to copy")
        return 0
    # the copy is kept and verified at this point: a stdout that the shell has already closed is not a failure (and the exit-time flush must not turn it into one)
    try:
        print(f"copy-data ok: {made.name} (verified; kept the newest {mod.KEEP}" + (f", removed {len(gone)}" if gone else "") + ")")
        if warning:
            print(f"copy-data: {warning}", file=sys.stderr)  # a second sentence, exit 0: the new copy is there
        sys.stdout.flush()
    except (BrokenPipeError, OSError):
        stdout_is_gone()
    return 0


def mode_setup_code(args: argparse.Namespace) -> int:
    """Issue (or rotate) the one-time setup code while setup is open and print it on STDOUT, once, and nowhere else: the caller (the desktop shell)
    reads it from a pipe. Nothing here logs, prints to stderr or returns it in an argument or an environment value. Setup closed: exit 3."""
    data = supplied(args.data_dir)
    claim_data_dir(data)
    make_private(data, data / "state")
    os.environ.update(serve_environment(data, 0, args.owner_id))
    from crewhub_loops.auth import setup_token
    from crewhub_loops.auth.cli_common import open_db
    from crewhub_loops.auth.store import SetupClosedError

    db = open_db()
    try:
        token, _expires = setup_token.issue(db, ttl_s=setup_token.DESKTOP_TTL_S)
    except SetupClosedError:
        print("setup: closed", file=sys.stderr)
        return EXIT_NEWER
    finally:
        db.close()
    sys.stdout.write(token + "\n")
    sys.stdout.flush()
    return 0


def ensure_plugin_secrets_key(data: Path) -> None:
    """The API's own key for the plugin secrets (32 random bytes, 0400, never replaced, never read here), made before the API starts. An existing
    file must be a regular file of ours with mode exactly 0400, else the start is refused (the API would read a readable key)."""
    keys = appkeys()
    try:
        fd = keys.open_secrets(keys.secrets_dir(data))
    except keys.KeyError_ as exc:
        raise SystemExit(f"sidecar: {exc}") from None
    try:
        state = keys.key_state(fd, "plugin-secrets.key")
        if state == "absent":
            keys.make_raw_file(fd, "plugin-secrets.key")
        elif state == "bad":
            raise SystemExit(
                "sidecar: plugin-secrets.key must be a regular file of yours with mode 0400: fix it and start again"
            )
    except (keys.KeyError_, OSError) as exc:
        raise SystemExit(
            f"sidecar: the plugin-secrets key could not be made ({type(exc).__name__})"
        ) from None
    finally:
        os.close(fd)


EXIT_WAITING, EXIT_ATTENTION = 5, 4


class Registered(Exception):
    """The digest IS in the registry but a later step failed: the key file must not be deleted."""


AGENT_KEYS = (
    "builder",
    "postman",
    "team-probe",
)  # the agents the generic profile seeds with a key slot besides the lead


def host_label() -> str:
    import socket

    label = re.sub(r"[^a-z0-9]+", "-", socket.gethostname().split(".")[0].lower()).strip("-")[:40]
    return label or "mac"


def mode_provision(args: argparse.Namespace) -> int:
    """Make the key files this install needs and register their digests, IN THIS PROCESS (no shell, no printing): the agents' keys (builder, postman,
    team-probe), this machine's report key (+ host.id), and, once the owner named the lead, the lead's key and its admin key. Idempotent: a key
    file that is there, fit (a regular file of ours, mode 0400) and known to the API is kept, never replaced, never read. Every registration uses the
    digest taken from the very inode that was written. Output is FIXED WORDS and names of files, never a key or a digest. Exit 0 all done,
    5 waiting (no account or no lead yet), 4 something needs a person."""
    data = supplied(args.data_dir)
    claim_data_dir(data)
    make_private(data, data / "state")
    os.environ.update(serve_environment(data, 0, args.owner_id))
    keys = appkeys()
    from crewhub_loops.auth.agents import AgentKeyError, AgentKeys
    from crewhub_loops.auth.cli_common import open_db
    from crewhub_loops.auth.hosts import HostKeyError, HostKeys

    status = {"waiting": False, "attention": False}

    def say_(word: str, what: str) -> None:
        print(f"provision: {what}: {word}", flush=True)
        if word in status:
            status[word] = True

    try:
        fd = keys.open_secrets(keys.secrets_dir(data))
    except keys.KeyError_ as exc:
        print(f"provision: secrets folder: attention ({exc})")
        return EXIT_ATTENTION
    db = open_db()
    try:
        # CL-327: the owner id is whoever completed setup (this process is new every round, so it reads the database): the lead's admin key waits for the
        # OWNER's account, which is not the placeholder any more
        from crewhub_loops.auth import owner as owner_of
        from crewhub_loops.settings import Settings as ApiSettings

        owner_of.apply(ApiSettings(), db)
        registry = AgentKeys(db)

        def live(name: str, scope: str) -> bool:
            return any(
                agent.id == name
                and any(key.revoked_at is None and key.scope == scope for key in agent.keys)
                for agent in registry.list_agents(with_keys=True)
            )

        def slot(scope: str, name: str, register, known=None, waiting=()) -> str:  # noqa: ANN001
            """One key file: keep it when fit and known, report it when not, make and register it when absent. Returns the word."""
            filename = f"{scope}-{name}.key"
            state = keys.key_state(fd, filename)
            if keys.pending_exists(fd, scope, name):
                if state == "absent":
                    keys.pending_done(
                        fd, scope, name
                    )  # an interrupted run left a note but no key: nothing to resolve
                else:
                    return "attention"  # a key without a known registration: a person looks (we never read it to find out)
            if state == "bad":
                return "attention"
            if state == "ok":
                return "kept" if known is None or known() else "attention"
            keys.pending_start(fd, scope, name)
            try:
                digest, inode = keys.make_key(fd, scope, name)
            except FileExistsError:
                keys.pending_done(
                    fd, scope, name
                )  # somebody else made the file meanwhile: the note never covered a key of ours
                return "attention"
            except (keys.KeyError_, OSError):
                if (
                    keys.key_state(fd, filename) == "absent"
                ):  # make_key removes what it installed; only when that worked is nothing left
                    keys.pending_done(fd, scope, name)
                return (
                    "attention"  # (a file that remains keeps the note, and the next run reports it)
                )
            try:
                register(digest)
            except Registered:
                return "attention"  # the registry holds the key: it and the note stay, a person looks (the key is never deleted then)
            except waiting:
                return finish_removed(filename, inode, scope, name, "waiting")
            except (AgentKeyError, HostKeyError, sqlite3.Error, OSError):
                return finish_removed(filename, inode, scope, name, "attention")
            keys.pending_done(fd, scope, name)
            return "made"

        def finish_removed(filename: str, inode: int, scope: str, name: str, word: str) -> str:
            """The registration did not happen: take the key we made away again. The note goes only when no key of ours remains; if the removal
            failed the note stays and the word is `attention`."""
            if keys.remove_if_inode(fd, filename, inode) == "failed":
                return "attention"
            keys.pending_done(fd, scope, name)
            return word

        for name in AGENT_KEYS:
            say_(
                slot(
                    "agent",
                    name,
                    lambda digest, n=name: registry.register_digest(n, digest, scope="agent"),
                    lambda n=name: live(n, "agent"),
                ),
                f"agent-{name}.key",
            )

        label = host_label()
        host_key = f"host-{label}.key"

        def enroll(digest: str) -> None:
            host_id, _fingerprint, _created = HostKeys(db).enroll(label, digest, local=True)
            try:
                keys.write_private(fd, "host.id", f"{host_id}\nlabel={label}\n")
            except OSError:
                raise Registered from None  # the registry has the key now: the key must stay

        say_(slot("host", label, enroll, lambda: keys.exists(fd, "host.id")), host_key)

        lead = db.query_one(
            "SELECT principal_id FROM agents WHERE is_crewhub_lead = 1 AND disabled = 0 AND successor_id IS NULL",
            (),
        )
        if lead is None:
            say_("waiting", "the lead (not named yet)")
        else:
            name = str(lead[0])
            say_(
                slot(
                    "agent",
                    name,
                    lambda digest: registry.register_digest(name, digest, scope="agent"),
                    lambda: live(name, "agent"),
                ),
                f"agent-{name}.key",
            )
            say_(
                slot(
                    "admin",
                    name,
                    lambda digest: registry.register_digest(
                        name, digest, scope="admin"
                    ),  # the digest of the inode written, never a file read again
                    lambda: live(name, "admin"),
                    waiting=AgentKeyError,  # the server allows an admin key once the owner's account exists
                ),
                f"admin-{name}.key",
            )
    finally:
        db.close()
        os.close(fd)
    if status["attention"]:
        return EXIT_ATTENTION
    return EXIT_WAITING if status["waiting"] else 0


COMMAND_MARK = "# made by the crewhub app; remove this file to take the command away"


def _record_read(path: Path) -> dict:
    import json

    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _record_write(path: Path, value: dict) -> None:
    import json

    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(json.dumps(value))
    os.replace(temporary, path)


def _identity(info: os.stat_result) -> list[int]:
    return [info.st_dev, info.st_ino]


SHA_READ_MAX = 1 << 20


def _sha256(path: Path) -> str | None:
    import hashlib

    try:
        with open(path, "rb") as handle:
            raw = handle.read(SHA_READ_MAX + 1)  # bounded: a huge file is never read whole
    except OSError:
        return None
    return None if len(raw) > SHA_READ_MAX else hashlib.sha256(raw).hexdigest()


def replace_ours(destination: Path, expected: list[int], is_still_ours, install) -> str:  # noqa: ANN001
    """Replace `destination` WITHOUT being able to destroy something somebody put there after our check: move whatever is there aside (a rename of
    the name, atomic), look at what we moved (it must have the identity we checked and still be ours), install the new one with a NO-REPLACE
    operation, and put the old one back if anything fails. Returns `done`, or `changed` (what we moved was not what we checked: it is put back, or
    left as `.old` beside with a message when even that cannot be done)."""
    aside = destination.with_name(f".{destination.name}.old.{os.getpid()}")
    os.rename(destination, aside)
    try:
        moved = os.lstat(aside)
        if _identity(moved) != expected or not is_still_ours(aside):
            raise ChangedUnderUs
        install(
            destination
        )  # no-replace: raises FileExistsError if a newcomer took the name meanwhile
    except (ChangedUnderUs, FileExistsError, OSError) as exc:
        restore_failed = False
        try:
            if aside.is_symlink():
                os.symlink(os.readlink(aside), destination)
                os.unlink(aside)
            else:
                os.link(aside, destination)
                os.unlink(aside)
        except OSError:
            restore_failed = (
                True  # a newcomer holds the name: the old one stays beside it as ".old.<pid>"
            )
        if restore_failed:
            print(
                f"install-command: {destination.name}: the previous file was kept as {aside.name} beside it",
                file=sys.stderr,
            )
        return "changed" if isinstance(exc, (ChangedUnderUs, FileExistsError)) else "failed"
    os.unlink(aside)
    return "done"


class ChangedUnderUs(Exception):
    pass


DEAD_WRAPPER_MAX = 4096
_PROGRAM = r"""(?:"(/[^"\\$`\n]+)"|'(/[^'\n]+)'|(/[^\s"'\\$`;&|<>()*?\[\]{}~#!]+))"""
_SHEBANG = re.compile(r"^#!(?:/bin/sh|/bin/bash|/usr/bin/env (?:sh|bash))$")
# the two shapes only: a bare `exec <absolute program> "$@"`, and the app's own (mark line, `CHL_APP_DATA=<value> exec <absolute program> cli "$@"`)
_SHAPE_BARE = re.compile(rf'^exec {_PROGRAM} "\$@"$')
_SHAPE_APP = re.compile(rf"""^CHL_APP_DATA=(?:'[^'\n]*'|[^\s'"$`\;&|<>]+) exec {_PROGRAM} cli "\$@"$""")


def read_command_file(parent_fd: int, name: str) -> tuple[bytes, str, int] | None:
    """CL-332: the command file as it is NOW, read through the directory descriptor: a regular file of this user, no link, small, read with a bound. Returns its bytes, its FINGERPRINT
    `sha256:dev:ino:size` (what the Environment step shows and the owner's yes carries) and its modification time (epoch seconds), or None."""
    import hashlib

    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent_fd)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > DEAD_WRAPPER_MAX:
            return None
        raw = os.read(fd, DEAD_WRAPPER_MAX + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(raw) > DEAD_WRAPPER_MAX or len(raw) != info.st_size:
        return None
    return raw, f"{hashlib.sha256(raw).hexdigest()}:{info.st_dev}:{info.st_ino}:{len(raw)}", int(info.st_mtime)


def classify_wrapper(raw: bytes) -> dict:
    """CL-332: `dead_wrapper` ONLY for a file that is exactly a shebang line and one `exec <absolute program> "$@"` line (or the app's own shape: its mark line and
    `CHL_APP_DATA=... exec <program> cli "$@"`), nothing else, whose program is not there. Anything else (an `if`, another word, a relative or variable program, a program that is
    there) is `foreign`: it may work, and it is left alone. Returns the words and, for a dead wrapper, the missing program."""
    try:
        lines = raw.decode("ascii").split("\n")
    except UnicodeError:
        return {"state": "foreign"}
    if lines and lines[-1] == "":
        lines.pop()  # one final newline
    if len(lines) == 2 and _SHEBANG.match(lines[0]):
        found = _SHAPE_BARE.match(lines[1])
    elif len(lines) == 3 and _SHEBANG.match(lines[0]) and lines[1] == COMMAND_MARK:
        found = _SHAPE_APP.match(lines[2])
    else:
        found = None
    if found is None:
        return {"state": "foreign"}
    target = next(g for g in found.groups() if g)
    if os.path.lexists(target):
        return {"state": "foreign"}  # it is there (again): not dead
    return {"state": "dead_wrapper", "target": target}


def open_parent(directory: Path) -> int:
    """CL-332: an open descriptor of the folder the command lives in, reached WITHOUT following a link below the starting point: below HOME (which may itself be a link), else below the real
    path of the folder the caller named. Must be a folder of this user. OSError when a part is a link, missing, or not ours."""
    home = Path.home()
    try:
        relative = directory.relative_to(home).parts
        start = home
    except ValueError:
        start = Path(os.path.realpath(directory))
        relative = ()
    here = os.open(start, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in relative:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=here)
            os.close(here)
            here = child
        if os.fstat(here).st_uid != os.getuid():
            raise PermissionError("not a folder of this user")
    except BaseException:
        os.close(here)
        raise
    return here


def replace_dead_wrapper_in(parent_fd: int, name: str, fingerprint: str, wanted: bytes) -> tuple[bool, str]:
    """CL-332: replace the command `name` in the folder `parent_fd` by `wanted`. The new file is written to its OWN temporary name (O_CREAT|O_EXCL, no link followed) in the same folder;
    right before the swap the command is read again: it must STILL be exactly the file with `fingerprint` (a link or any other file fails that) and still a dead wrapper (its program
    missing). Then ONE atomic rename of the temporary over the command. No backup, no restore: when anything fails the original was never touched and only our temporary is removed, by its
    exact name. Threat model (as CL-323): processes of the same user are trusted; one of them could overwrite the command itself. What this prevents is a stale yes (a changed file) and
    a half-done swap. Returns (done, one sentence)."""
    seen = read_command_file(parent_fd, name)
    if seen is None or seen[1] != fingerprint:
        return False, "the file is not the one that was shown"
    if classify_wrapper(seen[0])["state"] != "dead_wrapper":
        return False, "its program is there again, or it is not a dead wrapper any more"
    fresh = f".{name}.new.{os.getpid()}.{os.urandom(4).hex()}"
    renamed = created = False
    try:
        fd = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o755, dir_fd=parent_fd)
        created = True  # only now is the name ours: a name that already existed (EEXIST) never gets here
        try:
            os.fchmod(fd, 0o755)
            view = memoryview(wanted)
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        finally:
            os.close(fd)
        again = read_command_file(parent_fd, name)  # the last look before the swap
        if again is None or again[1] != fingerprint or classify_wrapper(again[0])["state"] != "dead_wrapper":
            return False, "the file changed, or its program is there again: nothing was changed"
        os.rename(fresh, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        renamed = True
        return True, "replaced"
    except OSError as exc:
        return False, f"it could not be replaced ({errno.errorcode.get(exc.errno or 0, 'error')}): the original is untouched"
    finally:
        if created and not renamed:
            with contextlib.suppress(OSError):
                os.unlink(fresh, dir_fd=parent_fd)  # our own temporary, by its exact name


def mode_install_command(args: argparse.Namespace) -> int:
    """Write `~/.local/bin/crewhub`: a two-line wrapper that runs THIS program's `cli` mode for this data folder, through a link inside the data
    folder that the app refreshes at every start. PROVENANCE is recorded in `<data>/bin/own.json` (0600): the link target the app made, and for the
    command its sha256 and file identity. Nothing is replaced unless the record says the app made it AND it is unchanged; both destinations are
    only ever created with a NO-REPLACE operation, and an existing one that is ours is exchanged by `replace_ours`, which cannot destroy a
    newcomer; anything else is reported (exit 4) and left alone."""
    import hashlib
    import shlex

    data = supplied(args.data_dir)
    command = Path(args.command) if args.command else Path.home() / ".local" / "bin" / "crewhub"
    claim_data_dir(data)
    make_private(data, data / "bin")
    record_path = data / "bin" / "own.json"
    record = _record_read(record_path)
    target = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve()
    link = data / "bin" / "crewhub-sidecar"

    status_path = data / "bin" / "command-status.json"
    the_line = f"CHL_APP_DATA={shlex.quote(str(data))} {shlex.quote(str(link))} cli doctor --report"

    def say(state: str, **more: object) -> None:
        """CL-332: what the Environment step shows (`GET /api/desktop/command`): a fixed word, the command that answers and the one line that works."""
        _record_write(status_path, {"v": 1, "state": state, "path": str(command), "line": the_line, **more})

    def attention(what: str) -> int:
        print(f"install-command: {what}: not replaced", file=sys.stderr)
        return EXIT_ATTENTION

    # the link inside the data folder
    try:
        before = os.lstat(link)
    except FileNotFoundError:
        before = None
    if before is None:
        try:
            os.symlink(target, link)  # refuses an existing name
        except FileExistsError:
            return attention("crewhub-sidecar appeared in the data folder meanwhile")
    else:
        recorded = record.get("link")
        if not (
            stat.S_ISLNK(before.st_mode)
            and isinstance(recorded, str)
            and os.readlink(link) == recorded
        ):
            return attention("crewhub-sidecar in the data folder is not the app's own link")
        if recorded != str(target):
            outcome = replace_ours(
                link,
                _identity(before),
                lambda moved: moved.is_symlink() and os.readlink(moved) == recorded,
                lambda dest: os.symlink(target, dest),
            )
            if outcome != "done":
                return attention("crewhub-sidecar in the data folder changed while it was checked")
    record["link"] = str(target)
    _record_write(record_path, record)

    wanted = f'#!/bin/sh\n{COMMAND_MARK}\nCHL_APP_DATA={shlex.quote(str(data))} exec {shlex.quote(str(link))} cli "$@"\n'
    wanted_bytes = wanted.encode()
    digest = hashlib.sha256(wanted_bytes).hexdigest()
    command.parent.mkdir(parents=True, exist_ok=True)

    def write_temporary() -> Path:
        temporary = command.with_name(f".crewhub.{os.getpid()}")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755)
        with os.fdopen(fd, "wb") as out:
            out.write(wanted_bytes)
        os.chmod(temporary, 0o755)
        return temporary

    def remember() -> None:
        record["command"] = {
            "path": str(command),
            "sha256": digest,
            "identity": _identity(command.lstat()),
        }
        _record_write(record_path, record)

    try:
        before = command.lstat()
    except FileNotFoundError:
        temporary = write_temporary()
        try:
            os.link(temporary, command)  # refuses an existing file: nothing is replaced
        except FileExistsError:
            return attention("a command appeared meanwhile")
        finally:
            os.unlink(temporary)
        remember()
        say("ours")
        print("install-command: written")
        return 0
    own = record.get("command") if isinstance(record.get("command"), dict) else {}
    content_hash = _sha256(command) if stat.S_ISREG(before.st_mode) else None
    unchanged = (
        content_hash is not None
        and own.get("path") == str(command)
        and own.get("sha256") == content_hash
        and own.get("identity") == _identity(before)
    )
    if not unchanged:
        # CL-332: say WHICH command answers and what the person can do, in the status file. The provenance rule stays: a command without our record is replaced only when it is provably a
        # DEAD wrapper (see `classify_wrapper`), the person said yes for the FINGERPRINT of the very file that was shown (--replace-dead-wrapper), and every check and the swap are
        # relative to the folder's descriptor (`replace_dead_wrapper_in`).
        note = None
        yes = getattr(args, "replace_dead_wrapper", "")
        judged, fingerprint, modified = {"state": "foreign"}, None, 0
        try:
            parent_fd = open_parent(command.parent)
        except OSError:
            parent_fd = None  # the folder cannot be opened without following a link: nothing is judged, nothing is offered
        if parent_fd is not None:
            try:
                if yes:
                    done, note = replace_dead_wrapper_in(parent_fd, command.name, yes, wanted_bytes)
                    if done:
                        remember()
                        say("ours", replaced="dead_wrapper")
                        print("install-command: written (a dead wrapper, replaced after the person said yes)")
                        return 0
                seen = read_command_file(parent_fd, command.name)
                if seen is not None:
                    judged, fingerprint, modified = classify_wrapper(seen[0]), seen[1], seen[2]
            finally:
                os.close(parent_fd)
        if judged["state"] == "dead_wrapper":
            say("dead_wrapper", target=judged["target"], fingerprint=fingerprint, size=int(str(fingerprint).split(":")[3]), modified=modified)
        else:
            say("foreign")
        return attention(note or "the crewhub command is not the app's own, or it changed since the app wrote it")
    if content_hash == digest:
        say("ours")
        print("install-command: kept")
        return 0
    temporary = write_temporary()
    try:
        outcome = replace_ours(
            command,
            _identity(before),
            lambda moved: (
                moved.is_file() and not moved.is_symlink() and _sha256(moved) == own["sha256"]
            ),
            lambda dest: os.link(temporary, dest),
        )
    finally:
        os.unlink(temporary)
    if outcome != "done":
        return attention("the crewhub command changed while it was checked")
    remember()
    say("ours")
    print("install-command: written")
    return 0


def mode_supervise(args: argparse.Namespace) -> int:
    """The three background jobs (supervisor.py). Writes only inside the data folder (status, lock, logs, receipts); reads the plist names under
    ~/Library/LaunchAgents; calls no launchctl."""
    import json

    data = supplied(args.data_dir)
    claim_data_dir(
        data
    )  # the rule of the data folder (rules 1 to 6): nothing is written in a folder that is not the app's own
    make_private(data, data / "state")
    os.environ.update(serve_environment(data, 0, args.owner_id))
    keys = appkeys()
    port = 8091
    try:
        value = json.loads((data / "settings.json").read_text()).get("port")
        if isinstance(value, int) and 1024 <= value <= 65535:
            port = value
    except (OSError, ValueError, AttributeError):
        pass
    return sibling("supervisor").serve_supervisor(data, keys.secrets_dir(data), port, args.parent_pid)


def mode_selftest(_args: argparse.Namespace) -> int:
    """Every mode's program is importable/present; no server is started, no data is touched."""
    import crewhub_loops.api.main as api_main
    from crewhub_loops.settings import Settings

    problems = []
    for name, folder in SCRIPTS.items():
        if not (script_folder(name) / name).is_file():
            problems.append(f"{folder}/{name} missing")
    if not (resource("config") / "models.json").is_file():
        problems.append("config missing")
    if not list(
        Path(
            __import__("crewhub_loops.db.migrate", fromlist=["MIGRATIONS_DIR"]).MIGRATIONS_DIR
        ).glob("*.sql")
    ):
        problems.append("migrations missing")
    routers = len(api_main.load_routers())
    if problems or routers < 1 or Settings().host is None:
        print("selftest FAILED: " + "; ".join(problems or ["no routers"]), file=sys.stderr)
        return 1
    print(
        f"selftest ok: modes={len(MODES)} routers={routers} migrations={highest_migration()} web={'yes' if resource('web').is_dir() else 'no'}"
    )
    return 0


FINGERPRINT = re.compile(r"^[0-9a-f]{64}:[0-9]{1,20}:[0-9]{1,20}:[0-9]{1,5}$")


def fingerprint_word(text: str) -> str:
    if not FINGERPRINT.match(text):
        raise argparse.ArgumentTypeError("not a fingerprint")
    return text


class FixedTextParser(argparse.ArgumentParser):
    """An argument this build does not know is refused with ONE fixed sentence. argparse's own text echoes what was given (a URL, a path: the lab's options in a release), and the
    scrubbing of the log does not remove an arbitrary URL or a whole path (the outside review on CL-248 Q2): nothing the caller passed is printed."""

    def known_options(self) -> set[str]:
        """Every option string this build's parsers know, the subcommands' included (the lab's extra options only exist in a lab build)."""
        names: set[str] = set()
        for action in self._actions:
            names.update(action.option_strings)
            if isinstance(action, argparse._SubParsersAction):
                for sub in action.choices.values():
                    names |= sub.known_options() if isinstance(sub, FixedTextParser) else set()
        return names

    def parse_args(self, args: Any = None, namespace: Any = None) -> Any:
        given = list(sys.argv[1:] if args is None else args)
        known = self.known_options()
        for token in given:
            if token == "--":
                break
            # BEFORE argparse sees anything, in any position: an option this build does not know (the lab's options in a release) is refused with the fixed sentence, so no order of
            # arguments can make argparse treat a value as a subcommand and echo it. No option name is spelled here: a release holds none of the lab's names (release-needles.txt).
            if token.startswith("--") and token.split("=", 1)[0] not in known:
                self.exit(2, "crewhub-sidecar: an argument is not known to this build\n")
        parsed, extra = self.parse_known_args(args, namespace)
        if extra:
            self.exit(2, "crewhub-sidecar: an argument is not known to this build\n")
        return parsed


def parser() -> argparse.ArgumentParser:
    top = FixedTextParser(
        prog="crewhub-sidecar",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    top.add_argument("--version", action="store_true")
    sub = top.add_subparsers(dest="mode")
    serve = sub.add_parser("serve", allow_abbrev=False)
    serve.add_argument("--data-dir", required=True)
    serve.add_argument("--port", type=int, default=8091)
    serve.add_argument("--parent-pid", type=int, default=0)
    serve.add_argument("--owner-id", type=owner_id, default=DEFAULT_OWNER)
    serve.add_argument("--updater", choices=UPDATER_WORDS, default="")
    serve.add_argument("--secret-fd", type=listen_fd, default=-1)  # CL-321: a pipe with the proof secret, written once by the shell
    serve.add_argument("--listen-fd", type=listen_fd, default=-1)  # the shell's listening socket (step A2); absent: bind the port here
    lab = lab_module()
    if lab is not None:
        lab.add_serve_options(serve)
    for name in (
        "check-schema",
        "backup",
        "copy-data",
        "setup-code",
        "provision",
        "install-command",
        "claim-data",
        "supervise",
    ):
        one = sub.add_parser(name, allow_abbrev=False)
        one.add_argument("--data-dir", required=True)
        if name == "install-command":
            one.add_argument("--command", default="")
            one.add_argument("--replace-dead-wrapper", type=fingerprint_word, default=None)  # CL-383: None, never "" (argparse runs a string default through `type`, "" is not a fingerprint: the mode exited 2 on every call). CL-332: the person's yes, for the fingerprint the Environment step showed
        if name in ("provision", "setup-code", "supervise"):
            one.add_argument("--owner-id", type=owner_id, default=DEFAULT_OWNER)
        if name == "supervise":
            one.add_argument("--parent-pid", type=int, default=0)
        if name == "copy-data":
            one.add_argument("--parent-pipe", action="store_true")  # fd 0 is the shell's pipe: EOF ends the copy
            one.add_argument("--parent-pid", type=int, default=0)
            one.add_argument("--without-files", type=int, default=0)  # the person's yes: go on without this many uploaded files, not more
            one.add_argument("--if-migrating", action="store_true")  # CL-248 step 2: copy only when this program will migrate older data
    sub.add_parser("selftest", allow_abbrev=False)
    return top


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    pid = os.environ.get("CHL_PARENT_PID", "")
    if (
        pid.isdigit()
        and int(pid) > 1
        and argv[1:2]
        not in (
            ["serve"],
            ["check-schema"],
            ["backup"],
            ["copy-data"],
            ["setup-code"],
            ["provision"],
            ["install-command"],
            ["supervise"],
            ["selftest"],
        )
    ):
        watch_parent(int(pid), stop_myself)  # the jobs, the CLI and the workers stop with the app
    form = script_form(argv)
    mode, rest = (argv[1] if len(argv) > 1 else ""), argv[2:]
    writes = mode in ("cli", "host-watch", "postman-watch", "team-probe") or (
        form is not None and form[0].name != "decode_worker.py"
    )
    if writes:
        # rule 7, BEFORE both branches below: the CLI and the jobs write (cursors, locks, receipts); they need the app's data folder, named by
        # CHL_APP_DATA, existing and the app's own (not even an empty unmarked one). Then every place they write is bound INSIDE it.
        named = os.environ.get("CHL_APP_DATA")
        if not named:
            refuse_folder(Path.cwd(), "CHL_APP_DATA does not name the app's data folder")
        folder = supplied(named)
        if not require_own_folder(folder, allow_empty=False):
            refuse_folder(folder, "no such data folder (start the app once)")
        bind_write_destinations(folder)
    # ONE place every road passes (CL-335): the `cli` mode, the whitelisted scripts and the jobs, by mode or by script
    road = (
        {"crewhub.py": ("cli", None), "postman-watch": ("job", "postman-watch"), "team-probe.py": ("job", "team-probe")}.get(form[0].name)
        if form is not None
        else {"cli": ("cli", None), "host-watch": ("job", "host-watch"), "postman-watch": ("job", "postman-watch"), "team-probe": ("job", "team-probe")}.get(mode)
    )
    if road is not None:
        app_defaults(*road)
    if form is not None:
        return run_script(*form)
    if mode == "cli":
        return run_script(script_folder("crewhub.py") / "crewhub.py", rest)
    if mode == "host-watch":
        return run_script(script_folder("crewhub.py") / "crewhub.py", ["host", "watch", *rest])
    if mode == "postman-watch":
        return run_script(script_folder("postman-watch") / "postman-watch", rest)
    if mode == "team-probe":
        return run_script(script_folder("team-probe.py") / "team-probe.py", rest)
    args = parser().parse_args(argv[1:])
    if args.version:
        from crewhub_loops import __version__

        print(__version__)
        return 0
    if args.mode == "serve":
        return mode_serve(args)
    if args.mode == "check-schema":
        return mode_check_schema(args)
    if args.mode == "backup":
        return mode_backup(args)
    if args.mode == "copy-data":
        return mode_copy_data(args)
    if args.mode == "setup-code":
        return mode_setup_code(args)
    if args.mode == "claim-data":
        claim_data_dir(supplied(args.data_dir))
        print("claim-data: ok")
        return 0
    if args.mode == "supervise":
        return mode_supervise(args)
    if args.mode == "provision":
        return mode_provision(args)
    if args.mode == "install-command":
        return mode_install_command(args)
    if args.mode == "selftest":
        return mode_selftest(args)
    parser().print_usage(sys.stderr)
    return EXIT_USAGE


def run_logged(run: Callable[[], int]) -> int:
    """Run `run` with stderr scrubbed at the writer (crewhub_loops/logscrub.py). An exception nobody caught is written INSIDE the scrub, as its frames and its class name only, and the exit code is 1; so is a
    SystemExit that carries text (what Python would print itself, after the stream is put back). Python's own report of an uncaught exception comes after the stream is put back, so it would carry the message
    and a pasted value. A SystemExit with a number and Ctrl-C pass unchanged; on a terminal nothing is changed."""
    from crewhub_loops import logscrub

    with logscrub.installed() as scrubbed:
        try:
            return run()
        except KeyboardInterrupt:
            raise
        except SystemExit as stop:
            if not scrubbed or stop.code is None or isinstance(stop.code, int):
                raise
            print(stop.code, file=sys.stderr, flush=True)
            return 1
        except BaseException as exc:  # noqa: BLE001 - the last net of the process
            if not scrubbed:
                raise  # a terminal: the person sees their own error whole
            print(logscrub.safe_traceback(exc), file=sys.stderr, flush=True)
            return 1


if __name__ == "__main__":
    # CL-439: the whole run goes through the log scrub: stderr, when it is a file or a pipe (not a terminal), is scrubbed at the writer for every mode, and a logged or uncaught traceback keeps its frames but not a
    # foreign exception's message (crewhub_loops/logscrub.py). The tests call `main` directly and are not wrapped.
    sys.exit(run_logged(main))
