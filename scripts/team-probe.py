#!/usr/bin/env python3
"""team-probe.py: ONE snapshot of every herdr session's agents, PUT to /api/team/snapshot (CL-285 piece A), then the unsent-input pass, PUT to /api/team/inputs (CL-781 PR A). The Python twin of `scripts/team-probe.sh` for a machine that cannot run
that one (macOS: no GNU `timeout`, bash 3.2 without `mapfile`, the API on a loopback port instead of a socket): a launchd agent runs it every 30 s, one pass and exit.

What it does and nothing else:
  - READS herdr, only `herdr session list --json` and `herdr --session <s> agent list`, through the client library's two bounded helpers (`herdr_session_rows`, `herdr_agents`: argv
    lists, no shell, 15 s for the session list and 5 s for each agent list, the direct child is stopped on a timeout). It never writes to herdr, never reads a screen, never sends a key press into a pane.
  - reduces what it read exactly as the bash probe does: a status of the five words (`blocked` is herdr's own word for an agent that waits on a question), the agent's name,
    pane and workspace ids (plain identifiers), and ONE short context line with control characters, escapes and anything shaped like a secret removed;
  - PUTs the snapshot as the agent `team-probe` (CREWHUB_AGENT) through the client library's `Api`, which reads the key from its 0400 file at the moment of the call, sends it only in
    the Authorization header, and on a Mac checks who holds the other end of the loopback connection BEFORE it sends anything. This file never sees, prints, logs or stores the key.
  - CL-781: after a snapshot the API took, the UNSENT-INPUT pass of `team-probe.sh` (W6a, `sh:206-293`), with the same rules: the idle/done lanes of this snapshot, a rotating
    slice (CHL_PROBE_INPUT_BATCH lanes, default 12; the slot is the clock / CHL_PROBE_SLOT_S, default 30; CHL_PROBE_SLOT is a test hook), each read ONCE with
    `herdr --session <s> agent read <name> --source visible --format ansi --lines 12` (at most 2 s and 64 KiB; a flood or a failed read gives nothing), judged in this process
    by the one parser (`crewhub_input.lane_report`, loaded by the client's `input_module`), and only lanes with a `typed` or `unknown` box are PUT to /api/team/inputs: ids, a
    keyed hash and a length, never the text. The screen is never written to disk or printed. The hash key is the install's own: `probe-input.key` in the secrets folder,
    0400, made on first use; never printed or logged. CHL_PROBE_INPUTS=0 turns the pass off. A failure of this pass is one stderr line and never changes the exit status.
  - CL-781 B: then the RUNTIME pass of `team-probe.sh` (AG3, `sh:295-484`), with the same rules: the registered lanes (`GET /api/agents`: agent ids and their herdr sessions) of
    this snapshot in a rotating slice (CHL_PROBE_RUNTIME_BATCH, default 12), each pane's foreground process read with `herdr --session <s> pane process-info --pane <pane>` (at
    most 0.6 s and 64 KiB; reads stop after 1.2 s, the rest of the slice says unknown), and only allowlisted values are PUT to /api/team/runtime: the program kind, the model,
    effort and permission mode as its argv gives them once, and the conversation id from `agent list`. No argv, environment or screen leaves the process. If NO pane answered
    in a pass (herdr cannot read process info here: the coordinator's guard, 6/12), nothing is sent that round, so rows of nulls never overwrite what is known.
    CHL_PROBE_RUNTIME=0 turns it off; CHL_PROBE_RUNTIME_BUDGET_S (1..3, default 3). A 409 (no owner who is an enabled admin) is silent; any other failure is one stderr line.
  - TIME: ONE deadline for the whole run (RUN_S, 18 s, inside the unit's 20 s): the snapshot's herdr reads stop at SNAPSHOT_READ_S (10 s) and its PUT gets what is left; the
    input pass gets at most CHL_PROBE_INPUT_BUDGET_S (default 8) of what is left after the snapshot, and starts only with at least 1 s left. Every API call is bounded by an ENFORCED absolute deadline
    (`api_call`: the client's socket wait, the socket timeout and one alarm all end at it), so no call, not even one to an API that is restarting, runs past the run.

Env: CREWHUB_AGENT (default team-probe), CREWHUB_SECRETS_DIR, CREWHUB_SOCKET or CREWHUB_LOOPBACK_PORT (as `crewhub`), CHL_TEAM_SESSIONS (space separated; else the running sessions of
`herdr session list --json`, else `default`). The client is always clients/crewhub.py of this checkout (CL-610.8: no variable chooses another file). Exit 0: the API took the snapshot (204). Exit 1: nothing could be read or the
API refused; exit 2: a bad configuration. Nothing is printed on success.
"""

