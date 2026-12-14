"""CL-530: the lane runner's pure parts, the ONE reviewed code path that starts a lead on a computer with a host watch (the deploy lead calls the same through `crewhub lane start`).

Nothing here starts a program or touches herdr: every effect is a function the caller passes in (`LaneIO`), so a test runs the whole road with fakes. `clients/crewhub.py` supplies the real ones
(`agent_start` for the pane, the exports, the program and the proof; `herdr` for the keys of the trust step).

* `parse_lane_config`: the host-local `lane.toml` (paths, accounts, environment, permission mode, notify, one optional check), read strictly: an unknown key, a secret-looking environment name, an
  account-1 folder, a relative path: all refused. No secret lives in it.
* `answer_trust`: the folder-trust dialog, answered ONLY on a verified line: wait until it shows, ONE Down, ONE re-read, Enter only when the selected line is `❯ Yes, I trust this folder`; else Escape.
* `run_hook`: the optional `[checks] before_start` command: the spec as ONE JSON object on stdin, no shell, a minimal environment, a time-out; the answer is one line `ok` or `refuse <sentence>`; anything else,
  or a hook that fails, is a refusal (fail closed). No hook configured = no check.
* `check_process`: what the lead's program really runs with (config dir, flags, folder, identity) against what was asked; account 1 means CLAUDE_CONFIG_DIR NOT SET.
* `lane_start`: the order of it all, ending in ONE `RESULT {json}` line.
"""

import json
import os
import re
import shlex
import select
import subprocess
import time
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

HOOK_TIMEOUT_S = 20.0
HOOK_OUT_MAX = 4096
TRUST_TEXT = "Yes, I trust this folder"
TRUST_OTHER = "No, exit"  # the dialog's own second answer: the dialog is on the screen only when both lines are
PERMISSION_MODES = ("default", "acceptEdits", "bypassPermissions", "plan")
ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")
SECRET_LIKE = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL", re.IGNORECASE)
RESERVED_ENV = frozenset({"CREWHUB_AGENT", "CREWHUB_SECRETS_DIR", "CREWHUB_SOCKET", "CREWHUB_BUILDER", "CLAUDE_CONFIG_DIR", "PATH", "HOME", "CREWHUB_LOOPBACK_PORT"})
NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,31}")  # a lead's name: the CLI's AGENT_NAME rule
SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:\[\]-]{0,79}")  # the CLI's MODEL_ID_RE (a test compares them)
EFFORT = re.compile(r"[a-z][a-z0-9-]{0,15}")  # the CLI's EFFORT_RE
SHELL_PLAIN = re.compile(r"[A-Za-z0-9_./:@-]{1,200}")  # the CLI's SHELL_PLAIN
WHERE_WORDS = ("split", "tab", "space")
WORDS = frozenset({"ok", "no_herdr", "no_program", "not_logged_in", "no_api", "no_key", "pane_busy", "name_taken", "not_your_team", "old_python", "folder_untrusted", "start_unproven", "no_lane", "no_session"})
TOP_KEYS = frozenset({"secrets_dir", "socket", "program_dirs", "permission_mode", "accounts", "env", "notify", "checks", "deadline_s"})
SPEC_KEYS = frozenset({"lead", "session", "kind", "model", "effort", "cwd", "where", "account", "project_root", "request"})
REQUEST_ID = re.compile(r"ls_[0-9A-HJKMNP-TV-Z]{12}")  # the lead-start request this start answers (CL-544): the marker of a half-started start
DEADLINE_DEFAULT_S = 240.0
DEADLINE_RANGE = (30, 900)
UNTRUSTED_BY_HAND = "claude has not been told to trust this folder for this account: answer the trust question in the pane (open it once by hand), or start the lead from the web"
UNTRUSTED_SENTENCE = "claude has not been told to trust this folder for this account, and the runner answers that question only for the root folder of the lead's project on a start the web asked for: trust the folder once by hand, then start the lead again"
UNREADABLE_SENTENCE = "claude's own trust record for this account cannot be read, so the runner answers nothing (fail closed): open claude once for this account, then start the lead again"


class LaneError(Exception):
    """A refusal with the fixed word the host answers (`no_lane`: this computer cannot start it)."""

    def __init__(self, detail: str, word: str = "no_lane") -> None:
        super().__init__(detail)
        self.word, self.detail = word, detail


