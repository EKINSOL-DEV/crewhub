"""CL-350 S3 (CL-400): 'Open in Terminal' for the trust step (design note CL-350, section 3; the
coordinator: the NO-PATH variant, nothing is opened by name).

The agent program asks the person ONCE whether it may work in a folder. Crewhub cannot and never
will answer that question: it only helps the person get to it. On the owner's click the app's
engine runs exactly `/usr/bin/open -a Terminal` and NOTHING ELSE: no path, no file, no script. A
Terminal window opens in the home folder, and the card shows ONE line to copy into it:
`cd '<folder>' && claude` (or `codex`). The person pastes it, reads the program's OWN question,
chooses Trust and types `/exit`.

  * the request is an agent NAME and a digest and nothing else; the folder is read from that
    agent's lane row (never from the request) and is only ever TEXT in the copy line;
  * the line quotes the folder with single quotes, and a folder that holds a quote or any control
    character is refused; the folder is also judged (a real directory of this user, under HOME, no
    link on the way, nobody else's write rights): that is now only a refusal for a BAD FOLDER in
    the line, no longer a guard against opening the wrong thing (nothing is opened by path);
  * the click is bound to the card: its digest covers the agent, the folder, the lane's revision
    and the evidence's time, so a lane that changed after the card was shown opens nothing (409);
  * the evidence is the CLI's own answer `folder_untrusted` (the setup run's, which records the
    folder it judged, or the lead-start request's), not a read of the program's files;
  * nothing here reads or writes the programs' trust files (`~/.claude.json`, Codex's config): the
    CLI's doctor reads them, the person's answer writes them, this module does neither;
  * one fixed argument list, no shell, a fixed environment, at most 5 clicks a minute.

CL-401 (the coordinator's four answers): the click now writes ONE file, `<data>/runtime/trust/<16
hex>.command`, and runs `/usr/bin/open -a Terminal <that file>`, so the program is already running
in the right folder; the person only reads its OWN question. The file is two lines, `#!/bin/zsh
-l` and `cd -- '<folder>' && exec <program>`: the folder is the LANE's, read from the database by
the card (never from the request) and refused with 409 for a quote, a backslash, a newline, NUL or
any control character, anything that is not UTF-8, a component that starts with `-` or `~`, a link
anywhere on the way, or write rights of anybody else; the program is `claude` or `codex` from the
closed list `TRUST_KINDS`, by NAME (the person's own PATH finds it). The data folder is walked
component by component with `O_NOFOLLOW` (a link anywhere on the path refuses the file), the
`trust` folder is judged on its descriptor (ours, exactly 0700), the file is made
`O_CREAT|O_EXCL|O_NOFOLLOW` at 0700 relative to that descriptor. If any of it cannot be done the
answer falls back to the plain `open -a Terminal` of CL-400 (`mode: plain`). Old files are removed
by `sweep`: by descriptor, only a regular file of ours whose whole name is
`^[0-9a-f]{16}\\.command$` and which is older than 10 minutes; a link is never followed.
"""

import hashlib
import json
import logging
import os
import re
import secrets
import stat
import subprocess
import sys
import threading
import time
from typing import Any, NamedTuple

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import still
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, lead_starts
from crewhub_loops.domain import desktop_assistant as assistant
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.fault_record import outside
from crewhub_loops.settings import Settings

log = logging.getLogger(__name__)

OPEN_PROGRAM = "/usr/bin/open"
OPEN_SECONDS = 10
PER_MINUTE = 5
TRUST_KINDS = ("claude", "codex")  # opencode asks no folder trust
# CL-401: the file that starts the program already running. Its name is 16 random hex + `.command`;
# nothing else in the folder is ever touched.
COMMAND_NAME = re.compile(r"[0-9a-f]{16}\.command")
KEEP_SECONDS = (
    600  # a file older than this is removed by the next sweep (each click, and the app's start)
)
if sys.platform == "win32":
    # Windows only (CL-457): no O_DIRECTORY, O_NOFOLLOW or O_CLOEXEC there. Never used on Windows:
    # the trust click is macOS only (`PLATFORM != "darwin"` refuses before any folder is opened).
    DIR_FLAGS = os.O_RDONLY
else:
    DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
