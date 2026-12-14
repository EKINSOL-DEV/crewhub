#!/usr/bin/env python3
"""The REAL-PROCESS proof of the background-job supervisor (CL-297 S7). Prints `SUPERVISOR PROOF: YES|NO ...` as its last line.

FAIL CLOSED (the coordinator's rule): the proof says YES only when EVERY case really ran. The script counts the cases it expects, runs each, and prints YES only when
the number that PASSED equals the number expected and nothing unexpected happened (also not in the script itself). A case that cannot run (a child that died,
a missing file, a timeout) FAILS; nothing is skipped. Each case that starts a process checks BOTH the exit code of what it started AND the expected line or
state; a child that dies at once never counts as "stopped as asked".

It starts ONLY its own short-lived children (small `/bin/sh -c ...` programs it writes itself, each in its own session, all stopped by the supervisor under
test by their saved pid/group, a Python child for the supervisor itself) and a throwaway data folder under `--work`. It touches no key, no network, no herdr,
no launchd, nothing under the home. It is NOT part of `scripts/check.sh` (the test set runs the same rules with fakes, in memory:
services/api/tests/test_desktop_sidecar.py). The Mac lab runs it from m7-jobs.sh.

Cases (real children; the real 5 s grace is shortened to 0.4 s):
  1. kill rule: a leader that exits at once; a leader that leaves on TERM while a helper ignores it (the helper gets the whole grace, then KILL); a normal exit
     with a surviving helper; no signal is ever sent to a group whose leader was already reaped.
  2. restarts and the crash limit: backoff, five failures stop a job, exit 3 is not restarted, a failed spawn and an exit 0 are failures, rounds.
  3. five real kills, each of the NEW process after it came back: the job is `stopped` after the fifth, with four restarts (the lab's kill loop; the product).
  4. a second supervisor process is refused by jobs.lock (exit 3, the stale status file untouched), and once the lock is free a supervisor with a named parent
     runs, then stops when that parent is killed: exit 0 and "all jobs stopped" in its log.
  5. a new supervisor started while an old one still holds the lock WAITS, starts when the lock is free and stops with its parent (exit 0).
  6. a supervisor started WITHOUT --parent-pid stops when its real parent goes: alive and "supervisor started" first, then, after the parent is killed, gone
     with "all jobs stopped" in its log.
"""

import argparse
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SIDECAR = Path(__file__).resolve().parents[1] / "sidecar"
sys.path.insert(0, str(SIDECAR))
import supervisor as sup  # noqa: E402