@dataclass(frozen=True)
class LaneConfig:
    accounts: Mapping[int, str | None]  # account id -> its CLAUDE_CONFIG_DIR (None = the standard account: the variable is ABSENT)
    secrets_dir: str | None = None
    socket: str | None = None
    program_dirs: tuple[str, ...] = ()
    permission_mode: str | None = None  # None = the program's own default
    env_default: Mapping[str, str] = field(default_factory=dict)
    env_lead: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    notify: tuple[tuple[str, str], ...] = ()  # (agent name, its herdr session)
    before_start: tuple[str, ...] | None = None
    deadline_s: float = DEADLINE_DEFAULT_S  # the runner ALWAYS ends with its RESULT line within this many seconds


def _plain(value: Any, what: str, *, maximum: int = 4096) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum or not value.isprintable():
        raise LaneError(f"lane.toml: {what} must be plain printable text")
    return value


def _folder(value: Any, what: str, home: Path) -> str:
    text = _plain(value, what)
    if text == "~" or text.startswith("~/"):
        text = str(home) + text[1:]  # the reader expands a leading ~ (nothing else is expanded)
    if not text.startswith("/") or os.path.normpath(text) != text or text == "/":
        raise LaneError(f"lane.toml: {what} must be an absolute, normalised folder")
    return text


def _env_table(table: Any, where: str) -> dict[str, str]:
    if not isinstance(table, dict):
        raise LaneError(f"lane.toml: {where} must be a table")
    out: dict[str, str] = {}
    for name, value in table.items():
        if not ENV_NAME.fullmatch(name) or name in RESERVED_ENV or name.startswith("CREWHUB_"):
            raise LaneError(f"lane.toml: {where}: {name!r} is not an environment name this file may set")
        if SECRET_LIKE.search(name):
            raise LaneError(f"lane.toml: {where}: {name} looks like a secret: no secret lives in this file (name a PATH instead)")
        if not isinstance(value, str) or not value or len(value) > 1024 or not value.isprintable():
            raise LaneError(f"lane.toml: {where}: the value of {name} must be printable text on one line")
        out[name] = value
    return out


def parse_lane_config(text: str, home: Path) -> LaneConfig:
    """The strict reading of `lane.toml`. Unknown keys, secret-looking environment names, unsafe values and ANY other shape this reader does not expect are a LaneError (`no_lane`)."""
    try:
        return _parse_lane_config(text, home)
    except LaneError:
        raise
    except Exception:  # noqa: BLE001 - a wrong shape (a number where a list is wanted, ...) is a refusal, never a crash
        raise LaneError("lane.toml has a shape this runner does not read") from None


def _deadline(value: Any) -> float:
    if value is None:
        return DEADLINE_DEFAULT_S
    if not isinstance(value, int) or isinstance(value, bool) or not DEADLINE_RANGE[0] <= value <= DEADLINE_RANGE[1]:
        raise LaneError(f"lane.toml: deadline_s is a whole number of seconds from {DEADLINE_RANGE[0]} to {DEADLINE_RANGE[1]}")
    return float(value)


