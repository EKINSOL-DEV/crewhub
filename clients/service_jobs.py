"""CL-536 slice 6 (design note 6a, `GET /api/desktop/jobs`): the state of the three background jobs of a SERVICE install, in the words the status page reads.

The server reads `XS/run/jobs-status.json` (`CHL_JOBS_STATUS_FILE`) and turns it into fixed words (`domain/desktop_jobs.py`: a name of three, a state of seven, a
reason from a short list, no pid, no path, no log line). Under systemd the jobs are their own units, so THIS module, run by the LAUNCHER (the process that
already sits beside the API and has the user manager's environment), asks `systemctl --user show` for each unit every few seconds and writes the file in the
same grammar the desktop app's supervisor writes: `{"<job>": {"state", "word", "since", "restarts", "last_exit"}}`, 0600, replaced by one rename. A state that
cannot be told is `stopped`; a systemctl that does not answer leaves the last file as it is. Standard library only; every call goes through `run`, which a test
replaces.
"""

from __future__ import annotations

import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

SYSTEMCTL = ("/usr/bin/systemctl", "/bin/systemctl")
LAUNCHCTL = "/bin/launchctl"  # macOS (CL-536 slice 7): the same three jobs are launchd agents `dev.crewhub.<job>[.<lab suffix>]`; `launchctl print` is read into the same properties systemd reports
MAC_LABELS = {"crewhub-host-watch.service": "dev.crewhub.host-watch", "crewhub-postman-watch.service": "dev.crewhub.postman-watch", "crewhub-team-probe.service": "dev.crewhub.team-probe"}
JOBS = (
    ("host-watch", "crewhub-host-watch.service", False),
    ("postman-watch", "crewhub-postman-watch.service", False),
    ("team-probe", "crewhub-team-probe.service", True),  # a oneshot started by its timer: between runs it is `finished`, not `stopped`
)
PROPERTIES = ("ActiveState", "SubState", "Result", "NRestarts", "ExecMainStatus")
KEY_REFUSED = 3  # the exit code the jobs use for "my key is not accepted / not enrolled" (the units' RestartPreventExitStatus)
INTERVAL_S = 10.0


def _systemctl() -> str | None:
    for path in SYSTEMCTL:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


PLIST_MARK = "crewhub-service:"  # the line every plist of this install carries in its comment (`service_cmd.Names.ours`)


def own_plist(printed: str, plist: Path) -> bool:
    """CL-536 slice 7 (outside review r1/r2), THE one check: the plist path `launchctl print` reports for a loaded agent is this install's own marked plist `plist`. Both paths are compared after `realpath` (a lab HOME under
    `/tmp` is `/private/tmp` to launchd), and the file there must be an XML plist that carries the mark. A missing `path` line, another file or an unreadable one is False (fail closed). `service_cmd` uses this
    same function before every kickstart and bootout; the jobs' status reader uses it before it believes a loaded agent."""
    found = re.search(r"^\s*path = (.+?)\s*$", printed, re.M)
    if found is None:
        return False
    try:
        if os.path.realpath(found.group(1)) != os.path.realpath(plist):
            return False
        text = plist.read_text()
    except OSError:
        return False
    return text.lstrip().startswith("<?xml") and PLIST_MARK in text[:1500]


