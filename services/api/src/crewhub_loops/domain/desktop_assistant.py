"""CL-350 S1 (CL-398): 'Start my assistant' in the desktop app (design note CL-350, sections 2 and
4).

The owner's click makes the app's OWN program run the same `crewhub setup` a person would type, and
the page shows what it said in FIXED WORDS. Nothing here is a new road: the program is
`<data>/bin/crewhub-sidecar` (the app's link to its sidecar, the one CL-332 runs), its `cli setup
--json`, with the identity the app's CLI always has (`CHL_APP_DATA`).

What the request may decide, and what it may not:
  * the owner's session, an Origin and the owner id are checked by the route; a server (no
  `command_tool`) has none of this (`available`);
  * the program, its model and effort come from the owner's choice and are checked with the same
  validators the lane write uses (a model starts with a letter or digit, so it can never be a
    flag); every other part of the argument list is fixed; there is no shell and no value is ever
    put into a string that a shell reads;
  * `planDigest` is the digest of what only the SERVER knows and could change under the owner's eyes
  (the assistant's name, its herdr session, its folder): a click on a plan that moved runs nothing;
  * the approved snapshot (the assistant's name, its herdr session, its folder) travels into the run
    as fixed arguments, and `setup` answers `stale` and writes nothing when what it reads differs;
  * one run at a time, across processes: a `flock` on `<data>/runtime/setup-run.lock` is taken by
    the API, handed to the child (an inherited descriptor) and held by the child for its whole run;
    a new run is admitted only when that lock is free. Time alone never frees it.

What comes back is `{step, answer}` pairs, each from a fixed list. The program's own text (`detail`,
`again`: a path, a command) is NEVER read into the answer, the status file or the log.
The final state is written by a thread of this process; if the app quits first the program still
finishes, still holding the lock: the page says `running` while the lock is held, and `unknown` when
the file says `running` and nobody holds the lock (the run died).
"""

import hashlib
import json
import logging
import os
import pwd
import re
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, get_args

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import still
from crewhub_loops.contracts.desktop import AssistantAnswerWord
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_validation as rules
from crewhub_loops.domain import audit
from crewhub_loops.domain import models as model_list
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.fault_record import outside
from crewhub_loops.settings import LEAD_NAME_PATTERN, LEAD_SESSION_PATTERN, Settings

# Windows only (CL-457): Windows has no fcntl (no flock). This module is imported by the API's
# start; the assistant's run (its lock) is not ported: it fails there instead of running unlocked.
if sys.platform != "win32":
    import fcntl

log = logging.getLogger(__name__)

PROGRAM_KINDS = rules.KINDS
# what the app's CLI chooses for the assistant's folder (CL-349); shown as text, never resolved here
FOLDER = "~/crewhub-assistant"
RUN_SECONDS = (
    240  # doctor, the lead's start with its proof, the postman: each is at most 60 s on its own
)
DEADLINE_MARGIN = 10  # the child ends itself this many seconds before the API's time-out could
LOCK_NAME = "setup-run.lock"
STATUS_MAX_BYTES = 16 * 1024
STATUS_NAME = "setup-run.json"
# What the page shows per step and per answer: these lists and nothing else. The program's `step`
# text is mapped by its first words; the answers are the CLI's own fixed words (the
# list `crewhub setup` ends in) plus the app's own `timeout` and `unknown`.
STEP_WORDS = ("doctor", "herdr_session", "assistant", "postman", "other")
ANSWER_WORDS = get_args(AssistantAnswerWord)
RUN_STATES = ("idle", "running", "finished", "unknown")
# Only these names reach the program: a fixed system PATH (the program finds herdr and the agent
# programs in the usual folders by itself), the fixed names the supervisor gives its jobs, and
# the data folder that makes the CLI the APP's CLI.
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
FIXED_NAMES = ("HOME", "USER", "LOGNAME", "LANG", "TMPDIR")


def available(settings: Settings) -> bool:
    """The desktop app's API (the sidecar sets the link to its own program) or the SERVICE profile
    (CL-536 slice 6: the active release's own `crewhub setup`)."""
    return settings.command_tool != Path() or settings.service_profile


def data_dir(settings: Settings) -> Path:
    if settings.service_profile:
        return (
            settings.state_dir.parent
        )  # XS: the install's state folder holds `runtime/` beside `state/` and `uploads/`
    return settings.command_tool.parent.parent  # <data>/bin/crewhub-sidecar -> <data>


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
    """The run lock, or None when another run (this process or a detached child) holds it. The
    descriptor is the lock: whoever keeps it open keeps the lock, also after the API is gone."""
    fd = _open_lock(settings, create=True)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def running(settings: Settings) -> bool:
    """Does anybody hold the run lock now. A shared try that is let go at once: it never takes the
    lock away from a run that is about to start."""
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