def _parse_lane_config(text: str, home: Path) -> LaneConfig:
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise LaneError("lane.toml is not valid TOML") from None
    if set(raw) - TOP_KEYS:
        raise LaneError("lane.toml: unknown key " + ", ".join(sorted(set(raw) - TOP_KEYS)))
    accounts: dict[int, str | None] = {}
    table = raw.get("accounts", {})
    if not isinstance(table, dict):
        raise LaneError("lane.toml: [accounts] must be a table")
    for key, body in table.items():
        if key not in ("1", "2", "3", "4", "5", "6", "7", "8", "9") or not isinstance(body, dict) or set(body) - {"config_dir"}:
            raise LaneError(f"lane.toml: [accounts.{key}] takes only config_dir")
        folder = body.get("config_dir")
        if key == "1":
            if folder not in (None, ""):
                raise LaneError("lane.toml: account 1 is the standard account: CLAUDE_CONFIG_DIR stays ABSENT, leave config_dir out")
            accounts[1] = None
        else:
            where = _folder(folder, f"[accounts.{key}] config_dir", home)
            if where == str(home).rstrip("/"):
                raise LaneError(f"lane.toml: [accounts.{key}] config_dir is the home folder itself: give the account its own folder (account 1's record lives in HOME)")
            accounts[int(key)] = where
    permission = raw.get("permission_mode")
    if permission is not None and permission not in PERMISSION_MODES:
        raise LaneError("lane.toml: permission_mode is one of " + ", ".join(PERMISSION_MODES))
    env = raw.get("env", {})
    if not isinstance(env, dict):
        raise LaneError("lane.toml: [env] must be a table")
    default = _env_table(env.get("default", {}), "[env.default]")
    leads: dict[str, dict[str, str]] = {}
    for lead, body in env.items():
        if lead == "default":
            continue
        if NAME.fullmatch(lead) is None:
            raise LaneError(f"lane.toml: [env.{lead}] is not a lead's name")
        leads[lead] = _env_table(body, f"[env.{lead}]")
    notify: list[tuple[str, str]] = []
    block = raw.get("notify", {})
    if not isinstance(block, dict) or set(block) - {"agents"}:
        raise LaneError("lane.toml: [notify] takes only agents")
    for item in block.get("agents", []):
        if not isinstance(item, dict) or set(item) != {"name", "session"} or not isinstance(item["name"], str) or not isinstance(item["session"], str) or NAME.fullmatch(item["name"]) is None or SESSION.fullmatch(item["session"]) is None:
            raise LaneError("lane.toml: each [[notify.agents]] has a name and a session, plain words")
        notify.append((item["name"], item["session"]))
    checks = raw.get("checks", {})
    if not isinstance(checks, dict) or set(checks) - {"before_start"}:
        raise LaneError("lane.toml: [checks] takes only before_start")
    hook: tuple[str, ...] | None = None
    if "before_start" in checks:
        text_ = _plain(checks["before_start"], "[checks] before_start", maximum=1024)
        try:
            hook = tuple(shlex.split(text_))
        except ValueError:
            raise LaneError("lane.toml: [checks] before_start is not a command line") from None
        if not hook or not hook[0].startswith("/"):
            raise LaneError("lane.toml: [checks] before_start starts with an absolute program path")
    programs = raw.get("program_dirs", [])
    if not isinstance(programs, list):
        raise LaneError("lane.toml: program_dirs is a list of folders")
    return LaneConfig(
        accounts=accounts,
        secrets_dir=None if "secrets_dir" not in raw else _folder(raw["secrets_dir"], "secrets_dir", home),
        socket=None if "socket" not in raw else _folder(raw["socket"], "socket", home),
        program_dirs=tuple(_folder(p, "program_dirs", home) for p in programs),
        permission_mode=permission,
        env_default=default,
        env_lead=leads,
        notify=tuple(notify),
        before_start=hook,
        deadline_s=_deadline(raw.get("deadline_s")),
    )


def env_for(config: LaneConfig, lead: str) -> list[tuple[str, str]]:
    """The extra variables exported in the lead's pane, after the CREWHUB_* ones: `[env.default]`, then `[env.<lead>]` (the lead's own wins)."""
    merged = {**config.env_default, **config.env_lead.get(lead, {})}
    return sorted(merged.items())


def missing_folder_sentence(cwd: str) -> str:
    """CL-530: the ONE sentence for a lead's folder that is not there (the lead road never tells a person to make it)."""
    return f"The lead's folder {cwd} does not exist on this computer. Nothing was started."


def check_folder(cwd: Any, home: Path, lstat: Callable[[str], os.stat_result] = os.lstat, allow_missing: bool = False) -> str:
    """The lead's folder, judged HERE and FIRST (independent of any later step, the skill's included): absolute, normalised, printable, strictly UNDER this user's HOME, and no part of it below HOME is a link. A part that
    is not there is the end of the walk, and the folder is then refused as `no_lane` with ONE plain sentence (CL-530: a folder that does not exist is never `folder_untrusted`; nothing is made, nothing
    is started). A LaneError otherwise."""
    if not isinstance(cwd, str) or not cwd.startswith("/") or os.path.normpath(cwd) != cwd or not cwd.isprintable() or len(cwd) > 1024:
        raise LaneError("the folder is not an absolute, normalised path", "no_lane")
    root = str(home).rstrip("/")
    if cwd == root or not cwd.startswith(root + "/"):
        raise LaneError("the folder is not strictly under this user's home: a lead is started only in the person's own folders", "no_lane")
    here = root
    for part in cwd[len(root) + 1 :].split("/"):
        here = here + "/" + part
        try:
            info = lstat(here)
        except FileNotFoundError:
            if allow_missing:  # CL-530 part 2: ONLY the project's root folder the server vouches for may be missing here; the start road makes it later (after every approval, right before the pane)
                break
            raise LaneError(missing_folder_sentence(cwd), "no_lane") from None
        except OSError:
            raise LaneError("a part of the folder cannot be looked at", "no_lane") from None
        if (info.st_mode & 0o170000) == 0o120000:
            raise LaneError("a part of the folder is a link: the lead is not started there", "no_lane")
    return cwd