def gone(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    return False


class Watching(sup.RealOps):
    """The real calls, recording every signal with whether that job's leader had been reaped at that moment."""

    def __init__(self, jobs):
        self.jobs = jobs
        self.calls = []

    def killpg(self, pgid, sig):
        self.calls.append((time.monotonic(), pgid, sig, {j.pgid: j.reaped for j in self.jobs}))
        super().killpg(pgid, sig)


def job(name, script, **kw):
    return sup.Job(name, ["/bin/sh", "-c", script], {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}, lambda: True, **kw)


def case_kill_rule(work: Path) -> str | None:
    quick = job("host-watch", "exit 0")
    helper = job("postman-watch", '(trap "" TERM; sleep 30) & trap "exit 0" TERM; wait')
    leaver = job("team-probe", "sleep 30 & exit 0", rounds=True)
    jobs = [quick, helper, leaver]
    ops = Watching(jobs)
    runner = sup.Supervisor(work / "kill", jobs, home=work, grace=0.4, crash_limit=50, ops=ops)
    t0 = time.monotonic()
    runner.step()
    time.sleep(0.2)
    pgids = {j.name: j.pgid for j in jobs}
    if not all(j.pgid for j in jobs) or quick.proc.returncode is not None:
        return "a leader was reaped by being looked at"
    for _ in range(40):
        runner.step()
        time.sleep(0.02)
    if quick.last_exit != 0 or leaver.last_exit != 0:
        return "the quick or the leaving job was not settled"
    if not gone(pgids["team-probe"]):
        return "the helper of a normal exit survived"
    runner.stop_all()
    if not gone(pgids["postman-watch"]) or time.monotonic() - t0 < 0.4:
        return "the stubborn helper was not killed after its grace"
    term = next(c for c in ops.calls if c[1] == pgids["postman-watch"] and c[2] == signal.SIGTERM)
    kill = next(c for c in ops.calls if c[1] == pgids["postman-watch"] and c[2] == signal.SIGKILL)
    if kill[0] - term[0] < 0.35:
        return "the helper did not get its whole grace"
    for _when, pgid, sig, reaped in ops.calls:
        if sig != 0 and reaped.get(pgid):
            return "a signal went to a group whose leader was already reaped"
    if not all(j.reaped and j.pgid == 0 and j.proc is None for j in jobs):
        return "a leader was left unreaped"
    return None


def case_restarts(work: Path) -> str | None:
    crashing = job("host-watch", "exit 1", delay=0.01)
    refused = job("postman-watch", "exit 3")
    probe = job("team-probe", "exit 1", rounds=True, interval=0.01, delay=0.01)
    unborn = sup.Job("host-watch", ["/nonexistent/program"], {"PATH": "/usr/bin:/bin"}, lambda: True, delay=0.01)
    ended = job("host-watch", "exit 0", delay=0.01)
    jobs = [crashing, refused, probe, unborn, ended]
    runner = sup.Supervisor(work / "restart", jobs, home=work, backoff_cap=0.04, crash_limit=5, crash_window=60.0, grace=0.5)
    runner.run(until=lambda: all(j.state in ("stopped", "needs attention") for j in jobs), pause=0.005)
    if not (crashing.state == "stopped" and crashing.restarts == 4):
        return f"a crashing watcher: {crashing.state}, {crashing.restarts} restarts"
    if not (refused.state == "needs attention" and refused.restarts == 0):
        return "exit 3 was restarted"
    if probe.state != "stopped":
        return "a failing team probe was not stopped"
    if not (unborn.state == "stopped" and ended.state == "stopped"):
        return "a failed spawn or an exit 0 escaped the accounting"
    return None


# the supervisor as its own process: the code is a FIXED string and every path is an ARGUMENT (nothing is quoted into a shell, nothing can be misquoted)
SUPERVISOR_CODE = (
    "import sys, pathlib; sys.path.insert(0, sys.argv[1]); import supervisor; "
    "sys.exit(supervisor.serve_supervisor(pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]), 18091, int(sys.argv[4]), home=pathlib.Path(sys.argv[5]), lock_wait=float(sys.argv[6])))"
)
# a parent process that starts the supervisor WITHOUT --parent-pid (parent 0) and says its pid, then waits
MIDDLE_CODE = (
    "import subprocess, sys, time; "
    "p = subprocess.Popen([sys.executable, '-c', sys.argv[1], *sys.argv[2:]]); "
    "print(p.pid, flush=True); time.sleep(120)"
)  # (argv: the code, the supervisor arguments)


def start_supervisor(work: Path, name: str, data: Path, parent_pid: int, lock_wait: float = 1.0) -> subprocess.Popen:
    err = open(work / f"{name}.err", "w")  # noqa: SIM115 - handed to the child
    return subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", SUPERVISOR_CODE, str(SIDECAR), str(data), str(work / "sec"), str(parent_pid), str(work), str(lock_wait)],
        stdout=err, stderr=err, env={"PATH": "/usr/bin:/bin", "HOME": str(work)},
    )