import http.client
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

STATUSES = {"working", "idle", "done", "blocked", "unknown"}
MAX_SESSIONS = 64  # the server's limits (domain/team.py): a snapshot over them would be refused whole
MAX_AGENTS = 512
CONTEXT_MAX = 200
HERDR_MAX_BYTES = 1024 * 1024  # what one herdr call may hand back (CL-295): more is a failed call, never half an answer
HERDR_CALL_S = 5.0  # one herdr call
RUN_S = 18.0  # CL-781: the whole run, inside the Linux unit's TimeoutStartSec=20: every PUT ends before the unit would stop the probe
SNAPSHOT_READ_S = 10.0  # the snapshot's herdr reads: a machine with many slow sessions sends what it has read in time, and leaves time for its PUT and the input pass
PUT_S = 10.0  # one PUT at most (and never past the run's deadline)
MIN_PASS_S = 1.0  # a pass after the snapshot starts only with this much time left
API_MIN_S = 0.1  # an API call is not even made with less than this left of its deadline
INPUT_READ_S = 2.0  # one lane's screen read (sh:268)
INPUT_LINES = "12"  # the visible lines read (sh:273): the screens the parser was proven on
ROSTER_MAX_BYTES = 65536  # the bash probe's cap on the GET /api/agents answer (curl --max-filesize 65536 and read(65537), sh:308-313): over it, no runtime pass
PROCESS_READ_S = 0.6  # one pane's process info (sh:351)
PROCESS_MAX_BYTES = 65536  # sh:356-359
PROCESS_WINDOW_S = 1.2  # the reads stop after this, to keep time for the upload (sh:463-464)
RT_SESSION = re.compile(r"[a-z][a-z0-9_-]{0,31}")  # sh:329
RT_NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,31}")  # sh:330
RT_PANE = re.compile(r"w[0-9A-Za-z]{1,6}:p[0-9A-Za-z]{1,8}")  # sh:331, as ids.PANE_ID_PATTERN
RT_MODEL = re.compile(r"(claude|gpt|o[0-9]|gemini)-[a-z0-9.-]{1,48}(\[1m\])?")  # sh:332, as ids.OBSERVED_MODEL_PATTERN
RT_EFFORT = {"minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
RT_MODES = {"default", "bypassPermissions", "acceptEdits", "plan", "dontAsk"}
RT_KINDS = ("claude", "codex", "opencode")
RT_FIELDS = ("kind", "model", "effort", "account", "permissionMode")
INPUT_KEY_NAME = "probe-input.key"  # the input pass's hash key, in the install's own secrets folder (the coordinator, 6/12)
INPUT_KEY_MODE = 0o400
AGENT = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}")
SECRET = re.compile(
    r"(ch[lphs]_[A-Za-z0-9_-]{8,}|lin_api_\S+|gh[po]_\S+|github[_]pat_\S+|glpat-\S+|sk-[A-Za-z0-9_-]{16,}"
    r"|xox[abprs]-\S+|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]*)*|Bearer\s+\S+"
    r"|(?:password|passwd|secret|token|api[_-]?key)\s*[=:]\s*\S+)",
    re.IGNORECASE,
)
# whole ANSI sequences first (CSI, OSC, two-byte escapes), then any control character left over
ANSI = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[@-Z\\-_]")
CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")


def clean(text: Any, limit: int) -> str:
    text = SECRET.sub("[redacted]", CTRL.sub(" ", ANSI.sub("", str(text)))).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def ident(value: Any) -> str | None:
    return value if isinstance(value, str) and IDENT.fullmatch(value) else None