def check_spec(spec: Mapping[str, Any], config: LaneConfig, home: Path, lstat: Callable[[str], os.stat_result] = os.lstat) -> dict[str, Any]:
    """The start's values, checked FIRST and ALL of them (every later step, and every notice, only ever sees these): EXACTLY the known keys (anything else is refused), a lead's name, a plain session, a model and an
    effort by the CLI's rules, a place from the closed list, an account the file names, and the folder (`check_folder`). A LaneError otherwise: nothing is run and nothing is said to anybody."""
    if set(spec) - SPEC_KEYS or not {"lead", "session", "kind", "model", "cwd"} <= set(spec):
        raise LaneError("the start request carries a field this computer does not know (or lacks one)", "no_lane")
    lead, session, model = spec["lead"], spec["session"], spec["model"]
    effort, where = spec.get("effort") or "medium", spec.get("where") or "space"
    if not isinstance(lead, str) or NAME.fullmatch(lead) is None:
        raise LaneError("not a lead's name", "no_lane")
    if spec["kind"] != "claude":
        raise LaneError("only a claude lead is started by the runner", "no_lane")
    if not isinstance(session, str) or SHELL_PLAIN.fullmatch(session) is None or session.startswith("-"):
        raise LaneError("the herdr session is not a plain name", "no_lane")
    if not isinstance(model, str) or MODEL_ID.fullmatch(model) is None:
        raise LaneError("the model is not a plain model id", "no_lane")
    if not isinstance(effort, str) or EFFORT.fullmatch(effort) is None:
        raise LaneError("the effort is not a plain word", "no_lane")
    if where not in WHERE_WORDS:
        raise LaneError("the place is not one of split, tab, space", "no_lane")
    account = spec.get("account")
    if account is None:
        account = 1
    if not isinstance(account, int) or isinstance(account, bool) or account not in config.accounts:
        raise LaneError(f"lane.toml has no entry for account {account}: nothing was started", "no_lane")
    root = spec.get("project_root")
    if root is not None and (not isinstance(root, str) or not root.startswith("/") or os.path.normpath(root) != root or not root.isprintable() or len(root) > 1024):
        raise LaneError("the project's root folder is not an absolute, normalised path", "no_lane")
    request = spec.get("request")
    if request is not None and (not isinstance(request, str) or REQUEST_ID.fullmatch(request) is None):
        raise LaneError("the request id is not a lead-start request id", "no_lane")
    return {**spec, "effort": effort, "where": where, "account": account, "project_root": root, "request": request, "cwd": check_folder(spec["cwd"], home, lstat, allow_missing=isinstance(root, str) and root == spec["cwd"])}


def may_answer_trust(spec: Mapping[str, Any]) -> bool:
    """claude's folder-trust question may be answered ONLY for exactly the root folder the SERVER vouches for (the lead's project, whose folder is on this machine: from the start request, never from the screen). Also
    needed, and decided by the caller: claude's own record says `untrusted`, and the start came from the server (the hand road never answers)."""
    return isinstance(spec.get("project_root"), str) and spec["project_root"] == spec["cwd"]


# -- the optional check -------------------------------------------------------------------------------------------------


def hook_answer(output: str) -> tuple[bool, str]:
    """EXACTLY ONE answer line: `ok`, or `refuse <reason>` (one trailing newline is fine). Anything else (a second line, an empty answer, too much, any other word) is a refusal (fail closed)."""
    if not output or len(output) > HOOK_OUT_MAX:
        return False, "the check answered nothing, or too much"
    line = output[:-1] if output.endswith("\n") else output
    if "\n" in line or "\r" in line:
        return False, "the check answered more than one line"
    if line == "ok":
        return True, ""
    if line == "refuse" or line.startswith("refuse "):
        return False, " ".join(line[len("refuse") :].split())[:200] or "the check refused"
    return False, "the check answered something else than ok or refuse"