def wait_for(condition, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def log_has(data: Path, text: str) -> bool:
    try:
        return text in (data / "logs" / "jobs.log").read_text()
    except OSError:
        return False


def tail(path: Path) -> str:
    try:
        return path.read_text()[-300:].strip().replace("\n", " | ")
    except OSError:
        return "(no output)"


def case_five_real_kills(work: Path) -> str | None:
    victim = job("host-watch", "sleep 30", delay=0.05)
    runner = sup.Supervisor(work / "kills", [victim], home=work, backoff_cap=0.3, crash_limit=5, crash_window=60.0, grace=0.4)
    runner.mark_old_agents()
    runner.write_status()
    kills, seen = 0, set()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and victim.state != "stopped":
        runner.step()
        # the lab's rule: wait for a NEW running process (a pid not killed yet), never for "not the old pid" (backoff has no pid)
        if victim.state == "running" and victim.pgid and victim.pgid not in seen and victim.phase == "running":
            seen.add(victim.pgid)
            os.kill(victim.pgid, signal.SIGKILL)  # our own child, by the pid the supervisor saved
            kills += 1
        time.sleep(0.01)
    runner.stop_all()
    if victim.state != "stopped" or kills != 5 or victim.restarts != 4:
        return f"state {victim.state}, {kills} kills, {victim.restarts} restarts (wanted stopped, 5, 4)"
    if "failures" not in victim.word:
        return f"the stopped word is not the crash-limit sentence: {victim.word!r}"
    return None


def case_second_supervisor_and_named_parent(work: Path) -> str | None:
    data = work / "d4"
    data.mkdir(mode=0o700, exist_ok=True)
    stale = '{"postman-watch": {"state": "stopped", "word": "app is quitting"}}'
    (data / "jobs-status.json").write_text(stale)
    holder = sup.Supervisor(data, [], home=work)
    if not holder.take_lock():
        return "the first lock was not taken"
    second = start_supervisor(work, "second", data, 0)
    try:
        code = second.wait(timeout=20)
    except subprocess.TimeoutExpired:
        second.kill()  # our own child
        second.wait()
        return "the second supervisor did not exit while the lock was held"
    if code != 3 or "another supervisor" not in (work / "second.err").read_text():
        return f"the second supervisor: exit {code}, output {tail(work / 'second.err')!r} (wanted exit 3 and the lock sentence)"
    if (data / "jobs-status.json").read_text() != stale:
        return "a refused supervisor rewrote the status file"
    os.close(holder.lock_fd)  # the lock is free now
    holder.lock_fd = -1
    parent = subprocess.Popen(["/bin/sleep", "120"])  # noqa: S603 - the named parent, ours
    child = start_supervisor(work, "third", data, parent.pid)
    try:
        if not wait_for(lambda: log_has(data, "supervisor started") or child.poll() is not None, 15) or child.poll() is not None:
            return f"the supervisor did not start (exit {child.poll()}): {tail(work / 'third.err')}"
        parent.kill()  # ours
        parent.wait()
        try:
            code = child.wait(timeout=15)
        except subprocess.TimeoutExpired:
            return "the supervisor did not stop when its named parent was killed"
        if code != 0 or not log_has(data, "all jobs stopped"):
            return f"after the parent was killed: exit {code}, log has 'all jobs stopped': {log_has(data, 'all jobs stopped')}"
    finally:
        for proc in (child, parent):
            if proc.poll() is None:
                proc.kill()  # our own children, by their handles
                proc.wait()
    return None


def case_waits_for_the_old_supervisor(work: Path) -> str | None:
    data = work / "d6"
    data.mkdir(mode=0o700, exist_ok=True)
    holder = sup.Supervisor(data, [], home=work)  # the old supervisor, still stopping its jobs
    if not holder.take_lock():
        return "the first lock was not taken"
    parent = subprocess.Popen(["/bin/sleep", "120"])  # noqa: S603 - the named parent, ours
    child = start_supervisor(work, "waiter", data, parent.pid, lock_wait=10.0)
    try:
        time.sleep(1.5)
        if child.poll() is not None or log_has(data, "supervisor started"):
            return f"the new supervisor did not wait (exit {child.poll()}, started: {log_has(data, 'supervisor started')})"
        os.close(holder.lock_fd)  # the old supervisor is done
        holder.lock_fd = -1
        if not wait_for(lambda: log_has(data, "supervisor started"), 10):
            return f"the new supervisor did not start once the lock was free: {tail(work / 'waiter.err')}"
        parent.kill()
        parent.wait()
        try:
            code = child.wait(timeout=15)
        except subprocess.TimeoutExpired:
            return "the supervisor did not stop when its parent was killed"
        if code != 0 or not log_has(data, "all jobs stopped"):
            return f"after the parent was killed: exit {code}, 'all jobs stopped': {log_has(data, 'all jobs stopped')}"
    finally:
        for proc in (child, parent):
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    return None


def case_real_parent_without_parent_pid(work: Path) -> str | None:
    data = work / "d5"
    data.mkdir(mode=0o700, exist_ok=True)
    err = open(work / "middle.err", "w")  # noqa: SIM115
    middle = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", MIDDLE_CODE, SUPERVISOR_CODE, str(SIDECAR), str(data), str(work / "sec"), "0", str(work), "1.0"],
        stdout=subprocess.PIPE, stderr=err, text=True, env={"PATH": "/usr/bin:/bin", "HOME": str(work)},
    )
    child_pid = 0
    try:
        line = middle.stdout.readline() if middle.stdout else ""
        if not line.strip().isdigit():
            return f"the parent process did not say the supervisor's pid: {line!r} {tail(work / 'middle.err')}"
        child_pid = int(line)
        if not wait_for(lambda: log_has(data, "supervisor started"), 15):
            return "the supervisor never started (no 'supervisor started' in its log)"
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            return "the supervisor was not alive before its parent was killed"
        middle.kill()  # our own child: the supervisor's real parent
        middle.wait()
        if not wait_for(lambda: log_has(data, "all jobs stopped"), 15):
            return "the supervisor did not stop in order after its real parent was killed"
        if not wait_for(lambda: not _alive(child_pid), 10):
            return "the supervisor wrote 'all jobs stopped' but did not exit"
    finally:
        if middle.poll() is None:
            middle.kill()
            middle.wait()
        if child_pid and _alive(child_pid):
            os.kill(child_pid, signal.SIGKILL)  # the pid the parent process told us: our own grandchild
    return None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