def reduce_agent(raw: Any) -> dict[str, Any] | None:
    """One `agent list` entry as one snapshot agent, or None when it has no usable name or pane."""
    if not isinstance(raw, dict):
        return None
    pane = ident(raw.get("pane_id"))
    name = ident(raw.get("name")) or pane
    if name is None:
        return None
    status = raw.get("agent_status")
    tokens = raw.get("tokens")
    candidates = [
        tokens.get("context") if isinstance(tokens, dict) else None,
        raw.get("terminal_title_stripped"),
        raw.get("terminal_title"),
    ]
    context = next((c for c in candidates if isinstance(c, str) and clean(c, CONTEXT_MAX)), None)
    return {
        "name": name,
        "status": status if status in STATUSES else "unknown",
        "paneId": pane,
        "workspaceId": ident(raw.get("workspace_id")),
        "contextLine": clean(context, CONTEXT_MAX) if context is not None else None,
    }


def build_snapshot(read: list[tuple[str, list[Any]]], now: datetime | None = None) -> dict[str, Any]:
    """The snapshot body from what was read: (session name, `agent list` entries) per session. The first of a repeated session name or agent name wins."""
    sessions: list[dict[str, Any]] = []
    seen_sessions: set[str] = set()
    for name, entries in read[:MAX_SESSIONS]:
        if name in seen_sessions or SESSION.fullmatch(name) is None:
            continue
        seen_sessions.add(name)
        agents: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in entries:
            agent = reduce_agent(entry)
            if agent is None or agent["name"] in seen or len(agents) >= MAX_AGENTS:
                continue
            seen.add(agent["name"])
            agents.append(agent)
        sessions.append({"name": name, "agents": agents})
    ts = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"v": 1, "ts": ts, "sessions": sessions}