def _stop(proc: Any) -> None:
    """The hook's OWN process, by its own handle (never a name, never a group): killed, then reaped."""
    try:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=3)
    except Exception:  # noqa: BLE001 - nothing here may fail the start's refusal
        pass


def run_hook(
    config: LaneConfig,
    spec: Mapping[str, Any],
    home: str,
    spawn: Callable[..., Any] = subprocess.Popen,
    clock: Callable[[], float] = time.monotonic,
    wait_readable: Callable[..., Any] = select.select,
) -> tuple[bool, str]:
    """(allowed, reason). No hook configured: allowed. Configured: the spec as one JSON object on stdin, no shell, a fixed minimal environment, stderr to /dev/null, and stdout read at most `HOOK_OUT_MAX + 1` bytes WHILE it is read
    (more is a refusal and the hook's own process is killed), all inside `HOOK_TIMEOUT_S` (past it the process is killed). A hook that fails, times out, overflows or answers anything else refuses."""
    if config.before_start is None:
        return True, ""
    body = json.dumps({k: spec[k] for k in sorted(spec)}, separators=(",", ":")).encode()
    try:
        proc = spawn(list(config.before_start), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False, cwd="/", close_fds=True, env={"PATH": "/usr/bin:/bin", "HOME": home, "LC_ALL": "C.UTF-8"})
    except (OSError, ValueError):
        return False, "the check could not be run"
    try:
        try:
            proc.stdin.write(body)
            proc.stdin.close()
        except OSError:
            return False, "the check could not be run"
        deadline = clock() + HOOK_TIMEOUT_S
        fd = proc.stdout.fileno()
        data = b""
        while True:
            left = deadline - clock()
            if left <= 0:
                return False, "the check did not answer in time"
            ready, _w, _x = wait_readable([fd], [], [], min(left, 0.5))
            if not ready:
                continue
            chunk = os.read(fd, HOOK_OUT_MAX + 1 - len(data))
            if not chunk:
                break
            data += chunk
            if len(data) > HOOK_OUT_MAX:
                return False, "the check answered too much"
        try:
            code = proc.wait(timeout=max(deadline - clock(), 0.1))
        except subprocess.TimeoutExpired:
            return False, "the check did not end in time"
        if code != 0:
            return False, "the check failed"
        return hook_answer(data.decode("utf-8", "replace"))
    finally:
        _stop(proc)
        try:
            proc.stdout.close()
        except Exception:  # noqa: BLE001
            pass


# -- the trust dialog -------------------------------------------------------------------------------------------------


TRUST_HEADING = "Quick safety check:"
TRUST_FOOTER = "Enter to confirm \u00b7 Esc to cancel"  # the real dialog's last line, exactly (spaces and no-break spaces normalised before the compare)
TRUST_ANSWERS = frozenset({TRUST_OTHER, TRUST_TEXT})
TRUST_WORKSPACE = "Accessing workspace:"  # CL-588: the line above the folder's path in the newer dialog (the one with `Yes` preselected)


def dialog_root(screen: str | None) -> str | None:
    """CL-588: the folder the ACTIVE dialog is for, from the RAW lines of the screen (no blank-line filtering, no no-break-space folding), failing closed on every doubt: EXACTLY ONE line on the whole screen
    holds `Accessing workspace:` (zero, or two or more: None); the very next raw line is the path line, minus ONLY its leading spaces (a trailing character of any kind stays in it, so the caller's exact compare
    fails); only EMPTY lines (nothing but ASCII spaces) may follow before the `Quick safety check:` heading line, so a line of no-break spaces (a wrapped continuation) is not skipped; and that heading must sit
    inside the active dialog (`active_dialog`'s own window: among the last lines before the two answers and the footer). The caller compares the result, exactly, with the root the server vouches for."""
    raw = (screen or "").split("\n")
    marked = [at for at, line in enumerate(raw) if TRUST_WORKSPACE in line]
    if len(marked) != 1 or raw[marked[0]].strip(" ") != TRUST_WORKSPACE or marked[0] + 1 >= len(raw):
        return None
    path = raw[marked[0] + 1].lstrip(" ")
    if not path:
        return None
    at = marked[0] + 2
    while at < len(raw) and raw[at].strip(" ") == "":
        at += 1
    if at >= len(raw) or not " ".join(raw[at].replace("\u00a0", " ").split()).startswith(TRUST_HEADING):
        return None
    if any(" ".join(line.replace("\u00a0", " ").split()).startswith(TRUST_HEADING) for line in raw[at + 1 :]):
        return None  # an earlier block, with the real dialog (its own heading) after it: the block found is not the active dialog's
    filled = [i for i, line in enumerate(raw) if line.strip()]  # the dialog's own lines (the same notion of a blank as `active_dialog`)
    if len(filled) < 4 or at not in filled[max(0, len(filled) - 14) : -3]:
        return None
    return path


