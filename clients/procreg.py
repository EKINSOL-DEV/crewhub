"""CL-215 (c): a test run knows the processes its tests start, and ends what is left of them.

Test fixtures start servers (`fake_docker.py --serve <port>` for the install tests, `stubs/srv.py` for the e2e-runner tests) that must not outlive
the test. When a test fails badly or a worker is SIGKILLed they did: the orphans, reparented to the user manager, each still listening on a test port.

How, with the standard library only (this module is imported by the rigs' own scripts, which run in subprocesses with a cleaned environment):
- The process that starts a run (`hostguard.start_run_dir`) writes a MEMBER file, `~/.cache/chl-test-procs/run-<pid>.json` (the real user's cache, like
  `box_ports`): its pid, its start time, and the run's directory.
- A rig that starts a server records it (`record` / `record_self`): the file `<run dir>/procs/<pid>-<start>.json` with the pid, its START TIME and the
  pids of the processes above it. Which run it belongs to is found by walking up the process's own ancestors to the first one that has a member file
  (no environment, no path: a cleaned environment changes nothing).
- The test's own fixtures end the server as before. After each test an autouse fixture ends what that test recorded and left alive, and FAILS the test,
  naming it; at the end of the run the controlling process ends what any worker (also a killed one) recorded and left alive, and the run fails.
- A process is only ever ended by its exact pid AFTER its start time (field 22 of /proc/<pid>/stat) has been compared with the one recorded: a pid
  that was reused by another process is never touched. Never by name, never by pattern.
"""

from __future__ import annotations

import json
import os
import pwd
import signal
import time
from pathlib import Path


def cache_dir() -> Path:
    """The REAL user's `~/.cache/chl-test-procs` (from the password database: the tests' own HOME is private and per test)."""
    base = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".cache" / "chl-test-procs"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    return base


def _stat_fields(pid: int) -> list[str] | None:
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # the command name is in parentheses and may hold spaces and parentheses itself: the fields start after the LAST ")"
    return text[text.rindex(")") + 2 :].split()


def process_start(pid: int) -> int | None:
    """The start time of a process in clock ticks since boot (field 22 of /proc/<pid>/stat); None when there is no such process, or it is a zombie
    (dead, only not yet collected by its parent)."""
    fields = _stat_fields(pid)
    if not fields or len(fields) <= 19 or fields[0] == "Z":
        return None
    return int(fields[19])


def parent_of(pid: int) -> int | None:
    fields = _stat_fields(pid)
    return int(fields[1]) if fields and len(fields) > 1 else None


def ancestors(pid: int | None = None) -> list[int]:
    """The pids above `pid` (default: this process), nearest first, up to the first that is 1 or has none."""
    found: list[int] = []
    current = os.getpid() if pid is None else pid
    for _ in range(64):
        parent = parent_of(current)
        if not parent or parent <= 1 or parent in found:
            break
        found.append(parent)
        current = parent
    return found


# -- the member file of a run ----------------------------------------------------------------------------------------------------------------------


def _prune_members() -> None:
    """Member files of runs that are over (their process is gone, or its pid was reused: the start time differs) are removed, by their exact
    names. A run that was stopped with SIGTERM or killed leaves its file: this keeps the directory from filling up."""
    directory = cache_dir()
    for name in os.listdir(directory):
        stem, _, suffix = name.rpartition(".")
        if not (name.startswith("run-") and suffix == "json" and stem[4:].isdigit()):
            continue
        try:
            member = json.loads((directory / name).read_text())
        except (OSError, ValueError):
            continue
        if isinstance(member, dict) and member.get("start") != process_start(int(stem[4:])):
            try:
                (directory / name).unlink()
            except OSError:
                pass


def join_run(run_dir: Path) -> None:
    """The process that starts a run says so (atomically: a temp name, then a rename)."""
    _prune_members()
    pid = os.getpid()
    start = process_start(pid)
    if start is None:
        return
    target = cache_dir() / f"run-{pid}.json"
    temp = cache_dir() / f".run-{pid}.{os.urandom(4).hex()}.tmp"
    temp.write_text(json.dumps({"pid": pid, "start": start, "run": str(run_dir)}))
    os.replace(temp, target)


def leave_run() -> None:
    """Remove this process's own member file (by its exact name)."""
    try:
        (cache_dir() / f"run-{os.getpid()}.json").unlink()
    except OSError:
        pass


def procs_dir_above(pid: int | None = None) -> Path | None:
    """`<run dir>/procs` of the run whose member process is the nearest ancestor of `pid` (default: this process), or None."""
    me = os.getpid() if pid is None else pid
    for above in [me, *ancestors(me)]:
        try:
            member = json.loads((cache_dir() / f"run-{above}.json").read_text())
        except (OSError, ValueError):
            continue
        if isinstance(member, dict) and member.get("start") == process_start(above) and isinstance(member.get("run"), str):
            directory = Path(member["run"]) / "procs"
            return directory if directory.is_dir() else None
    return None


# -- records ---------------------------------------------------------------------------------------------------------------------------------------


def record(pid: int, label: str, directory: Path | None = None, *, above: int | None = None) -> bool:
    """Record a process that a rig started, with its start time. `directory` defaults to the procs directory of the run above `above` (default: this
    process). False when there is no run (the rig is used outside a test run): nothing is recorded and nothing is reaped."""
    target = directory or procs_dir_above(above)
    start = process_start(pid)
    if target is None or start is None:
        return False
    body = json.dumps({"pid": pid, "start": start, "label": label[:60], "above": [os.getpid(), *ancestors(os.getpid())], "at": time.time()})
    path = target / f"{pid}-{start}.json"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except FileExistsError:
        return True
    except OSError:
        return False
    try:
        os.write(fd, body.encode())
    finally:
        os.close(fd)
    return True


def record_self(label: str) -> bool:
    return record(os.getpid(), label)


def records(directory: Path) -> list[dict]:
    """Every record of a run, oldest first (the files are read by the names the run itself wrote: `<pid>-<start>.json`)."""
    found: list[dict] = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return found
    for name in names:
        stem, _, suffix = name.rpartition(".")
        if suffix != "json" or "-" not in stem or not all(part.isdigit() for part in stem.split("-")):
            continue
        try:
            item = json.loads((directory / name).read_text())
        except (OSError, ValueError):
            continue
        if isinstance(item, dict) and isinstance(item.get("pid"), int) and isinstance(item.get("start"), int):
            found.append(item)
    return sorted(found, key=lambda item: float(item.get("at", 0)))


def alive(item: dict) -> bool:
    """The recorded process is still there: the pid exists AND its start time is the recorded one (a reused pid is another process)."""
    return process_start(item["pid"]) == item["start"]


def end(item: dict, *, wait_s: float = 3.0) -> bool:
    """End a recorded process: SIGTERM, a wait, then SIGKILL, each time only after its start time was compared again. True when it is gone."""
    for sig, patience in ((signal.SIGTERM, wait_s), (signal.SIGKILL, 2.0)):
        if not alive(item):
            return True
        try:
            os.kill(item["pid"], sig)
        except ProcessLookupError:
            return True
        except OSError:
            return not alive(item)
        deadline = time.monotonic() + patience
        while time.monotonic() < deadline:
            if not alive(item):
                return True
            time.sleep(0.02)
    return not alive(item)


def wait_gone(item: dict, wait_s: float = 2.0) -> bool:
    """Give a process that was just signalled (by a fixture's own finalizer) a moment to be gone: a SIGKILL is delivered asynchronously. True when it
    is gone by then."""
    deadline = time.monotonic() + wait_s
    while alive(item):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)
    return True