CASES = (
    ("kill rule", case_kill_rule),
    ("restarts", case_restarts),
    ("five real kills", case_five_real_kills),
    ("second supervisor and a named parent", case_second_supervisor_and_named_parent),
    ("waits for an old supervisor's lock", case_waits_for_the_old_supervisor),
    ("real parent without --parent-pid", case_real_parent_without_parent_pid),
)


OWN_FOLDERS = ("kill", "restart", "kills", "lock", "sec", "d3", "d4", "d5", "d6")  # the exact folder names this proof makes under --work
OWN_FILES = ("second.err", "third.err", "waiter.err", "middle.err", "sup.pid")      # and the exact file names


def fresh_work(work: Path) -> None:
    """Every case starts from a folder that does not exist yet: this proof removes ITS OWN exact names from `--work` first, so a rerun with the same
    --work can never pass on the logs ('supervisor started', 'all jobs stopped') or the status file an earlier run left. Nothing else there is touched."""

    def writable(function, path, _info):  # a folder an earlier run left unreadable
        os.chmod(path, 0o700)
        function(path)

    for name in OWN_FOLDERS:
        target = work / name
        if target.is_symlink():
            target.unlink()
        elif target.exists():
            shutil.rmtree(target, onerror=writable)
    for name in OWN_FILES:
        (work / name).unlink(missing_ok=True)
    for name in (*OWN_FOLDERS, *OWN_FILES):
        if (work / name).exists() or (work / name).is_symlink():
            raise RuntimeError(f"{name} in the work folder could not be removed")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", default="")
    args = parser.parse_args()
    work = Path(args.work) if args.work else Path(tempfile.mkdtemp(prefix="prove-supervisor."))
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh_work(work)
    expected, passed, failed = len(CASES), 0, []
    for name, case in CASES:
        started = time.monotonic()
        try:
            problem = case(work)
        except BaseException as exc:  # noqa: BLE001 - the proof reports, it does not crash; a case that blew up FAILED
            problem = f"{type(exc).__name__}: {exc}"
        print(f"  {name}: {'ok' if problem is None else 'FAILED: ' + problem} ({time.monotonic() - started:.1f}s)", flush=True)
        if problem is None:
            passed += 1
        else:
            failed.append(name)
    for folder in ("kill", "restart", "kills"):
        shutil.rmtree(work / folder, ignore_errors=True)
    if passed == expected and not failed:
        print(f"SUPERVISOR PROOF: YES ({passed} of {expected} cases ran and passed)")
        return 0
    print(f"SUPERVISOR PROOF: NO ({passed} of {expected} cases passed; failed: {', '.join(failed) or 'none named: a count mismatch'})")
    return 1


if __name__ == "__main__":
    try:
        code = main()
    except BaseException as exc:  # noqa: BLE001 - an error in the script itself is a NO, never a traceback and no line
        print(f"SUPERVISOR PROOF: NO (the script itself failed: {type(exc).__name__}: {exc})")
        code = 1
    raise SystemExit(code)