def _answer_of(line: str) -> str:
    """The text of an answer line: an optional selection arrow and the spaces around it removed, nothing else."""
    text = line.strip()
    return text[1:].strip() if text.startswith("\u276f") else text


def active_dialog(screen: str | None) -> bool:
    """The trust dialog is recognised ONLY by its REAL structure (claude, seen on the production host): a line that STARTS with `Quick safety check:` (the heading), the explanation, `Security guide`, then the two answer lines, each
    EXACTLY `No, exit` / `Yes, I trust this folder` once an optional `\u276f` and the spaces are removed (nothing else on those lines; either order; `\u276f No, exit` is selected first), as the last two lines before the footer,
    and the footer REQUIRED and exactly `Enter to confirm \u00b7 Esc to cancel` as the very last line. Anything else is not the dialog: a help text that names the answers, a typed line, an old dialog with anything after it."""
    if screen is None:
        return False
    lines = [" ".join(line.replace("\u00a0", " ").split()) for line in screen.splitlines() if line.strip()]
    if len(lines) < 4 or lines[-1] != TRUST_FOOTER:
        return False
    answers = {_answer_of(lines[-3]), _answer_of(lines[-2])}
    if answers != TRUST_ANSWERS:
        return False
    return any(line.startswith(TRUST_HEADING) for line in lines[max(0, len(lines) - 14) : -3])


def _selected_lines(screen: str | None) -> list[str]:
    return [" ".join(line.replace("\u00a0", " ").split()) for line in (screen or "").splitlines() if line.replace("\u00a0", " ").lstrip().startswith("\u276f")]


def _selected_is(screen: str | None, answer: str) -> bool:
    """Exactly ONE line of the screen carries the selection arrow and it is exactly `\u276f <answer>` (spaces and no-break spaces normalised)."""
    lines = _selected_lines(screen)
    return len(lines) == 1 and lines[0] == f"\u276f {answer}"


def _unselected(screen: str | None, answer: str) -> bool:
    """The answer is on the screen WITHOUT the arrow: its own line is exactly the answer."""
    return any(" ".join(line.replace("\u00a0", " ").split()) == answer for line in (screen or "").splitlines())