def _show_launchd(run: Callable[..., subprocess.CompletedProcess[str]], unit: str) -> dict[str, str] | None:
    """The job's properties on macOS, in systemd's words: not loaded = inactive; running = active; loaded and not running after a failing exit = a restart is coming (`activating`/`auto-restart`), or, for the exit
    the jobs use for "my key is not accepted", failed with that status; after a clean exit = inactive. A launchctl that does not answer is None (the last file stays)."""
    if not os.path.isfile(LAUNCHCTL):
        return None
    suffix = os.environ.get("CREWHUB_LAB_SUFFIX", "")
    label = MAC_LABELS[unit] + (f".{suffix}" if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,23}", suffix) else "")
    done = run([LAUNCHCTL, "print", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True, timeout=20, check=False)
    if done.returncode != 0:
        return {"ActiveState": "inactive", "SubState": "dead", "Result": "success", "NRestarts": "0", "ExecMainStatus": "0"}  # not loaded (launchctl answered): stopped
    if not own_plist(done.stdout, Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"):
        return {"ActiveState": "inactive", "SubState": "dead", "Result": "success", "NRestarts": "0", "ExecMainStatus": "0"}  # a loaded agent of that label that is not this install's own plist is not this install's job: stopped
    return launchd_values(done.stdout)


def launchd_values(text: str) -> dict[str, str]:
    """The properties of a LOADED agent from what `launchctl print` printed, in systemd's words (the part of `_show_launchd` that `crewhub service status` shares: one reading, not two). `Runs`, `EverExited` and
    `PrintedState` are launchd's own facts, which systemd has under other names; `job_entry` ignores them. `PrintedState` is the state word launchd PRINTED when it is one this code knows (`running`, `not running`,
    `waiting`), else empty: `ActiveState` below falls back to `inactive` when no state line is there (the launcher's reading, which stays), so only `PrintedState` is evidence that launchd said "not running"."""
    running = bool(re.search(r"^\s*state = running\s*$", text, re.M))
    last = re.search(r"^\s*last exit (?:code|status) = (\d+)", text, re.M)
    runs = re.search(r"^\s*runs = (\d+)", text, re.M)
    printed = re.search(r"^\s*state = (running|not running|waiting)\s*$", text, re.M)
    code = int(last.group(1)) if last else 0
    values = {"NRestarts": str(max(0, int(runs.group(1)) - 1) if runs else 0), "ExecMainStatus": str(code), "Result": "success" if code == 0 else "exit-code", "Runs": runs.group(1) if runs else "", "EverExited": "yes" if last else "no", "PrintedState": printed.group(1) if printed else ""}
    if running:
        values.update(ActiveState="active", SubState="running")
    elif code == KEY_REFUSED:
        values.update(ActiveState="failed", SubState="failed")
    elif code != 0:
        values.update(ActiveState="activating", SubState="auto-restart")
    else:
        values.update(ActiveState="inactive", SubState="dead")
    return values


def _show(run: Callable[..., subprocess.CompletedProcess[str]], unit: str) -> dict[str, str] | None:
    if sys.platform == "darwin":
        return _show_launchd(run, unit)
    tool = _systemctl()
    if tool is None:
        return None
    done = run([tool, "--user", "show", unit, "-p", ",".join(PROPERTIES)], capture_output=True, text=True, timeout=20, check=False)
    if done.returncode != 0:
        return None
    values = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
    return values if "ActiveState" in values else None


def _int(value: str | None) -> int:
    try:
        return max(0, int(value or "0"))
    except ValueError:
        return 0


def job_entry(values: dict[str, str], oneshot: bool) -> dict[str, object]:
    """One job's entry from the properties systemd reports. The sentences are the ones `desktop_jobs` maps onto reason codes."""
    active, sub, status = values.get("ActiveState", ""), values.get("SubState", ""), _int(values.get("ExecMainStatus"))
    restarts = _int(values.get("NRestarts"))
    entry: dict[str, object] = {"restarts": restarts}
    if active == "active" and not oneshot:
        entry.update(state="running")
    elif active == "activating" and sub == "auto-restart":
        entry.update(state="backoff", word="failed: restart in 10 s")
    elif active == "activating" or (active == "active" and oneshot):
        entry.update(state="running")
    elif active == "failed" and status == KEY_REFUSED:
        entry.update(state="needs attention", word="its key is not accepted")
    elif active == "failed":
        entry.update(state="stopped", word="ended by itself", last_exit=status if 0 <= status <= 255 else None)
    elif oneshot and values.get("Result") == "success":
        entry.update(state="finished")
    else:
        entry.update(state="stopped", word="stopped")
    return entry


def snapshot(run: Callable[..., subprocess.CompletedProcess[str]]) -> dict[str, dict[str, object]] | None:
    out: dict[str, dict[str, object]] = {}
    for name, unit, oneshot in JOBS:
        values = _show(run, unit)
        if values is None:
            return None  # systemctl did not answer: the last file stays
        out[name] = job_entry(values, oneshot)
    return out


def write_status(path: Path, data: dict[str, dict[str, object]]) -> None:
    """0600, one temporary name made exclusively beside it, one rename."""
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, json.dumps(data).encode())
    finally:
        os.close(fd)
    os.replace(temp, path)


class Reporter(threading.Thread):
    """The launcher's helper: a daemon thread that refreshes the file every `INTERVAL_S` until `stop` is set."""

    def __init__(self, path: Path, runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> None:
        super().__init__(name="jobs-status", daemon=True)
        self.path, self.runner = path, runner
        self.stop_event = threading.Event()

    def once(self) -> bool:
        try:
            data = snapshot(self.runner)
            if data is not None:
                write_status(self.path, data)
            return data is not None
        except (OSError, subprocess.SubprocessError, ValueError):
            return False

    def run(self) -> None:
        while not self.stop_event.is_set():
            self.once()
            self.stop_event.wait(INTERVAL_S)


# ----------------------------------------------------------------------------------------------------------------------------------- macOS: a job behind the scrubber
KEY_WAIT_S = 95.0  # match service_cmd.startup_wait_s on macOS, including the port wait


def _watcher(command: list[str]) -> str | None:
    """CL-843: the three launchd watchers, recognised only by their WHOLE argument list as the installed plists write it
    (`infra/service/launchd/dev.crewhub.{host,postman,lane}-watch.plist`), below the install folder this launcher runs from
    (`XD/bin/service_jobs.py`, the same `@XD@` the plist names). Any other command, a manual run with an extra option or a
    watcher of another install, starts at once, as before."""
    if sys.platform != "darwin":
        return None
    xd = Path(__file__).parent.parent
    if not xd.is_absolute():
        return None
    current = f"{xd}/current"
    python = f"{current}/.venv/bin/python"
    shapes = {
        "host-watch": [python, "-B", f"{current}/clients/crewhub.py", "host", "watch"],
        "postman-watch": [python, "-B", f"{current}/scripts/postman-watch"],
        "lane-watch": [python, "-I", "-B", f"{current}/scripts/lane-watch"],
    }
    for name, shape in shapes.items():
        if command == shape:
            return name
    return None


def _lane_key_ready() -> bool:
    """Lane registration is independent of keys-ready. Check metadata only, never open a key."""
    folder = Path(os.environ.get("CREWHUB_SECRETS_DIR", ""))
    if not folder.is_absolute():
        return False
    try:
        key = (folder / "agent-lane-watch.key").lstat()
        if not (stat.S_ISREG(key.st_mode) and key.st_uid == os.getuid() and stat.S_IMODE(key.st_mode) == 0o400 and key.st_nlink == 1):
            return False
        # Provisioning writes the file before registering the digest with the API.
        try:
            (folder / ".pending-agent-lane-watch").lstat()
        except FileNotFoundError:
            return True
    except OSError:
        return False
    return False


LANE_CONFIRM = "the service to confirm the lane watcher key"
LANE_AGENT = "lane-watch"  # the lane plist's CREWHUB_AGENT, pinned here: the check never takes the agent from the environment
# CL-843 (review r2): the read the lane key is presented with. lane-watch is a probe key that reads only its three
# `/api/lane-watch` routes (`lane_watch_read.py` ACCESS); `/api/auth/me` is refused to it (403).
LANE_CHECK_PATH = "/api/lane-watch/state"
# CL-843 (review r1, r2): the gaps between two live checks of the lane key. The API paces only INVALID keys, in one limit for
# all of them (20 a minute, then refused for 60 s; a valid key is never refused by it: `auth/deps.py`). A rejected key is
# presented at most seven times in one 95 s wait (at 0, 2, 6, 14, 30, 62 and 94 s): this launcher adds few failures to that
# shared count, while every other launcher, and every other caller with a wrong key, still counts too.
LIVE_KEY_GAPS = (2.0, 4.0, 8.0, 16.0, 32.0)


def _release_client() -> Any:
    """The active release's own client module (`XD/current/clients/crewhub.py`), the code lane-watch itself sends its key with."""
    clients = str(Path(__file__).resolve().parent.parent / "current" / "clients")
    if clients not in sys.path:
        sys.path.insert(0, clients)
    import crewhub  # noqa: PLC0415 - the release's client, loaded only for the lane watcher's start

    return crewhub


def _lane_key_live(deadline: float) -> bool:
    """CL-843 (review r1, r2): the key in the lane watcher's key file is a key the service has registered NOW, checked at the
    moment of use: one `GET /api/lane-watch/state` with that file, through the release's client (the code and the connection
    lane-watch itself uses a moment later), to the API that answers now. No marker file can go stale: a key revoked or
    replaced, a key file restored from an older install, or an API restarted since an earlier check is judged on this request.

    What the answer proves: 401 is not confirmed (an unknown, revoked or replaced key), and so is every answer but the two
    below (a disabled agent's 403 `agent_disabled`, the limiter's 429, a server error, no answer). 200, or 403 `forbidden`
    from the route itself, is a live registered key: the route answers 200 to an operator, a lead and lane-watch with a host
    label, and 403 `forbidden` to lane-watch BEFORE its first batch binds that label (`lane_reads.scope_of`), to any other
    agent and to another probe key. So this does NOT prove that the key is lane-watch's own. The gap, kept on purpose (the
    threat is an honest mistake, and the file is written only by provisioning, 0400): another agent's VALID key inside
    lane-watch's key file starts the watcher; its first write is then refused (`PUT /api/lane-watch/observations` takes only
    the lane-watch key: `routers/lane_watch.py`, held at boot by `api/security.py` assert_lane_watch_write) and it exits 3, as
    before this check existed. The key is never printed."""
    budget = deadline - time.monotonic()
    if budget <= 0:
        return False
    try:
        client = _release_client()
        api = client.Api(LANE_AGENT, labelled=False, wait_for_socket=False)
        api.request("GET", LANE_CHECK_PATH, timeout=min(2.0, budget))
    except Exception as exc:  # noqa: BLE001 - a missing client, a refused key file, a refusal or a lost connection
        status = getattr(exc, "status", None)
        return status == 403 and str(exc).split(":", 1)[0] == "forbidden"
    return True


def _waiting_for(watcher: str, deadline: float, live_due: bool = True) -> str | None:
    """Return a fixed, path-free reason while provisioning or a restart is in progress. `deadline`: the monotonic end
    of the wait, the probes' cap. `live_due`: the lane key's live check may be made now (`LIVE_KEY_GAPS`)."""
    path = Path(os.environ.get("CREWHUB_SOCKET", ""))
    if not path.is_absolute() or not path.name:
        return "the service socket"
    try:
        endpoint = path.lstat()
        if not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_uid != os.getuid():
            return "the service socket"
    except OSError:
        return "the service socket"
    try:
        marker = path.with_name("keys-ready").lstat()
        if not stat.S_ISREG(marker.st_mode) or marker.st_uid != os.getuid():
            return "the service keys"
    except OSError:
        return "the service keys"
    if watcher == "lane-watch" and not _lane_key_ready():
        return "the lane watcher key"
    # A crash can leave both the old socket and marker behind. Send no data.
    budget = deadline - time.monotonic()  # read right before the probe: the checks above take time too
    if budget <= 0:
        return "the service socket"  # no time left to prove it: the caller ends the wait
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(min(0.2, budget))
            probe.connect(os.fspath(path))
    except OSError:
        return "the service socket"
    if watcher == "lane-watch" and not (live_due and _lane_key_live(deadline)):
        return LANE_CONFIRM  # the last check, right before the start: the key is judged by the API that answers now
    return None


def _wait_for_keys(watcher: str, stopped: Callable[[], int]) -> int:
    deadline = time.monotonic() + KEY_WAIT_S
    announced = False
    missing = "the service"
    gaps = iter(LIVE_KEY_GAPS)
    live_at = 0.0  # when the lane key's next live check may be made
    while not stopped():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        live_due = time.monotonic() >= live_at
        reason = _waiting_for(watcher, deadline, live_due)
        if reason == LANE_CONFIRM and live_due:  # the key was presented and not confirmed: wait longer before the next try
            live_at = time.monotonic() + next(gaps, LIVE_KEY_GAPS[-1])
        if reason is not None:
            missing = reason  # the latest reason, also when this probe ended past the deadline
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if reason is None:
            return 0
        if not announced:
            print(f"{watcher}: waiting for {missing}.", file=sys.stderr, flush=True)
            announced = True
        time.sleep(min(0.25, remaining))
    if stopped():
        return 128 + stopped()
    print(f"{watcher}: timed out waiting for {missing}.", file=sys.stderr, flush=True)
    return 1  # retryable like crewhub-wait-ready. Exit 3 would report a rejected key.


def scrub_run(command: list[str]) -> int:
    """CL-536 slice 7 (outside review r1): `service_jobs.py scrub-run -- <command>`: the macOS launch agents of the three jobs run through this, so their stdout and stderr (a RESULT line holds a folder) pass the SAME log
    scrubber as the service's before they are written to the agent's log file. The scrubber is the ACTIVE release's own (`XD/current/services/api/src`, `XD` = the folder above this file's). A scrubber that cannot be
    loaded or started means the job is NOT run (exit 6): nothing reaches the log unscrubbed. A SIGTERM or SIGINT is passed on; the exit code is the job's."""
    import signal

    xd = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(xd / "current" / "services" / "api" / "src"))
    try:
        from crewhub_loops import logscrub
    except Exception as exc:  # noqa: BLE001 - never run a job unscrubbed. Of the error only its kind: its text can hold a path
        print(f"crewhub: the log scrubber of the active release cannot be loaded ({type(exc).__name__}), so the job was not started", file=sys.stderr, flush=True)
        return 6
    if not command:
        return 2
    child: subprocess.Popen[bytes] | None = None
    stopped = 0
    delivered = False

    def forward(signum: int, _frame: object) -> None:
        nonlocal stopped, delivered
        stopped = signum
        if child is not None and child.poll() is None:
            delivered = True
            child.send_signal(signum)

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    watcher = _watcher(command)
    if watcher:
        result = _wait_for_keys(watcher, lambda: stopped)
        if result:
            return result
    env = {**os.environ, "CHL_LANE_SERVICE_START": "1"} if watcher == "lane-watch" else None
    if stopped:
        return 128 + stopped
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, close_fds=True, env=env)  # noqa: S603 - an argv list from the plist, no shell
    if stopped and not delivered:  # termination arrived while Popen was starting the child, before it could be passed on
        forward(stopped, None)
    assert child.stdout is not None and child.stderr is not None
    try:
        pumps = logscrub.pump(os.dup(child.stdout.fileno()), os.dup(1)) + logscrub.pump(os.dup(child.stderr.fileno()), os.dup(2))  # the pumps close their own copies; the pipes close with the process objects
    except Exception:  # noqa: BLE001 - never run unscrubbed: stop the job
        child.kill()
        child.wait()
        print("crewhub: the log scrubber could not be started, so the job was stopped", file=sys.stderr, flush=True)
        return 6
    code = child.wait()
    for thread in pumps:
        thread.join(timeout=5)
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    args = sys.argv[1:]
    sys.exit(scrub_run(args[2:]) if args[:2] == ["scrub-run", "--"] else 2)