# -- the plan: what the server alone knows ---------------------------------------------------------


def _lead(reader: Reader) -> dict[str, str] | None:
    row = reader.query_one(
        "SELECT principal_id, herdr_session FROM agents"
        " WHERE is_crewhub_lead = 1 AND disabled = 0 AND successor_id IS NULL"
    )
    if row is None:
        return None
    return {"name": str(row["principal_id"]), "session": str(row["herdr_session"])}


def digest_of(name: str, session: str) -> str:
    canonical = json.dumps(
        {"v": 1, "name": name, "session": session, "folder": FOLDER},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def plan(reader: Reader) -> dict[str, Any] | None:
    """The assistant's name, its herdr session and its folder, with the digest a click must carry;
    None until the owner has named the assistant."""
    lead = _lead(reader)
    if lead is None:
        return None
    return {**lead, "folder": FOLDER, "digest": digest_of(lead["name"], lead["session"])}


# -- the status file -------------------------------------------------------------------------------


def _clean_steps(raw: object) -> list[dict[str, str]]:
    steps: list[dict[str, str]] = []
    for item in raw if isinstance(raw, list) else []:
        if (
            isinstance(item, dict)
            and item.get("step") in STEP_WORDS
            and item.get("answer") in ANSWER_WORDS
        ):
            steps.append({"step": str(item["step"]), "answer": str(item["answer"])})
    return steps[:16]


def read_state(path: Path, alive: bool) -> dict[str, Any]:
    """The run as the page may see it: `{state, answer, steps, startedAt}` in fixed words. A file
    that is not a plain regular file of this user, too big or not exactly what `write_state`
    writes is `idle` (nothing is known). `alive` is whether the run lock is held: a held lock is a
    run that goes on (`running`, whatever the file says); a file that says `running` with nobody
    holding the lock is a run that died (`unknown`). Elapsed time decides nothing."""
    empty: dict[str, Any] = {"state": "idle", "answer": None, "steps": [], "startedAt": None}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return empty
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_size > STATUS_MAX_BYTES
        ):
            return empty
        data = json.loads(os.read(fd, STATUS_MAX_BYTES + 1).decode("utf-8"))
    except (OSError, ValueError):
        return empty
    finally:
        os.close(fd)
    if (
        not isinstance(data, dict)
        or data.get("v") != 1
        or data.get("state") not in ("running", "finished")
    ):
        return empty
    started = data.get("startedAt")
    if not isinstance(started, int) or isinstance(started, bool) or not 0 < started < 4_102_444_800:
        return empty
    answer = data.get("answer") if data.get("answer") in ANSWER_WORDS else None
    state = str(data["state"])
    if alive:
        state, answer = "running", None
    elif state == "running":
        state, answer = "unknown", "unknown"
    folder = data.get("folder")
    return {
        # the folder the run was started for (the server's own text): the trust step checks it
        # is the lane's folder; the route never sends it out (`AssistantRunOut` has none)
        "folder": folder if isinstance(folder, str) and len(folder) < 256 else None,
        "state": state,
        "answer": answer,
        "steps": _clean_steps(data.get("steps")),
        "startedAt": started,
    }


def current_run(settings: Settings) -> dict[str, Any]:
    """The run as the page sees it now: the file, judged against the run lock."""
    return read_state(status_path(settings), running(settings))