def answer_trust(
    read_screen: Callable[[], str | None],
    send_key: Callable[[str], None],
    sleep: Callable[[float], None],
    status: Callable[[], str | None],
    waits: int = 30,
    step: float = 1.5,
    alive: Callable[[], bool] = lambda: True,
    root: str | None = None,
) -> str:
    """Answer claude's folder-trust question by a STATE-CHANGE PROOF (text alone is not enough: a paste into the input box can copy the dialog's every line). `answered`, `not_shown` (no dialog in the time given), or
    `folder_untrusted`. All of it is needed, in this order:
    * before the Down: the screen is the active dialog (`active_dialog`), herdr's OWN status of the agent is `blocked` (herdr recognises a question UI; a paste is not that), exactly one line is selected and it is
      `\u276f No, exit`; otherwise Escape (and nothing at all when the dialog text shows but herdr never says `blocked`: nothing is pressed into what may be the input box);
    * ONE Down, ONE re-read; after it: still blocked, still the active dialog, exactly one selected line and it is `\u276f Yes, I trust this folder`, and `No, exit` is on the screen WITHOUT the arrow (the arrow MOVED);
    * only then Enter. Anything else, at any point: Escape and `folder_untrusted`. Never a Down in a loop.
    * CL-588: the newer dialog has `\u276f Yes, I trust this folder` PRESELECTED (`No, exit` without the arrow) and a first line `Accessing workspace:` with the folder's path under it. It is answered, with ONE Enter
      and no Down, ONLY when `root` (the folder the server vouches for; None = never) is EXACTLY that path line, herdr says `blocked`, and ONE re-read after a pause shows the same: still the active dialog, still
      `Yes` the only selected line, `No, exit` still without the arrow, still that path. Anything else: Escape and `folder_untrusted`.
    * `alive` is asked right before EACH key (Down, Enter, Escape): when the runner's deadline has passed nothing more is pressed and the answer is `folder_untrusted`."""
    seen = False
    for _ in range(waits):
        if not alive():
            return "folder_untrusted" if seen else "not_shown"
        screen = read_screen()
        if active_dialog(screen):
            seen = True
            if status() != "blocked":
                sleep(step)
                continue
            if not alive():
                return "folder_untrusted"
            if _selected_is(screen, TRUST_TEXT) and _unselected(screen, TRUST_OTHER):  # CL-588: the variant with `Yes` preselected
                if root is None or dialog_root(screen) != root:
                    send_key("Escape")
                    return "folder_untrusted"
                sleep(0.8)
                again = read_screen()
                if not alive():
                    return "folder_untrusted"
                if status() == "blocked" and active_dialog(again) and _selected_is(again, TRUST_TEXT) and _unselected(again, TRUST_OTHER) and dialog_root(again) == root:
                    send_key("Enter")
                    return "answered"
                send_key("Escape")
                return "folder_untrusted"
            if not _selected_is(screen, TRUST_OTHER):
                send_key("Escape")
                return "folder_untrusted"
            send_key("Down")
            sleep(0.8)
            again = read_screen()
            if not alive():
                return "folder_untrusted"
            if status() == "blocked" and active_dialog(again) and _selected_is(again, TRUST_TEXT) and _unselected(again, TRUST_OTHER):
                send_key("Enter")
                return "answered"
            send_key("Escape")
            return "folder_untrusted"
        sleep(step)
    return "folder_untrusted" if seen else "not_shown"


# -- what the program really runs with ------------------------------------------------------------------------------


def check_process(facts: Mapping[str, Any] | None, spec: Mapping[str, Any], config: LaneConfig) -> str | None:
    """None = as asked, else ONE sentence. `facts` = {env: {name: value}, args: str, cwd: str}. Account 1: CLAUDE_CONFIG_DIR must be NOT SET (not empty, not ~/.claude); another account: exactly its folder."""
    if facts is None:
        return "the program's process could not be read"
    env, args, wanted = facts.get("env", {}), str(facts.get("args", "")), config.accounts[spec["account"]]
    if wanted is None:
        if "CLAUDE_CONFIG_DIR" in env:
            return "the program has CLAUDE_CONFIG_DIR set on the standard account"
    elif env.get("CLAUDE_CONFIG_DIR") != wanted:
        return f"the program's CLAUDE_CONFIG_DIR is not {wanted}"
    flags = f"--model {spec['model']} --effort {spec.get('effort') or 'medium'}"
    if flags not in args:
        return "the program's flags are not the ones asked for"
    if config.permission_mode is not None and f"--permission-mode {config.permission_mode}" not in args:
        return "the program's permission mode is not the one asked for"
    if facts.get("cwd") != spec["cwd"]:
        return "the program stands in another folder"
    if env.get("CREWHUB_AGENT") != spec["lead"]:
        return "the program does not run as the lead"
    return None


# -- the whole road -----------------------------------------------------------------------------------------------------


class LaneIO(Protocol):
    def trust_state(self, spec: dict[str, Any], config: LaneConfig) -> str: ...
    def start(self, spec: dict[str, Any], config: LaneConfig, answer_trust: bool, trust_expected: bool = True) -> tuple[str, str, dict[str, Any]]: ...
    def process_facts(self, spec: dict[str, Any], pane: str) -> dict[str, Any] | None: ...
    def notify(self, agent: str, session: str, line: str, lead_pane: str | None = None) -> None: ...
    def left(self) -> float: ...


def notice_line(spec: Mapping[str, Any], word: str) -> str:
    """The ONE line after a start, from a fixed template: only the CHECKED lead's name, model and account and a fixed word (no free text from the request: `check_spec` ran first)."""
    word = word if word in WORDS else "start_unproven"
    return f"crewhub lane start: lead {spec['lead']} {'running' if word == 'ok' else 'not started: ' + word} (account {spec['account']}, {spec['model']}). Inventory export stays yours."