def load_client() -> ModuleType:
    if "crewhub_client" in sys.modules:  # loaded already (a test's fakes live in that one)
        return sys.modules["crewhub_client"]
    path = str(Path(__file__).resolve().parent.parent / "clients" / "crewhub.py")  # CL-610.8: always this checkout's, never a file named by the environment
    spec = importlib.util.spec_from_file_location("crewhub_client", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"team-probe: cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["crewhub_client"] = module
    spec.loader.exec_module(module)
    return module


def session_names(client: ModuleType, left: Callable[[], float]) -> list[str]:
    """CHL_TEAM_SESSIONS, else the running sessions herdr lists, else `default`. At most MAX_SESSIONS (the server's limit), cut BEFORE any session is queried."""
    given = os.environ.get("CHL_TEAM_SESSIONS", "").split()
    if given:
        return given[:MAX_SESSIONS]
    try:
        rows = client.herdr_session_rows(timeout=min(HERDR_CALL_S, left()), max_bytes=HERDR_MAX_BYTES)
    except client.Answer:
        return ["default"]
    running = [str(r["name"]) for r in rows if r.get("running")]
    return (running or ["default"])[:MAX_SESSIONS]


def env_int(name: str, default: int, low: int, high: int) -> int | None:
    """A whole-number setting from the environment; None when it is set but not a number in [low, high] (a bad setting skips the pass, as sh:237-238)."""
    raw = os.environ.get(name, "")
    if raw == "":
        return default
    if not raw.isdigit() or not low <= int(raw) <= high:
        return None
    return int(raw)


def input_lanes(snapshot: dict[str, Any], batch: int, slot: int) -> list[dict[str, str]]:
    """The lanes this pass reads (sh:247-259): the idle/done agents of the snapshot with a pane, sorted by (session, name, pane, status); lane i is read when
    i mod k == slot mod k, k = ceil(lanes / batch). Stateless: the slice turns with the clock."""
    lanes = sorted(
        (session["name"], agent["name"], agent["paneId"], agent["status"])
        for session in snapshot["sessions"]
        for agent in session["agents"]
        if agent["status"] in ("idle", "done") and agent.get("paneId") and IDENT.fullmatch(agent["name"])
    )
    k = max(1, -(-len(lanes) // batch))
    return [dict(zip(("session", "name", "pane", "status"), lane, strict=True)) for i, lane in enumerate(lanes) if i % k == slot % k]


class OutOfTime(BaseException):  # noqa: N818 - a stop, like KeyboardInterrupt
    """The run's deadline came during an API call (`api_call`). A BaseException, so no `except Exception` on the client's road can swallow it."""


def _out_of_time(_signum: int, _frame: Any) -> None:
    raise OutOfTime


def api_call(api: Any, method: str, path: str, body: Any, until: float, cap: int | None = None) -> Any:
    """ONE API call of this run that cannot outlive `until` (a `time.monotonic()` moment, the run's deadline or a pass's), whatever the API does (CL-781, Sol r1):
    (1) the client's own wait for a missing or refusing socket (CL-205, up to 20 s on its own) ends at `until`: `Api._wait_until`, the client's CL-601 knob for exactly this
    (same clock: the client's `_now` is `time.monotonic`); (2) the socket timeout is at most the time left; (3) ONE `ITIMER_REAL` alarm at `until` stops anything still
    blocking (a connect, a send, a response read that each stay under the socket timeout): `OutOfTime`. Under API_MIN_S left, the call is not made: `OutOfTime`.
    With `cap` (a GET only), the answer is NOT parsed: at most `cap + 1` raw bytes of it are read through the client's `get_stream` (a 4xx/5xx still raises the
    client's error) and returned, so the caller can refuse an answer over `cap` as the bash probe does (Sol r1 on #1708: `Api.request` takes up to 8 MiB).
    The client's `Api` and its other callers are unchanged."""
    left = until - time.monotonic()
    if left < API_MIN_S:
        raise OutOfTime
    wait_until = getattr(api, "_wait_until", None)
    api._wait_until = until
    previous = signal.signal(signal.SIGALRM, _out_of_time)
    signal.setitimer(signal.ITIMER_REAL, left)
    try:
        if cap is None:
            return api.request(method, path, body, min(PUT_S, left))
        conn, response = api.get_stream(path, min(PUT_S, left), method)
        try:
            return response.read(cap + 1)
        finally:
            conn.close()
    finally:  # the timer, the handler AND the client's wait deadline are what they were before this call (the coordinator, 6/12)
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        api._wait_until = wait_until


def input_pass(client: ModuleType, api: Any, snapshot: dict[str, Any], left: Callable[[], float]) -> None:
    """The unsent-input pass (sh:232-290). Raises PassFailed with a sentence that holds no screen, no hash key and no session name."""
    batch = env_int("CHL_PROBE_INPUT_BATCH", 12, 1, 200)
    budget = env_int("CHL_PROBE_INPUT_BUDGET_S", 8, 1, 60)
    slot_s = env_int("CHL_PROBE_SLOT_S", 30, 1, 3600)
    if batch is None or budget is None or slot_s is None:
        raise PassFailed("bad input pass settings")
    slot = env_int("CHL_PROBE_SLOT", int(time.time()) // slot_s, 0, 2**62)
    if slot is None:
        raise PassFailed("bad input pass settings")
    end = time.monotonic() + min(float(budget), left())

    def remaining() -> float:
        return min(end - time.monotonic(), left())

    try:
        parser = client.input_module()
    except client.ParserBroken as exc:
        raise PassFailed(f"the input parser is unusable ({exc})") from None
    if parser is None:
        raise PassFailed("no input parser next to the client")
    try:
        key = parser.load_key(Path(client.secrets_dir()) / INPUT_KEY_NAME, INPUT_KEY_MODE)
    except (parser.ProbeKeyError, client.CliError) as exc:
        raise PassFailed(f"the input key cannot be used ({exc})") from None
    rows: list[dict[str, Any]] = []
    read = 0
    for lane in input_lanes(snapshot, batch, slot):
        if remaining() < 0.1:
            print(f"team-probe: input pass out of time after {read} lanes", file=sys.stderr)
            break
        read += 1
        argv = ["--session", lane["session"], "agent", "read", lane["name"], "--source", "visible", "--format", "ansi", "--lines", INPUT_LINES]
        try:
            done = client.run_herdr(argv, min(INPUT_READ_S, remaining()), parser.MAX_READ)
        except (OSError, subprocess.TimeoutExpired):
            continue  # a failed read is no evidence: nothing for this lane
        if done.returncode != 0:
            continue  # a failed call or a flood (more than MAX_READ): nothing for this lane (the bash probe's parser gives no row for an overflow either: length 0)
        # Sol r2 P3: the screen as herdr gave it, U+FFFD included: a valid UTF-8 screen that holds a literal U+FFFD is judged like any other, as in bash. The one difference
        # left: the client decodes with replacement, so a byte that is NOT UTF-8 arrives as U+FFFD and is judged as text here, where the bash parser gives no row (bad_utf8).
        row = parser.lane_report(done.stdout.encode("utf-8"), False, lane, key)
        if row is not None:
            rows.append(row)
    if not rows:
        return  # nothing typed anywhere: nothing to send (sh:279)
    try:
        api_call(api, "PUT", "/api/team/inputs", {"v": 1, "inputs": rows[: parser.MAX_REPORT_LINES]}, time.monotonic() + remaining())
    except OutOfTime:
        raise PassFailed("out of time before the inputs were accepted") from None
    except client.CliError as exc:  # the client's own sentence: never a key, never the body
        raise PassFailed(f"the inputs were not accepted ({exc})") from None


def shaped(value: Any, pattern: re.Pattern[str]) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def conversation(value: Any) -> str | None:
    """A conversation id only when it is a UUID in its own canonical spelling (sh:339-345)."""
    if not isinstance(value, str):
        return None
    try:
        return value if str(uuid.UUID(value)) == value else None
    except ValueError:
        return None


def known_lanes(doc: Any) -> tuple[set[str], set[str]]:
    """The agent ids and their herdr sessions from `GET /api/agents` (sh:310-322): nothing else is kept."""
    names: set[str] = set()
    sessions: set[str] = set()
    for agent in doc["agents"]:
        name = shaped(agent.get("id"), RT_NAME)
        if name is not None:
            names.add(name)
        for raw in (agent.get("herdrSession"), (agent.get("lane") or {}).get("session")):
            session = shaped(raw, RT_SESSION)
            if session is not None:
                sessions.add(session)
    return names, sessions


def runtime_lanes(snapshot: dict[str, Any], names: set[str], sessions: set[str], batch: int, slot: int) -> list[tuple[str, str, str | None]]:
    """The lanes this pass reports (sh:453-467): registered names in known sessions of the snapshot, sorted by (session, name), the same rotating slice as the input pass."""
    lanes = sorted(
        (
            (session["name"], agent["name"], shaped(agent.get("paneId"), RT_PANE))
            for session in snapshot["sessions"]
            if shaped(session["name"], RT_SESSION) and session["name"] in sessions
            for agent in session["agents"]
            if shaped(agent["name"], RT_NAME) and agent["name"] in names
        ),
        key=lambda lane: lane[:2],
    )
    k = max(1, -(-len(lanes) // batch))
    return [lane for i, lane in enumerate(lanes) if i % k == slot % k]


def pick_process(raw: str, pane: str) -> tuple[str, list[str]] | None:
    """The ONE foreground claude, codex or opencode process of the pane's process info (sh:362-373), as (kind, its arguments); None otherwise. Raises ValueError, KeyError,
    TypeError or AttributeError for an answer that is not process info of this pane."""
    info = json.loads(raw)["result"]["process_info"]
    if info.get("pane_id") != pane:
        raise ValueError("another pane")
    candidates = []
    for process in info["foreground_processes"]:
        argv = process.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            continue
        kind = os.path.basename(argv[0])
        if kind in RT_KINDS:
            candidates.append((kind, argv[1:]))
    return candidates[0] if len(candidates) == 1 else None


def observed(kind: str, argv: list[str]) -> dict[str, Any]:
    """The allowlisted values the program's own flags give, each only when it is given exactly once (sh:386-438, line for line)."""
    values: dict[str, list[str]] = {"model": [], "effort": [], "permissionMode": []}
    i = 0
    while i < len(argv):
        flag = argv[i]
        if flag == "--":
            break
        i += 1
        if flag == "--dangerously-skip-permissions" and kind == "claude":
            values["permissionMode"].append("bypassPermissions")
            continue
        key, sep, value = flag.partition("=")
        field = {"--model": "model", "-m": "model"}.get(key)
        if kind == "claude":
            field = {"--effort": "effort", "--permission-mode": "permissionMode"}.get(key, field)
        if kind == "codex" and key in ("-c", "--config"):
            if not sep and i < len(argv):
                value = argv[i]
                i += 1
            if value.startswith("model_reasoning_effort="):
                values["effort"].append(value.split("=", 1)[1].strip("\"'"))
            continue
        if not field:
            ignored = {
                "claude": {"--resume", "-r", "--permission-mode"},
                "codex": {"-a", "--ask-for-approval", "-s", "--sandbox", "-C", "--cd", "--resume"},
                "opencode": {"--session", "-s"},
            }[kind]
            if key in ignored:
                if not sep:
                    i += 1
                continue
            if kind == "codex" and flag == "resume" and i < len(argv):
                i += 1
                continue
            break
        if field:
            if not sep and i < len(argv):
                value = argv[i]
                i += 1
            values[field].append(value)
    out: dict[str, Any] = {"kind": kind, "model": None, "effort": None, "account": None, "permissionMode": None}
    for field, found in values.items():
        if len(found) != 1:
            continue  # duplicate/absent flags are unknown, never guesses from defaults
        value = found[0]
        if field == "model" and RT_MODEL.fullmatch(value):
            out[field] = value
        elif field == "effort" and value in RT_EFFORT:
            out[field] = value
        elif field == "permissionMode" and value in RT_MODES:
            out[field] = value
    return out


def runtime_pass(client: ModuleType, api: Any, snapshot: dict[str, Any], read: list[tuple[str, list[Any]]], left: Callable[[], float]) -> None:
    """The runtime pass (sh:299-481). Raises PassFailed with a sentence that holds no argv, no session name and no body."""
    budget = env_int("CHL_PROBE_RUNTIME_BUDGET_S", 3, 1, 3)
    batch = env_int("CHL_PROBE_RUNTIME_BATCH", 12, 1, 200)
    slot_s = env_int("CHL_PROBE_SLOT_S", 30, 1, 3600)
    if budget is None or batch is None or slot_s is None:
        raise PassFailed("bad runtime pass settings")
    slot = env_int("CHL_PROBE_SLOT", int(time.time()) // slot_s, 0, 2**62)
    if slot is None:
        raise PassFailed("bad runtime pass settings")
    end = time.monotonic() + min(float(budget), left())

    def remaining() -> float:
        return min(end - time.monotonic(), left())

    try:  # the registered names and sessions; without them nothing is guessed (sh:305-306); the answer is capped as in bash (sh:308-313)
        raw = api_call(api, "GET", "/api/agents", None, time.monotonic() + min(1.0, remaining()), cap=ROSTER_MAX_BYTES)
    except OutOfTime:
        raise PassFailed("out of time before the agents were read") from None
    except client.CliError as exc:
        raise PassFailed(f"the agents could not be read ({exc})") from None
    except (OSError, http.client.HTTPException) as exc:
        raise PassFailed(f"the agents could not be read ({type(exc).__name__})") from None
    if len(raw) > ROSTER_MAX_BYTES:
        raise PassFailed(f"the agents answer is over {ROSTER_MAX_BYTES // 1024} KiB")
    try:
        names, sessions = known_lanes(json.loads(raw))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise PassFailed("the agents answer is not a list of agents") from None
    conversations: dict[tuple[Any, Any, Any], str | None] = {}
    for session, entries in read:  # the conversation id from this run's own `agent list` (sh:445-452)
        for entry in entries:
            if isinstance(entry, dict):
                resume = entry.get("agent_session")
                conversations.setdefault((session, entry.get("name"), entry.get("pane_id")), conversation(resume.get("value") if isinstance(resume, dict) else None))
    rows: list[dict[str, Any]] = []
    answered = 0
    until = time.monotonic() + PROCESS_WINDOW_S
    for session, name, pane in runtime_lanes(snapshot, names, sessions, batch, slot):
        result = None
        if pane is not None and time.monotonic() < until and remaining() > 0.1:
            try:
                done = client.run_herdr(["--session", session, "pane", "process-info", "--pane", pane], min(PROCESS_READ_S, remaining()), PROCESS_MAX_BYTES)
                if done.returncode == 0:
                    result = pick_process(done.stdout, pane)
                    answered += 1
            except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError):
                result = None  # no answer for this pane: its row says unknown
        fields = observed(*result) if result else dict.fromkeys(RT_FIELDS)
        rows.append({"session": session, "name": name, "pane": pane, "sessionId": conversations.get((session, name, pane)), **fields})
    if answered == 0:
        return  # no pane answered at all this round (e.g. no process info on this machine): nothing is sent, nothing known is overwritten with unknown
    try:
        api_call(api, "PUT", "/api/team/runtime", {"v": 1, "lanes": rows}, time.monotonic() + remaining())
    except OutOfTime:
        raise PassFailed("out of time before the runtime observations were accepted") from None
    except client.CliError as exc:
        if exc.status == 409:
            return  # no owner who is an enabled admin yet (domain/features.py require_owner_ready): expected, silent (sh:478-479)
        raise PassFailed(f"the runtime observations were not accepted ({exc})") from None


class PassFailed(Exception):
    """A pass after the snapshot failed: one stderr line, the exit status stays the snapshot's."""


def main() -> int:
    agent = os.environ.get("CREWHUB_AGENT", "team-probe")
    if AGENT.fullmatch(agent) is None:
        print("team-probe: bad CREWHUB_AGENT", file=sys.stderr)
        return 2
    client = load_client()
    try:
        client.check_herdr_program()  # CL-651: herdr is judged once, here, by hostpath's rule (as team-probe.sh, lane-watch and postman-watch do), before any call
    except client.CliError as exc:
        print(f"team-probe: {exc}", file=sys.stderr)
        return 2
    start = time.monotonic()
    deadline = start + RUN_S
    reads_end = start + SNAPSHOT_READ_S

    def left() -> float:
        return max(0.1, deadline - time.monotonic())

    def read_left() -> float:
        return max(0.1, reads_end - time.monotonic())

    read: list[tuple[str, list[Any]]] = []
    failed = 0
    for name in session_names(client, read_left):
        if SESSION.fullmatch(name) is None:
            print("team-probe: skipping a session with an odd name", file=sys.stderr)
            continue
        if time.monotonic() >= reads_end:
            print("team-probe: out of time, the rest of the sessions are left for the next pass", file=sys.stderr)
            break
        try:
            read.append((name, client.herdr_agents(name, timeout=min(HERDR_CALL_S, read_left()), max_bytes=HERDR_MAX_BYTES)))
        except client.HerdrDown:
            failed += 1  # CL-439: a session's NAME is the person's own naming: only the count is said, below
    if failed:
        print(f"team-probe: herdr agent list failed for {failed} session(s)", file=sys.stderr)
    if not read:
        print("team-probe: no herdr session answered", file=sys.stderr)
        return 1
    snapshot = build_snapshot(read)
    api = client.Api(agent)
    try:
        api_call(api, "PUT", "/api/team/snapshot", snapshot, deadline)
    except OutOfTime:
        print("team-probe: out of time before the snapshot was accepted", file=sys.stderr)
        return 1
    except client.CliError as exc:  # the client's own sentence: never a key, never the body
        print(f"team-probe: the snapshot was not accepted ({exc})", file=sys.stderr)
        return 1
    # CL-781: the input pass, only after a snapshot the API took (the API counts a lane only when it is in the CURRENT snapshot), never changing the exit status
    if os.environ.get("CHL_PROBE_INPUTS", "1") != "0":
        if deadline - time.monotonic() < MIN_PASS_S:
            print("team-probe: no time left for the input pass (the snapshot was sent)", file=sys.stderr)
        else:
            try:
                input_pass(client, api, snapshot, left)
            except PassFailed as exc:
                print(f"team-probe: the input pass failed: {exc} (the snapshot was sent)", file=sys.stderr)
    # CL-781 B: the runtime pass, after the input pass, with the same rule for the exit status
    if os.environ.get("CHL_PROBE_RUNTIME", "1") != "0":
        if deadline - time.monotonic() < MIN_PASS_S:
            print("team-probe: no time left for the runtime pass (the snapshot was sent)", file=sys.stderr)
        else:
            try:
                runtime_pass(client, api, snapshot, read, left)
            except PassFailed as exc:
                print(f"team-probe: the runtime pass failed: {exc} (the snapshot was sent)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