# Test seams (the in-memory tests never start the real `open`): the platform and the one call.
PLATFORM = sys.platform
_RUN = subprocess.run
_clicks: list[float] = []
_lock = threading.Lock()


def evidence(settings: Settings, db: Database, agent: str) -> tuple[str, str | None] | None:
    """What the CLI last said about this agent's folder: (the time of the answer, the folder it
    judged or None when the answer does not name it), only when the answer was `folder_untrusted`.
    The assistant's is the setup run (it records the folder it judged); any other lead's is its
    lead-start answer (which names no folder: the click is bound to the lane's folder and revision
    by the card's digest instead)."""
    plan = assistant.plan(db)
    if plan is not None and plan["name"] == agent:
        run = assistant.current_run(settings)
        said = run["answer"] == "folder_untrusted" or any(
            s["answer"] == "folder_untrusted" for s in run["steps"]
        )
        if not said or run["startedAt"] is None:
            return None
        return str(run["startedAt"]), run["folder"]
    last = lead_starts.last_request(db, agent)
    if last is None or last["answer"] != "folder_untrusted":
        return None
    return str(last["answered_at"]), None


def _is_utf8(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate: the bytes of the name were not UTF-8
        return False
    return True


def real_folder(cwd: object) -> str:
    """The lane row's folder, judged before it is written into the copy line: an absolute, plain
    path with no quote and no control character, strictly under this user's HOME, a real
    directory with no link on the way, owned by this user and writable by nobody else on the way
    (HOME down). These are refusals for a BAD FOLDER in the line (CL-400, the outside review rounds
    1-2 asked for them while the folder was opened by path; since the coordinator's no-path variant
    nothing is opened by path, and they stay as plain hygiene for what the person is asked to
    paste)."""
    if (
        not isinstance(cwd, str)
        or not cwd.startswith("/")
        or any(ord(c) < 0x20 or ord(c) == 0x7F or c in "'\\" for c in cwd)
        or not _is_utf8(cwd)
    ):
        raise ApiError(
            "folder_invalid", "The agent's folder is not an absolute plain path", status=409
        )
    home = os.path.expanduser("~")
    if not home.startswith("/") or home == "/" or home.endswith("/"):
        raise ApiError("folder_invalid", "This user's home folder is not a plain path", status=409)
    if not cwd.startswith(home + "/"):
        raise ApiError(
            "folder_outside_home", "The agent's folder is not under your home", status=409
        )
    parts = cwd[len(home) + 1 :].split("/")
    if any(
        p in ("", ".", "..") or p[0] in "-~" for p in parts
    ):  # (CL-401) never a component an option or a tilde could be read from
        raise ApiError("folder_invalid", "The agent's folder is not a normal path", status=409)
    current = home
    for part in (None, *parts):
        if part is not None:
            current += "/" + part
        try:
            info = os.lstat(current)
        except OSError:
            raise ApiError(
                "folder_missing", "The agent's folder is not there", status=409
            ) from None
        if stat.S_ISLNK(info.st_mode):
            raise ApiError(
                "folder_link", "There is a link on the way to the agent's folder", status=409
            )
        if not stat.S_ISDIR(info.st_mode):
            raise ApiError("folder_not_dir", "The agent's folder is not a folder", status=409)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ApiError(
                "folder_unsafe",
                "A folder on the way is not yours alone (owner or write rights)",
                status=409,
            )
    return cwd


def card(settings: Settings, db: Database, agent: str) -> dict[str, Any]:
    """What the owner is about to open, and the digest the click must carry: the agent, the lane's
    folder, the lane's revision and the time of the evidence. Every refusal is the click's
    refusal too (`open_terminal` builds the same card)."""
    lane = db.query_one("SELECT kind, cwd, revision FROM agent_lanes WHERE agent_id = ?", (agent,))
    if lane is None:
        raise ApiError("not_found", "That agent has no lane yet", status=404)
    if lane["kind"] not in TRUST_KINDS:
        raise ApiError("no_trust_needed", "That program asks for no folder trust", status=409)
    said = evidence(settings, db, agent)
    if said is None:
        raise ApiError(
            "not_untrusted", "The last start did not say the folder is untrusted", status=409
        )
    folder = real_folder(lane["cwd"])
    if said[1] is not None and said[1] != folder:  # the evidence judged another folder
        raise ApiError(
            "not_untrusted", "That answer was about another folder than the lane's", status=409
        )
    canonical = json.dumps(
        {
            "v": 1,
            "agent": agent,
            "folder": folder,
            "revision": int(lane["revision"]),
            "at": said[0],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    program = str(lane["kind"])
    return {
        "agent": agent,
        "program": program,
        "folder": folder,
        "line": f"cd '{folder}' && {program}",
        "digest": hashlib.sha256(canonical.encode()).hexdigest(),
    }


def ancestor_writable_ok(path: str, mode: int, uid: int, gid: int, platform: str) -> bool:
    """CL-384, copied from clients/crewhub_skill.py (the code is the same, a test compares it): may
    the ANCESTOR folder `path` (judged on its OPENED descriptor: `mode`, `uid`, `gid`) be part of
    the route although it is writable by group or others? Yes for a sticky folder, and for
    EXACTLY ONE more: on macOS, `/Applications` (the whole string), owned by root AND group 80
    (`admin`), writable by the group but NOT by others. Every other ancestor stays strict."""
    permissions = stat.S_IMODE(mode)
    if not permissions & 0o022 or permissions & 0o1000:
        return True
    return (
        platform == "darwin"
        and path == "/Applications"
        and uid == 0
        and gid == 80
        and not permissions & 0o002
    )


def dir_problem(info: os.stat_result, uid: int, last: bool, path: str = "") -> str | None:
    """Why a directory on the path is not trusted, or None (copied from clients/crewhub_skill.py,
    the code is the same): every directory on the path must be owned by the current user or by
    root, and not writable by group or others; the destination itself must be the current user's;
    a root-owned sticky directory (`/tmp`) is fine as an ancestor, and so is `/Applications` on
    macOS (`ancestor_writable_ok`); `path` is the directory's absolute path."""
    if last and info.st_uid != uid:
        return "must be owned by you"
    if info.st_uid not in (uid, 0):
        return "is owned by another user"
    if info.st_mode & 0o022:
        sticky = bool(info.st_mode & stat.S_ISVTX)
        accepted = not last and (
            (info.st_uid == 0 and sticky)
            or (
                not sticky
                and ancestor_writable_ok(path, info.st_mode, info.st_uid, info.st_gid, sys.platform)
            )
        )
        if not accepted:
            return "is writable by group or others"
    return None


def _open(argv: list[str]) -> int:
    """The ONE call of the system's `open` (the `_RUN` seam): a fixed argument list, no shell, a
    fixed environment. Returns its exit code (or 1 when it could not run)."""
    outside()
    try:
        # noqa: S603 - a fixed argument list, no shell, the system's own `open`, a fixed environment
        done = _RUN(
            argv,
            check=False,
            capture_output=True,
            timeout=OPEN_SECONDS,
            env=_environment(),
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return 1
    return int(done.returncode)


def _judge(fd: int, path: str, last: bool) -> None:
    """The rule of `clients/crewhub_skill.py` (`dir_problem`, above) on an OPEN descriptor: owned by
    this user or by root, not writable by group or others (a root-owned sticky folder and, on a
    Mac, /Applications as an ANCESTOR excepted); the last folder must be this user's alone.
    Anything else raises."""
    problem = dir_problem(os.fstat(fd), os.getuid(), last, path)
    if problem is not None:
        raise OSError(f"{path} {problem}")


def _walk(path: str) -> int:
    """An open descriptor for an absolute folder: every component opened relative to the one before
    with `O_NOFOLLOW` (a link ANYWHERE on the path raises) and EVERY component, `/` included,
    judged on its own descriptor (`_judge`): another user cannot swap a link in a folder they can
    write between our create and Terminal's lookup by name."""
    if not path.startswith("/"):
        raise OSError("not an absolute path")
    fd = os.open("/", DIR_FLAGS)
    try:
        _judge(fd, "/", False)
        here = ""
        for part in (p for p in path.split("/") if p):
            here += "/" + part
            below = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = below
            _judge(fd, here, False)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _trust_dir(settings: Settings, create: bool) -> int:
    """`<data>/runtime/trust` as a descriptor, every folder from `/` down judged on its descriptor
    (`_walk`, `_judge`): the last one is made exactly 0700 and must be this user's alone."""
    data = str(assistant.data_dir(settings))
    fd = _walk(data)
    try:
        here = data.rstrip("/")
        for part, last in (("runtime", False), ("trust", True)):
            here += "/" + part
            try:
                below = os.open(part, DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                outside()
                os.mkdir(part, 0o700, dir_fd=fd)
                below = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = below
            if last:
                os.fchmod(fd, 0o700)  # ours (checked just below); exactly 0700
            _judge(fd, here, last)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _sweep_fd(fd: int, now: float) -> int:
    """Remove, from the folder `fd`, the files this module made and nobody needed: a regular file of
    ours (looked at WITHOUT following a link) whose WHOLE name is `COMMAND_NAME` and which is
    older than `KEEP_SECONDS`. Nothing else is looked at, listed or removed."""
    removed = 0
    for name in [e.name for e in os.scandir(fd)]:
        if not COMMAND_NAME.fullmatch(name):
            continue
        try:
            info = os.lstat(name, dir_fd=fd)
            if (
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and now - info.st_mtime > KEEP_SECONDS
            ):
                outside()
                os.unlink(name, dir_fd=fd)
                removed += 1
        except OSError:
            continue
    return removed


def sweep(settings: Settings, now: float | None = None) -> int:
    """The same sweep for the app's start; a folder that is not there (or not ours) is nothing to
    do."""
    try:
        fd = _trust_dir(settings, create=False)
    except OSError:
        return 0
    try:
        return _sweep_fd(fd, time.time() if now is None else now)
    finally:
        os.close(fd)


STUB_PATH = re.compile(r"/[A-Za-z0-9._/@+-]{1,199}")
# CL-401 lab: a program word the file runs instead of the closed list's name. EMPTY in the program:
# only the lab bundle's own module (apps/desktop/sidecar/sidecar_lab.py, absent from a release)
# fills it, in process. There is no setting and no environment value that can.
WORD_OVERRIDES: dict[str, str] = {}


def _exec_word(program: str) -> str:
    """What the file runs: the program's NAME, or (only when the lab module put one in
    `WORD_OVERRIDES`) the absolute path of a stub, quoted. A path that is not plain is refused like
    a bad folder."""
    stub = WORD_OVERRIDES.get(program, "")
    if not stub:
        return program
    if not STUB_PATH.fullmatch(stub) or ".." in stub.split("/"):
        raise ApiError("folder_invalid", "The file would not be a plain line", status=409)
    return f"'{stub}'"


def _content(folder: str, program: str, word: str = "") -> bytes:
    """The two lines. The folder was judged by `real_folder`; it is checked AGAIN here so that no
    later change can put a quote or a control character into the file."""
    if program not in TRUST_KINDS or not _is_utf8(folder) or not folder.startswith("/"):
        raise ApiError("folder_invalid", "The file would not be a plain line", status=409)
    if any(ord(c) < 0x20 or ord(c) == 0x7F or c in "'\\" for c in folder):
        raise ApiError("folder_invalid", "The file would not be a plain line", status=409)
    return f"#!/bin/zsh -l\ncd -- '{folder}' && exec {word or program}\n".encode()


class Made(NamedTuple):
    path: str  # what `open` is given
    name: str  # the file's name in the trust folder
    ident: tuple[int, int]  # (device, inode) of the file as it was made
    body: bytes
    dirfd: int  # the judged trust folder, kept open: the folder the file is really in


def _write_command(settings: Settings, folder: str, program: str) -> Made:
    """Make `<data>/runtime/trust/<16 hex>.command` (0700, `O_EXCL|O_NOFOLLOW`, relative to the
    judged folder) and say what it is."""
    body = _content(folder, program, _exec_word(program))
    outside()
    fd = _trust_dir(settings, create=True)
    keep = False
    try:
        _sweep_fd(fd, time.time())
        name = secrets.token_hex(8) + ".command"
        file_fd = os.open(
            name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o700,
            dir_fd=fd,
        )
        try:
            os.fchmod(file_fd, 0o700)
            view = memoryview(body)
            while view:
                view = view[os.write(file_fd, view) :]
            info = os.fstat(file_fd)
        except BaseException:
            os.close(file_fd)
            os.unlink(name, dir_fd=fd)
            raise
        os.close(file_fd)
        keep = True
    finally:
        if not keep:
            os.close(fd)
    path = str(assistant.data_dir(settings) / "runtime" / "trust" / name)
    return Made(path, name, (info.st_dev, info.st_ino), body, fd)


def _recheck(settings: Settings, made: Made) -> None:
    """RIGHT BEFORE the open call (the window between the write and Terminal's lookup by name is the
    attack): judge every folder from `/` to the file again on fresh descriptors, then the file
    itself: the same file as was made (device and inode), a regular file of ours, 0700, one name,
    the same bytes. Any doubt raises, and the click falls back to the plain window."""
    fd = _trust_dir(settings, create=False)
    try:
        here, kept = os.fstat(fd), os.fstat(made.dirfd)
        if (here.st_dev, here.st_ino) != (kept.st_dev, kept.st_ino):
            raise OSError("the trust folder is not the one the file was made in")
        info = os.lstat(made.name, dir_fd=fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700
            or info.st_nlink != 1
            or (info.st_dev, info.st_ino) != made.ident
        ):
            raise OSError("the file is not the one that was made")
        file_fd = os.open(made.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
        try:
            if os.read(file_fd, len(made.body) + 1) != made.body:
                raise OSError("the file was changed")
        finally:
            os.close(file_fd)
    finally:
        os.close(fd)


def _remove(made: Made | None) -> None:
    """Take back the one file this click made, by its exact name through the descriptor of the
    folder it was made in (never through a path that may have changed). Best effort."""
    if made is None or not COMMAND_NAME.fullmatch(made.name):
        return
    outside()
    try:
        os.unlink(made.name, dir_fd=made.dirfd)
    except OSError:
        pass


def _release(made: Made | None) -> None:
    if made is not None:
        try:
            os.close(made.dirfd)
        except OSError:
            pass


def _environment() -> dict[str, str]:
    env = {name: os.environ[name] for name in assistant.FIXED_NAMES if name in os.environ}
    env["PATH"] = assistant.SYSTEM_PATH
    return env


def open_terminal(
    settings: Settings, db: Database, bus: Bus | None, owner: str, agent: str, digest: str
) -> dict[str, Any]:
    """The owner's click. Order: this is the Mac app (409 `not_mac`), the card as it is NOW
    (lane, program, evidence, folder: its refusals), the digest the owner saw is the card's (409
    `stale`: a lane that changed since the card was shown opens nothing), the rate (429); then
    the one call."""
    if PLATFORM != "darwin":
        raise ApiError("not_mac", "Terminal is opened by the Mac app only", status=409)
    now_card = card(settings, db, agent)
    if digest != now_card["digest"]:
        raise ApiError("stale", "The agent's folder changed since it was shown", status=409)
    with _lock:
        now = time.monotonic()
        _clicks[:] = [t for t in _clicks if now - t < 60]
        if len(_clicks) >= PER_MINUTE:
            raise ApiError("too_many_requests", "Too many clicks: wait a minute", status=429)
        _clicks.append(now)
    still.last_look(db)
    mode: str = "plain"
    made: Made | None = None
    try:
        made = _write_command(settings, now_card["folder"], now_card["program"])
        _recheck(settings, made)  # the chain judged AGAIN, right before the open
        if _open([OPEN_PROGRAM, "-a", "Terminal", made.path]) == 0:
            mode = "running"
        else:
            _remove(
                made
            )  # Terminal would not take the file: nothing is left behind, the plain window follows
    except (OSError, subprocess.SubprocessError, ApiError):
        _remove(made)
    finally:
        _release(made)
    if mode == "plain" and _open([OPEN_PROGRAM, "-a", "Terminal"]) != 0:
        raise ApiError("open_failed", "Terminal could not be opened", status=502)
    with write_tx(db, bus) as tx:
        audit.record(
            tx,
            actor_id=owner,
            action="desktop.trust_terminal",
            target_id=agent,
            evidence={"agent": agent, "mode": mode},
            outcome="opened",
        )
    return {"v": 1, "opened": True, "program": now_card["program"], "mode": mode}