def result_line(spec: Mapping[str, Any] | None, word: str, detail: str, facts: Mapping[str, Any]) -> str:
    body: dict[str, Any] = {"v": 1, "word": word, "detail": " ".join(detail.split())[:300]}
    if spec is not None:
        body.update({"lead": spec["lead"], "account": spec["account"], "model": spec["model"], "effort": spec.get("effort"), "cwd": spec["cwd"], "session": spec["session"]})
    if facts.get("pane"):
        body["pane"] = facts["pane"]
    return "RESULT " + json.dumps(body, separators=(",", ":"), sort_keys=True)


def lane_start(spec_in: Mapping[str, Any], config: LaneConfig, io: LaneIO, home: str, hook: Callable[..., tuple[bool, str]] = run_hook, lstat: Callable[[str], os.stat_result] = os.lstat, emit: Callable[[str], None] | None = None, by_hand: bool = False) -> tuple[str, str, dict[str, Any], str]:
    """(word, detail, facts, the RESULT line). The order: the values and the account, the optional check (nothing is started when it refuses), the start (the checks, the pane, the exports, the program, the trust
    step, the skill, the proof), the process check, one notice per name in `[notify]` (a failed notice is never a failed start)."""
    try:
        spec = check_spec(spec_in, config, Path(home), lstat)
    except LaneError as refused:
        refusal_line = result_line(None, refused.word, refused.detail, {})
        if emit is not None:
            emit(refusal_line)
        return refused.word, refused.detail, {}, refusal_line
    allowed, reason = hook(config, spec, home)
    if not allowed:
        detail = f"the before-start check refused: {reason}"
        refusal_line = result_line(spec, "no_lane", detail, {})
        if emit is not None:
            emit(refusal_line)
        return "no_lane", detail, {}, refusal_line
    try:
        state = io.trust_state(spec, config)  # claude's OWN record for the account the lead runs on
        if state == "unreadable":  # fail closed: no answer, nothing started
            word, detail, facts = "folder_untrusted", UNREADABLE_SENTENCE, {}
        elif state == "untrusted" and (by_hand or not may_answer_trust(spec)):  # claude would ask: never on the hand road, never outside the project's root folder: nothing is started
            word, detail, facts = "folder_untrusted", UNTRUSTED_BY_HAND if by_hand else UNTRUSTED_SENTENCE, {}
        else:
            # CL-588: the trust step is armed whenever the SERVER vouches for the root (never on the account's own record alone) and the start is not by hand; `trust_expected` says the record expects a question
            # (untrusted: the step always runs), else it runs only when the program turns out not to be ready (a newer claude asks per folder even where a parent folder is trusted)
            word, detail, facts = io.start(spec, config, may_answer_trust(spec) and not by_hand, state == "untrusted")
    except Exception as exc:  # noqa: BLE001 - the runner ALWAYS ends with ONE RESULT line, whatever a step raised
        made = getattr(io, "started_pane", None)  # CL-556: a pane the start made is not forgotten because a step raised
        word, detail, facts = "start_unproven", f"the start stopped on an error ({type(exc).__name__})", ({"pane": made} if isinstance(made, str) else {})
    if word == "ok":
        try:
            found = io.process_facts(spec, str(facts.get("pane", "")))
        except Exception:  # noqa: BLE001 - an unreadable process is a refusal below, never a missing RESULT line
            found = None
        refusal = check_process(found, spec, config)
        if refusal is not None:
            word, detail = "start_unproven", f"{refusal}; the lead stays where it is"
    line = result_line(spec, word, detail, facts)
    if emit is not None:
        emit(line)  # the RESULT line comes FIRST: no notice can delay it
    for agent, session in config.notify:
        if agent == spec["lead"]:  # CL-556: the start never sends its notice to the lead being started
            continue
        try:
            if io.left() <= 0:  # the notices run only with what is left of the overall deadline
                break
            made = facts.get("pane") if isinstance(facts.get("pane"), str) else getattr(io, "started_pane", None)
            io.notify(agent, session, notice_line(spec, word), made if isinstance(made, str) else None)
        except Exception:  # noqa: BLE001 - a notice never decides a start
            pass
    return word, detail, facts, line