def write_state(
    path: Path,
    state: str,
    started: int,
    answer: str | None = None,
    steps: list[dict[str, str]] | None = None,
    folder: str | None = None,
) -> None:
    """Replace the status file: a temporary name made exclusively next to it (0600), then one
    rename. Fixed words and one integer only."""
    body = json.dumps(
        {
            "v": 1,
            "state": state,
            "startedAt": started,
            "answer": answer,
            "steps": _clean_steps(steps or []),
            "folder": folder,
        },
        separators=(",", ":"),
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


# -- what the program said, in fixed words ---------------------------------------------------------


def step_word(label: object) -> str:
    text = str(label).lower()
    if text.startswith("doctor"):
        return "doctor"
    if text.startswith("herdr session"):
        return "herdr_session"
    if text.startswith("crewhub lead"):
        return "assistant"
    if text.startswith("postman"):
        return "postman"
    return "other"


def words_of(stdout: bytes) -> tuple[str, list[dict[str, str]]]:
    """(the final answer, the steps) from `setup --json`'s one JSON object. Only `answer` and each
    step's `step` and `answer` are looked at, and only to be mapped onto the fixed lists;
    `detail` and `again` are never read. Anything else is `unknown`."""
    try:
        data = json.loads(stdout.decode("utf-8", "replace"))
    except ValueError:
        return "unknown", []
    if not isinstance(data, dict):
        return "unknown", []
    listed = data.get("steps")
    steps: list[dict[str, str]] = []
    for item in listed if isinstance(listed, list) else []:
        if isinstance(item, dict):
            said = item.get("answer")
            steps.append(
                {
                    "step": step_word(item.get("step")),
                    "answer": said if isinstance(said, str) and said in ANSWER_WORDS else "unknown",
                }
            )
    answer = data.get("answer")
    return (answer if isinstance(answer, str) and answer in ANSWER_WORDS else "unknown"), steps


def _environment(settings: Settings, lead: dict[str, str] | None = None) -> dict[str, str]:
    if settings.service_profile:
        return service_environment(settings, lead)
    env = {name: os.environ[name] for name in FIXED_NAMES if name in os.environ}
    env["PATH"] = SYSTEM_PATH
    env["CHL_APP_DATA"] = str(data_dir(settings))
    return env


SERVICE_PATH_PARTS = (
    ".local/bin",
    ".local/share/mise/shims",
    ".cargo/bin",
    ".bun/bin",
)  # where herdr and the agent programs usually are (as the job units' PATH)


def service_environment(settings: Settings, lead: dict[str, str] | None) -> dict[str, str]:
    """CL-536 §6b step 4: the environment of `crewhub setup` on a service install, BUILT FROM
    SCRATCH (nothing of this process's environment is inherited): HOME, a fixed PATH, the
    API's unix socket (Linux: the CLI reaches the API on its socket; `CREWHUB_LOOPBACK_PORT`
    is macOS only), `CREWHUB_NO_AUTOSTART=1` (it never starts Docker), `CREWHUB_SECRETS_DIR`
    (the install's keys), `CREWHUB_ADMIN` = the crewhub lead's name and
    `CREWHUB_HERDR_SESSION` from the database row: the run presents the lead's ADMIN key,
    not the browser's session. The owner's click authorizes running the fixed program
    (CL-335)."""
    home = os.path.expanduser("~")
    env = {
        "HOME": home,
        "PATH": ":".join(
            [
                *(f"{home}/{part}" for part in SERVICE_PATH_PARTS),
                "/usr/local/bin",
                "/usr/bin",
                "/bin",
            ]
        ),
        "LANG": "C.UTF-8",
        "CREWHUB_NO_AUTOSTART": "1",
        "CREWHUB_SOCKET": str(settings.socket_path),
        "CREWHUB_SECRETS_DIR": str(settings.service_config_dir / "secrets"),
    }
    env.update(darwin_additions(env["PATH"].split(":")))
    if lead is not None:
        env["CREWHUB_ADMIN"] = lead["name"]
        env["CREWHUB_HERDR_SESSION"] = lead["session"]
    return env


# One plain sentence per answer word, for the service log (the page has the same words
# in its own table).
SENTENCES = {
    "ok": "the assistant was started",
    "already_running": "it was already running",
    "restarted": "it was started again",
    "old_python": "python is older than 3.11",
    "no_herdr": "herdr does not answer",
    "no_session": "herdr has no work session of that name",
    "no_program": "the agent software is not installed",
    "not_logged_in": "the agent software is not signed in",
    "no_api": "crewhub could not be reached",
    "no_key": "an access key file is missing or not usable",
    "no_lead": "no assistant is named yet",
    "no_postman": "message delivery is not set up",
    "no_skill": "its skill could not be installed",
    "lane_exists": "the assistant already has a place in the work sessions",
    "folder_untrusted": "the agent software has no permission for the folder yet",
    "name_taken": "the assistant is already running",
    "pane_busy": "the terminal is busy",
    "not_your_team": "this computer may not start the agent",
    "start_unproven": "it was started but has not answered crewhub yet",
    "stale": "the plan changed",
    "timeout": "the start took too long",
    "unknown": "the answer could not be read",
}


def refusal_sentence(answer: str, steps: list[dict[str, str]]) -> str:
    """The answer's sentence and, when the run said so, the first step that did not pass (a
    fixed word): for the service log, never the program's own text."""
    first = next(
        (s["step"] for s in steps if s["answer"] not in ("ok", "already_running", "restarted")),
        None,
    )
    return SENTENCES.get(answer, "unknown") + (
        f" (first refusal at step {first})"
        if first and answer not in ("ok", "already_running", "restarted")
        else ""
    )


def _is_darwin() -> bool:
    return sys.platform == "darwin"


def darwin_additions(path_parts: list[str]) -> dict[str, str]:
    """CL-536 (the owner's Mac): on macOS ONLY, what the setup child needs besides the service's
    bare environment, so that the agent software finds its login (Claude Code keeps it in the
    Keychain) the way it does in the person's own shell: USER and LOGNAME from the password
    database for the service's OWN uid (never from a request), the user's own TMPDIR, and
    `/opt/homebrew/bin` AFTER the system folders (the bootstrap's trust line). No shell rc file
    is read. Linux and WSL: nothing."""
    if not _is_darwin():
        return {}
    extra: dict[str, str] = {}
    try:
        name = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        name = ""
    if (
        name
        and name.replace("_", "").replace("-", "").replace(".", "").isalnum()
        and len(name) < 64
    ):
        extra["USER"] = extra["LOGNAME"] = name
    temp = os.environ.get(
        "TMPDIR"
    )  # launchd gives a user agent its own; no new program is spawned for it
    if temp and temp.startswith("/") and len(temp) < 256:
        extra["TMPDIR"] = temp
    extra["PATH"] = ":".join([*path_parts, "/opt/homebrew/bin"])
    return extra


class ServiceProgramError(Exception):
    """The fixed program of the service cannot be run; the message is one fixed sentence."""


def service_program(settings: Settings) -> list[str]:
    """The ONE program a service install runs for the assistant: the ACTIVE release's own python and
    `clients/crewhub.py`, by absolute path from the manifest (`XC/service.json`, `release` =
    `<tag>+<commit>`), each checked before every run: a regular file, owned by this user or root,
    not writable by group or others, no link on the way in the release folder. Anything else is a
    refusal and nothing runs."""
    try:
        manifest = json.loads(_read_regular(settings.service_config_dir / "service.json", 65536))
        tag = str(manifest["release"]).split("+", 1)[0]
    except (OSError, ValueError, KeyError, TypeError):
        raise ServiceProgramError("The install's manifest cannot be read") from None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", tag):
        raise ServiceProgramError("The install's manifest names no release")
    release = settings.service_dir / "releases" / tag
    program = [release / ".venv" / "bin" / "python", release / "clients" / "crewhub.py"]
    for path in program:
        _check_program_file(path, settings.service_dir)
    return [str(path) for path in program]


def _read_regular(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid not in (os.getuid(), 0)
            or info.st_size > limit
        ):
            raise OSError("not a plain file of ours")
        return os.read(fd, limit + 1)
    finally:
        os.close(fd)


def _check_program_file(path: Path, root: Path) -> None:
    """A regular file (the venv's python is a link to the interpreter uv fetched, so only the LAST
    component of that one may be a link; the folders on the way are real folders of ours), ours or
    root's, not writable by group or others."""
    try:
        parts = path.relative_to(root).parts
        here = root
        for part in parts[:-1]:
            here = here / part
            info = os.lstat(here)
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid not in (os.getuid(), 0)
                or stat.S_IMODE(info.st_mode) & 0o022
            ):
                raise ServiceProgramError("The program of this install is not in a folder of yours")
        last = os.stat(path)  # follows the interpreter link of the venv
        if (
            not stat.S_ISREG(last.st_mode)
            or last.st_uid not in (os.getuid(), 0)
            or stat.S_IMODE(last.st_mode) & 0o022
        ):
            raise ServiceProgramError("The program of this install is not a plain file of yours")
        if path.name == "crewhub.py" and os.path.islink(path):
            raise ServiceProgramError("The program of this install is a link")
    except (OSError, ValueError):
        raise ServiceProgramError("The program of this install cannot be found") from None


def folder_path() -> str:
    """The assistant's folder as an absolute path: the app's CLI would choose the same, and it is
    passed as `--cwd` so the run cannot pick another."""
    return os.path.join(os.path.expanduser("~"), FOLDER[2:])


def argv(
    settings: Settings, current: dict[str, Any], kind: str, model: str, effort: str
) -> list[str]:
    """The ONE argument list: the app's program, `cli setup --json`, the owner's three checked
    choices, and the APPROVED snapshot (the assistant's name, its session, its folder) that `setup`
    must find true before it writes anything (`stale` otherwise). No flag is built from a value:
    kind and effort are from closed lists, a model starts with a letter or a digit, the name and the
    session match the patterns the owner's naming step enforced (a letter or digit first)."""
    if not re.fullmatch(LEAD_NAME_PATTERN, current["name"]) or not re.fullmatch(
        LEAD_SESSION_PATTERN, current["session"]
    ):
        raise ApiError("conflict", "The assistant's name or session is not plain", status=409)
    head = (
        service_program(settings)
        if settings.service_profile
        else [str(settings.command_tool), "cli"]
    )
    return [
        *head,
        "setup",
        "--json",
        "--kind",
        kind,
        "--model",
        model,
        "--effort",
        effort,
        "--expect-lead",
        current["name"],
        "--expect-session",
        current["session"],
        "--cwd",
        folder_path(),
        "--deadline-s",
        str(
            RUN_SECONDS - DEADLINE_MARGIN
        ),  # the child's OWN deadline, shorter than the API's: it ends itself
    ]


# -- the run ---------------------------------------------------------------------------------------


def _finish(
    settings: Settings,
    db: Database,
    bus: Bus | None,
    owner: str,
    started: int,
    answer: str,
    steps: list[dict[str, str]],
) -> None:
    try:
        write_state(status_path(settings), "finished", started, answer, steps, folder_path())
    # the file could not be written: the page then shows `unknown` once it is stale; never a crash
    # of the thread
    except OSError as exc:
        log.warning(
            "assistant setup: the status file could not be written (%s)", type(exc).__name__
        )
    try:
        with write_tx(db, bus) as tx:
            audit.record(
                tx,
                actor_id=owner,
                action="desktop.assistant_setup",
                target_id="assistant",
                evidence={"answer": answer},
                outcome="finished",
            )
    except Exception as exc:  # noqa: BLE001 - an audit failure must not leave the lock held
        log.warning(
            "assistant setup: the audit entry could not be written (%s)", type(exc).__name__
        )
    log.info("assistant setup: finished, answer %s: %s", answer, refusal_sentence(answer, steps))


def _run(
    settings: Settings,
    db: Database,
    bus: Bus | None,
    owner: str,
    started: int,
    command: list[str],
    lock_fd: int,
    env: dict[str, str],
) -> None:
    outside()
    try:
        # a fixed argument list, no shell, the app's own program, a fixed environment; the lock
        # descriptor is handed to the child, which then holds the lock for its whole run
        done = subprocess.run(  # noqa: S603
            command,
            check=False,
            capture_output=True,
            timeout=RUN_SECONDS,
            env=env,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            pass_fds=(lock_fd,),
        )
        answer, steps = words_of(done.stdout)
    except subprocess.TimeoutExpired:
        answer, steps = "timeout", []
    except OSError:
        answer, steps = "unknown", []
    try:
        _finish(settings, db, bus, owner, started, answer, steps)
    finally:
        os.close(lock_fd)  # this process lets go; the lock is free once the child is gone too


def start(
    settings: Settings,
    db: Database,
    bus: Bus | None,
    owner: str,
    *,
    kind: str,
    model: str,
    effort: str,
    plan_digest: str,
) -> dict[str, Any]:
    """The owner's click. Checks, in this order: the assistant is named (409 `no_lead`), the plan is
    the one the owner saw (409 `stale`), the choices (400), no run is going (409 `running`). Then
    the program runs on a thread of this process and the answer is the status as it stands
    (`running`)."""
    current = plan(db)
    if current is None:
        raise ApiError(
            "no_lead",
            "Name your assistant first: in the app, Setup, step Your assistant",
            status=409,
        )
    if plan_digest != current["digest"]:
        raise ApiError("stale", "The plan changed since it was shown: look at it again", status=409)
    rules.validate_kind(kind)
    rules.validate_model(model)
    # CL-676: the efforts the form offers for this program and model (`config/models.json`, the
    # list `GET /api/models` serves)
    model_list.check_effort(model_list.read_models(settings.config_dir), kind, model, effort)
    lock_fd = try_lock(settings)
    if lock_fd is None:
        raise ApiError("running", "A run is going", status=409)
    try:
        try:
            command = argv(
                settings, current, kind, model, effort
            )  # a refusal here runs and writes nothing
            env = _environment(settings, current)
        except ServiceProgramError as refused:
            raise ApiError("conflict", str(refused), status=409) from None
        still.last_look(db)  # before the file: refused after it, it would say `running` for ever
        started = int(time.time())
        write_state(status_path(settings), "running", started, folder=folder_path())
        with write_tx(db, bus) as tx:
            audit.record(
                tx,
                actor_id=owner,
                action="desktop.assistant_setup",
                target_id="assistant",
                evidence={"program": kind},
                outcome="started",
            )
        db.workers.start_daemon(
            "assistant-setup",
            lambda: _run(settings, db, bus, owner, started, command, lock_fd, env),
        )
        # The descriptor now belongs to the thread, which closes it after the final audit.
    except BaseException:
        os.close(lock_fd)
        raise
    return read_state(status_path(settings), True)
