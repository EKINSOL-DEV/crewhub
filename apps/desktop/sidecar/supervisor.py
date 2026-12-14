"""The supervisor of the app's three background jobs (CL-297 S7; the design is in the CL-297 S7 note, agreed by the coordinator).

One child of the app (the shell starts `crewhub-sidecar supervise ...`) starts and watches:

  host-watch     `crewhub host watch`         needs the host report key + host.id          reads only the HOST key
  postman-watch  `scripts/postman-watch`      needs its own key and a named lead           reads only agent-postman.key
  team-probe     `scripts/team-probe.py`      needs its own key                            reads only agent-team-probe.key; one round every 30 s

THE KILL RULE (only pids we own). Every job runs in its OWN session, so its helper processes are in its process group, and the group id is the leader's
pid. The leader is NEVER reaped (no `wait`, no `poll`) until the whole group has been dealt with: it is watched with `waitid(WNOWAIT)`, which reports
its exit without freeing its pid. While it is unreaped its pid, and so the group id, cannot belong to anybody else, which is the only reason `killpg` on it
is safe. Group cleanup: SIGTERM to the group, up to 5 s for the helpers to go (a group with only the dead leader left is done at once), then SIGKILL to
the group, and only then the leader is reaped. After the reap NOTHING is signalled with that id. The same cleanup runs when a job's leader exits by
itself (its helpers are not left behind, and no replacement starts beside them) and at shutdown (each group has its own 5 s). No name is ever used.

Restart rules (a watcher, and a team-probe round that FAILS): 1, 2, 4 ... 60 s; 5 failures within 5 minutes stop the job (one line on the status);
exit 3 (a key that is not accepted) is `needs attention` and is not restarted; an unexpected exit 0 of a watcher is a failure like any other; a spawn that
fails is a failure of that job. A successful team-probe round schedules the next one 30 s later. A job whose OLD launchd agent
(`~/Library/LaunchAgents/dev.crewhub.<job>.plist`) exists is NOT started; if that cannot be read safely the job is not started either.
`<data>/jobs.lock` (flock) keeps a second supervisor from starting a second set. Environment of a job: a fixed system PATH, the fixed names the supervisor
itself has, the job's own names; nothing else, no key value. The status goes to `<data>/jobs-status.json` (0600), the logs to `<data>/logs/` (0600), both
only through files created here (exclusive, fresh names; a hard link or a FIFO planted in the way is refused). No `launchctl`, no shell.
"""

import fcntl
import json
import hashlib
import os
import secrets
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FIXED_NAMES = ("HOME", "USER", "LOGNAME", "LANG", "TMPDIR")
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
PLIST_MARK = "crewhub-loops-launchd"
PLIST_MAX = 65536
EXIT_AUTH = 3
LOCK_REFUSED = 3
ORPHANED = 4
# A new supervisor started while the old one is still stopping its jobs (the app was ended by SIGTERM, a logout or a crash and started again at once) WAITS for
# jobs.lock this long before it says exit 3: the old one is done in STOP_WORST_S = 12 s at the latest. A lock still held after that is a real second copy.
LOCK_WAIT_S = 15.0
GRACE_S = 5.0
PS_TIMEOUT_S = 1.0
# THE WORST CASE of stopping, in one place. Each group gets GRACE_S (5 s) after its TERM, then SIGKILL and at most 2 s more; the whole stop loop is capped at
# GRACE_S + 5 = 10 s; the `ps` probe (one per tick for ALL groups) costs at most PS_TIMEOUT_S (1 s) and a step in flight may finish one probe first. So the
# supervisor is done in STOP_WORST_S = 12 s at the latest, and the shell (main.rs, STOP_SUPERVISOR_S) waits 15 s before it kills it: keep 15 > 12.
STOP_WORST_S = 12.0
LOG_LIMIT = 5 * 1024 * 1024
PS = next((path for path in ("/bin/ps", "/usr/bin/ps") if os.path.exists(path)), None)


@dataclass
class Job:
    name: str  # host-watch | postman-watch | team-probe
    argv: list[str]
    env: dict[str, str]
    ready: Callable[[], bool]  # may the job start now (its key exists, the lead is named)?
    rounds: bool = False  # team-probe: one short process every `interval`
    interval: float = 30.0
    # -- state
    state: str = "waiting"
    word: str = ""
    proc: subprocess.Popen[bytes] | None = None
    pgid: int = 0  # the leader's pid while it is UNREAPED; 0 once it was reaped
    phase: str = "idle"  # idle | running | cleaning
    started: float = 0.0
    next_at: float = 0.0
    delay: float = 1.0
    crashes: deque[float] = field(default_factory=deque)
    restarts: int = 0
    last_exit: int | None = None
    term_at: float = 0.0
    kill_at: float = 0.0
    reaped: bool = False
    old_agent: str = ""  # "", "present" or "unsafe"


# -- files: nothing planted in the way is written through --------------------------------------------------------------------------------------------


def private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise SystemExit(f"supervisor: {path.name}: not a folder of yours")
    if stat.S_IMODE(info.st_mode) != 0o700:
        path.chmod(0o700)


def open_subdirs(data_fd: int, names: Sequence[str]) -> int:
    """Create (0700) and open the folders `names` one inside the other, each relative to the descriptor of the one before, never following a link:
    a `postman` that is a symlink is refused, nothing is made through it. Returns the descriptor of the last one (the caller closes it)."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    current = os.dup(data_fd)
    try:
        for name in names:
            try:
                os.mkdir(name, 0o700, dir_fd=current)
                made = True
            except FileExistsError:
                made = False
            try:
                nxt = os.open(name, flags, dir_fd=current)
            except OSError:
                raise SystemExit(
                    f"supervisor: {name}: not a plain folder (a link or a file is in the way)"
                ) from None
            os.close(current)
            current = nxt
            info = os.fstat(current)
            if info.st_uid != os.getuid():
                raise SystemExit(f"supervisor: {name}: not a folder of yours")
            if made or stat.S_IMODE(info.st_mode) != 0o700:
                os.fchmod(current, 0o700)
        return current
    except BaseException:
        os.close(current)
        raise


def open_log(path: Path) -> int:
    """A log opened for appending. The folder is made private; the file is opened WITHOUT following a link and WITHOUT blocking (a FIFO cannot hang us),
    and is checked on its descriptor BEFORE anything is written or its mode changed: a regular file of ours with ONE name (a hard link to another file
    is refused). Then it is set to 0600 and, if it is over 5 MB, moved to `.1` (already tightened) and a fresh one is made."""
    private_dir(path.parent)
    fd = _open_checked_log(path)
    if os.fstat(fd).st_size > LOG_LIMIT:
        os.close(fd)
        os.replace(path, path.with_name(path.name + ".1"))
        fd = _open_checked_log(path)
    return fd


def _open_checked_log(path: Path) -> int:
    try:
        fd = os.open(
            path,
            os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            0o600,
        )
    except OSError:
        raise SystemExit(
            f"supervisor: {path.name}: cannot be opened as a plain file (a link, a pipe or a file that is not ours is in the way)"
        ) from None
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        os.close(fd)
        raise SystemExit(f"supervisor: {path.name}: not a plain file of yours with one name")
    os.fchmod(fd, 0o600)
    return fd


def plist_state(home: Path, job: str) -> str:
    """Is the installer's launchd agent of this job there? `absent`, `present` (a regular file of ours with the installer's mark), or `unsafe` (it cannot
    be told safely: a link on the way, an oversized or odd file, an error): an `unsafe` answer means the job is NOT started. Only a file read: the
    folders `Library` and `LaunchAgents` are opened one inside the other without following a link, the file without following a link or blocking,
    judged on its descriptor, and at most 65537 bytes are read."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except FileNotFoundError:
        return "absent"  # no home folder to look in
    except OSError:
        return "unsafe"  # it is there but cannot be opened (EACCES, ...): that is not "no agent"
    try:
        for name in ("Library", "LaunchAgents"):
            try:
                nxt = os.open(name, flags, dir_fd=fd)
            except FileNotFoundError:
                return "absent"
            except OSError:
                return "unsafe"
            os.close(fd)
            fd = nxt
        try:
            leaf = os.open(
                f"dev.crewhub.{job}.plist",
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                dir_fd=fd,
            )
        except FileNotFoundError:
            return "absent"
        except OSError:
            return "unsafe"
        try:
            info = os.fstat(leaf)
            if not stat.S_ISREG(info.st_mode):
                return "unsafe"
            data = os.read(leaf, PLIST_MAX + 1)
        finally:
            os.close(leaf)
        if len(data) > PLIST_MAX:
            return "unsafe"
        return "present" if PLIST_MARK.encode() in data else "absent"
    except OSError:
        return "unsafe"
    finally:
        os.close(fd)


def job_env(
    base: dict[str, str], extra: dict[str, str], supervisor_pid: int, data: Path
) -> dict[str, str]:
    """A FIXED system PATH, the fixed names the supervisor has, the job's own names, and the three the app adds. Names and paths only; nothing inherited."""
    env = {name: base[name] for name in FIXED_NAMES if name in base}
    env["PATH"] = SYSTEM_PATH
    env.update(extra)
    env["CREWHUB_NO_AUTOSTART"] = "1"
    env["CHL_APP_DATA"] = str(data)
    env["CHL_PARENT_PID"] = str(supervisor_pid)  # a job stops by itself if this process dies
    return env


# -- process groups ----------------------------------------------------------------------------------------------------------------------------------


class RealOps:
    """The process calls of the supervisor, in one place so the tests can replace them with fakes (no real child, no real wait). The defaults are the real
    thing and are exactly the calls that used to be written inline."""

    def popen(self, argv: list[str], env: dict[str, str], log_fd: int, pass_fds: tuple[int, ...] = ()) -> Any:
        # CL-439 (outside review round 2): the job NEVER holds its log file. Its stdout and stderr are PIPES; this process reads each one as bytes through the scrub and writes the log itself
        # (`logscrub.pump`), so a job's uncaught traceback passes the scrub too and the job never blocks on a slow disk.
        from crewhub_loops import logscrub  # noqa: PLC0415 - the sidecar bundle carries it; imported where it is used

        proc = subprocess.Popen(  # noqa: S603 - argv list, no shell
            argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,  # its own session: its helpers share its process group, which is what is signalled
            close_fds=True,
            pass_fds=pass_fds,  # the job's credential pipe (CL-335), nothing else
        )
        pumps = []
        for stream in (proc.stdout, proc.stderr):
            assert stream is not None
            read_fd = os.dup(stream.fileno())  # the pump owns this descriptor
            stream.close()
            pumps += logscrub.pump(read_fd, os.dup(log_fd))  # the caller closes `log_fd` right after this returns
        proc.log_pumps = pumps  # type: ignore[attr-defined]
        return proc

    def join_pumps(self, proc: Any, bound: float = 2.0) -> None:
        """At the job's end: its pumps get a bounded time to write what is left (the last lines, a partial last line, scrubbed)."""
        deadline = time.monotonic() + bound
        for thread in getattr(proc, "log_pumps", []):
            thread.join(max(0.0, deadline - time.monotonic()))

    def exit_code(self, pgid: int) -> int | None:
        """None while the leader runs; else its exit code (128+signal for a signal). Looks WITHOUT reaping: the pid stays ours."""
        try:
            info = os.waitid(os.P_PID, pgid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            return -1
        if info is None:
            return None
        return info.si_status if info.si_code == os.CLD_EXITED else 128 + info.si_status

    def group_counts(self) -> dict[int, int] | None:
        """How many processes (a dead, unreaped leader included) each process group holds, from ONE `ps` run bounded to PS_TIMEOUT_S; None when that cannot
        be told (then the callers wait the whole grace). One probe per tick for ALL groups, so probes never add up against the signal deadlines."""
        if PS is None:
            return None
        try:
            done = subprocess.run(  # noqa: S603
                [PS, "-A", "-o", "pgid="],
                capture_output=True,
                text=True,
                timeout=PS_TIMEOUT_S,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if done.returncode != 0:
            return None
        counts: dict[int, int] = {}
        for word in done.stdout.split():
            if word.isdigit():
                counts[int(word)] = counts.get(int(word), 0) + 1
        return counts

    def killpg(self, pgid: int, sig: int) -> None:
        os.killpg(pgid, sig)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class Supervisor:
    def __init__(
        self,
        data: Path,
        jobs: Sequence[Job],
        *,
        home: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        backoff_cap: float = 60.0,
        crash_limit: int = 5,
        crash_window: float = 300.0,
        stable_after: float = 60.0,
        grace: float = GRACE_S,
        ops: Any = None,
    ) -> None:
        self.ops = ops or RealOps()
        self.data = data
        self.jobs = list(jobs)
        self.home = home or Path.home()
        self.clock = clock
        self.backoff_cap, self.crash_limit, self.crash_window = (
            backoff_cap,
            crash_limit,
            crash_window,
        )
        self.stable_after, self.grace = stable_after, grace
        self.stopping = False
        self.lock_fd = -1
        self.log_fd = -1
        self._last_status = ""

    # -- the lock ---------------------------------------------------------------------------------
    def take_lock(self) -> bool:
        """`<data>/jobs.lock`, flock non-blocking, held for the life of this process. False: another supervisor holds it."""
        private_dir(self.data)
        fd = os.open(
            self.data / "jobs.lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            0o600,
        )
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            os.close(fd)
            raise SystemExit("supervisor: jobs.lock is not a plain file of yours with one name")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        os.fchmod(fd, 0o600)
        self.lock_fd = fd
        return True

    def take_lock_waiting(self, seconds: float, give_up: Callable[[], bool]) -> bool:
        """`take_lock`, retried every 0.25 s for up to `seconds` (on this supervisor's clock); False when the time is up or `give_up()` says so."""
        start = self.clock()
        while not self.take_lock():
            if give_up() or self.clock() - start >= seconds:
                return False
            self.ops.sleep(0.25)
        return True

    # -- logging and status -------------------------------------------------------------------------
    def event(self, text: str) -> None:
        """Logging NEVER raises: a full disk or a refused log must not stop a cleanup half way."""
        try:
            if self.log_fd < 0:
                self.log_fd = open_log(self.data / "logs" / "jobs.log")
            os.write(self.log_fd, f"{int(time.time())} {text}\n".encode())
        except (OSError, SystemExit):
            pass

    def write_status(self) -> None:
        status = {
            job.name: {
                "state": job.state,
                "word": job.word,
                "pid": job.pgid or None,
                "since": int(time.time() - (self.clock() - job.started)) if job.started else None,
                "restarts": job.restarts,
                "last_exit": job.last_exit,
            }
            for job in self.jobs
        }
        text = json.dumps(status, sort_keys=True)
        if text == self._last_status:
            return
        self._last_status = text
        private_dir(self.data)
        temporary = f".jobs-status.{secrets.token_hex(8)}"  # a fresh name, created exclusively: never an existing file, never a hard link to another
        dir_fd = os.open(self.data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            fd = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=dir_fd,
            )
            try:
                os.fchmod(fd, 0o600)
                os.write(fd, text.encode())
            finally:
                os.close(fd)
            os.rename(temporary, "jobs-status.json", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=dir_fd)
            except OSError:
                pass
            raise
        finally:
            os.close(dir_fd)

    # -- one job's process ----------------------------------------------------------------------------
    def spawn(self, job: Job) -> None:
        log = open_log(self.data / "logs" / f"{job.name}.log")
        # CL-335: a credential for THIS job's process only, over a pipe written once and closed; its sha256 goes into runtime/jobs.json under the job's name
        credential = secrets.token_bytes(32)
        read_end, write_end = os.pipe()
        try:
            os.write(write_end, credential)
            os.close(write_end)
            record_job_credential(self.data, job.name, hashlib.sha256(credential).hexdigest())
            env = {**job.env, "CHL_JOB_CRED_FD": str(read_end), "CHL_JOB_NAME": job.name}
            job.proc = self.ops.popen(job.argv, env, log, pass_fds=(read_end,))
        finally:
            os.close(read_end)
            os.close(log)
        job.pgid, job.reaped, job.phase = job.proc.pid, False, "running"
        job.started = self.clock()
        job.state, job.word = "running", ""
        self.event(f"{job.name}: started")

    def signal_group(self, job: Job, sig: int) -> None:
        """Only while the leader is UNREAPED (its pid, the group id, is still ours). Never after the reap."""
        if job.pgid and not job.reaped:
            try:
                self.ops.killpg(job.pgid, sig)
            except (ProcessLookupError, PermissionError):
                pass

    def begin_cleanup(self, job: Job) -> None:
        if job.phase == "cleaning":
            return
        job.phase, job.term_at, job.kill_at = "cleaning", self.clock(), 0.0
        self.signal_group(job, signal.SIGTERM)

    def advance_cleanup(self, job: Job, counts: dict[int, int] | None) -> int | None:
        """One non-blocking step of a group's cleanup. Returns the leader's exit code when the group is finished and the leader was reaped, else None."""
        now = self.clock()
        code = self.ops.exit_code(job.pgid)
        members = None if counts is None else counts.get(job.pgid, 0)
        gone = code is not None and members is not None and members <= 1
        if not gone and now >= job.term_at + self.grace and not job.kill_at:
            job.kill_at = now
            self.signal_group(job, signal.SIGKILL)
            self.event(f"{job.name}: killed after the grace period")
        if not gone and job.kill_at and now >= job.kill_at + 2.0 and code is not None:
            gone = True  # SIGKILL was sent and the group is still listed (a process in the kernel): do not wait for ever
        if not gone:
            return None
        assert job.proc is not None
        job.proc.wait()  # the leader is reaped LAST; after this line nothing is signalled with its id
        join = getattr(self.ops, "join_pumps", None)
        if join is not None:
            join(job.proc)  # CL-439: its log lines are written (bounded) before the job is forgotten
        job.reaped, job.pgid, job.phase, job.proc = True, 0, "idle", None
        job.last_exit = code
        return code if code is not None else -1

    # -- one pass -----------------------------------------------------------------------------------
    def step(self) -> None:
        now = self.clock()
        counts: dict[int, int] | None = None
        probed = False
        for job in self.jobs:
            if self.stopping:
                return
            if (
                job.state in ("old agent present", "stopped", "needs attention", "finished")
                and job.phase == "idle"
            ):
                continue
            if job.phase == "running":
                if self.ops.exit_code(job.pgid) is None:
                    continue
                self.begin_cleanup(
                    job
                )  # the leader ended by itself: its helpers go before anything starts again
            if job.phase == "cleaning":
                if counts is None and not probed:
                    counts, probed = self.ops.group_counts(), True  # one probe per tick, shared by every group
                code = self.advance_cleanup(job, counts)
                if code is not None:
                    self.after_exit(job, code, now)
                continue
            if now < job.next_at:
                continue
            if not job.ready():
                job.state, job.word = "waiting", "its key or the lead is not there yet"
                job.next_at = now + 2.0
                continue
            try:
                self.spawn(job)
            except (OSError, SystemExit) as exc:
                self.event(f"{job.name}: could not start ({type(exc).__name__})")
                self.after_exit(job, -1, now, spawn_failed=True)
        self.write_status()

    def after_exit(self, job: Job, code: int, now: float, *, spawn_failed: bool = False) -> None:
        self.event(f"{job.name}: ended with exit {code}")
        if code == EXIT_AUTH and not spawn_failed:
            job.state, job.word = "needs attention", "its key is not accepted"
            return
        if job.rounds and code == 0:  # a SUCCESSFUL round: the next one in `interval`
            job.state, job.word = "running", ""
            job.delay = 1.0
            job.next_at = now + job.interval
            return
        ran = now - job.started if job.started else 0.0
        job.crashes.append(now)
        while job.crashes and now - job.crashes[0] > self.crash_window:
            job.crashes.popleft()
        if len(job.crashes) >= self.crash_limit:
            job.state = "stopped"
            job.word = (
                f"{len(job.crashes)} failures in {int(self.crash_window // 60)} minutes: see the log"
                + (" (is herdr running?)" if job.rounds else "")
            )
            return
        if ran >= self.stable_after:
            job.delay = 1.0
        job.restarts += 1
        what = "failed to start" if spawn_failed else ("ended by itself" if code == 0 else "failed")
        job.state, job.word = "backoff", f"{what}: restart in {job.delay:g} s"
        job.next_at = now + job.delay
        job.delay = min(job.delay * 2, self.backoff_cap)

    def mark_old_agents(self) -> None:
        for job in self.jobs:
            job.old_agent = plist_state(self.home, job.name)
            if job.old_agent == "present":
                job.state, job.word = (
                    "old agent present",
                    "remove the old launchd agent, then start again",
                )
                self.event(f"{job.name}: an old launchd agent is installed: not started")
            elif job.old_agent == "unsafe":
                job.state, job.word = (
                    "needs attention",
                    "could not tell safely whether an old launchd agent exists",
                )
                self.event(
                    f"{job.name}: the launchd agent file could not be checked safely: not started"
                )

    def stop_all(self) -> None:
        """Every running or cleaning group gets SIGTERM, its OWN 5 s, then SIGKILL; each leader is reaped last. Bounded by STOP_WORST_S, and one group's
        trouble never abandons another: every step of a group is guarded, and logging never raises."""
        self.stopping = True
        for job in self.jobs:
            if job.proc is not None and job.pgid:
                try:
                    self.begin_cleanup(job)
                except Exception:  # noqa: BLE001 - go on with the other groups
                    pass
        deadline = self.clock() + self.grace + 5.0
        pending = [job for job in self.jobs if job.phase == "cleaning"]
        while pending and self.clock() < deadline:
            counts = self.ops.group_counts()  # ONE probe for all groups in this tick
            still = []
            for job in pending:
                try:
                    if self.advance_cleanup(job, counts) is None:
                        still.append(job)
                except Exception:  # noqa: BLE001 - this group's trouble does not stop the others
                    still.append(job)
            pending = still
            if pending:
                self.ops.sleep(0.02)
        for job in pending:  # still listed after the bounded wait: reap the leader (it was KILLed) so nothing is left half-owned
            try:
                if job.proc is not None:
                    self.signal_group(job, signal.SIGKILL)
                    job.proc.wait()
                    job.reaped, job.pgid, job.phase, job.proc = True, 0, "idle", None
            except Exception:  # noqa: BLE001
                pass
        for job in self.jobs:
            if job.state in ("running", "backoff", "waiting"):
                job.state, job.word = "stopped", "app is quitting"
        try:
            self.write_status()
        except (OSError, SystemExit):
            pass
        self.event("all jobs stopped")

    def run(self, until: Callable[[], bool] = lambda: False, pause: float = 0.2) -> None:
        try:
            self.mark_old_agents()
            self.write_status()
            while not self.stopping and not until():
                self.step()
                self.ops.sleep(pause)
        finally:
            self.stop_all()


# -- the real job table ---------------------------------------------------------------------------------------------------------------------------


def job_argv(mode: str) -> list[str]:
    """The frozen program starts itself with a mode; unfrozen (development) it runs entry.py with that mode."""
    if getattr(sys, "frozen", False):
        return [sys.executable, mode]
    return [sys.executable, str(Path(__file__).resolve().with_name("entry.py")), mode]


def build_jobs(
    data: Path, secrets_dir: Path, port: int, supervisor_pid: int, base_env: dict[str, str]
) -> list[Job]:
    """The three jobs, with their argv, their environment and the condition for starting. Keys are only LOOKED at (lstat), never read."""
    import appkeys  # next to this file

    def fit(name: str) -> bool:
        try:
            fd = os.open(secrets_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            return False
        try:
            return appkeys.key_state(fd, name) == "ok"
        finally:
            os.close(fd)

    def host_label() -> str:
        import re
        import socket

        return (
            re.sub(r"[^a-z0-9]+", "-", socket.gethostname().split(".")[0].lower()).strip("-")[:40]
            or "mac"
        )

    def lead_session() -> str | None:
        try:
            conn = sqlite3.connect(
                f"file:{data / 'state' / 'crewhub.db'}?mode=ro", uri=True, timeout=2
            )
            try:
                lead = conn.execute(
                    "SELECT 1 FROM agents WHERE is_crewhub_lead = 1 AND disabled = 0"
                ).fetchone()
                row = conn.execute(
                    "SELECT herdr_session FROM agents WHERE principal_id = 'postman'"
                ).fetchone()
            finally:
                conn.close()
        except sqlite3.Error:
            return None
        return str(row[0]) if lead is not None and row is not None else None

    common = {"CREWHUB_LOOPBACK_PORT": str(port), "CREWHUB_SECRETS_DIR": str(secrets_dir)}

    def env(extra: dict[str, str]) -> dict[str, str]:
        return job_env(base_env, {**common, **extra}, supervisor_pid, data)

    jobs = [
        Job(
            "host-watch",
            job_argv("host-watch"),
            env({}),
            lambda: fit(f"host-{host_label()}.key") and (secrets_dir / "host.id").is_file(),
        ),
        Job("postman-watch", job_argv("postman-watch"), env({}), lambda: False),
        Job(
            "team-probe",
            job_argv("team-probe"),
            env({"CREWHUB_AGENT": "team-probe"}),
            lambda: fit("agent-team-probe.key"),
            rounds=True,
        ),
    ]
    postman = jobs[1]

    def postman_ready() -> bool:
        session = lead_session()
        if session is None or not fit("agent-postman.key"):
            return False
        postman.env = env(
            {
                "CREWHUB_AGENT": "postman",
                "POSTMAN_MODE": "lane",
                "POSTMAN_HERDR_SESSION": session,
                "POSTMAN_RECEIPTS_DIR": str(data / "postman" / "receipts"),
            }
        )
        return True

    postman.ready = postman_ready
    return jobs


JOBS_RECORD = "jobs.json"


def record_job_credential(data: Path, name: str, digest: str) -> None:
    """CL-335: `<data>/runtime/jobs.json` (0600) holds, per job name, the sha256 of the credential the supervisor handed to THAT job's current process. A job start replaces
    only its own entry; the file is rewritten whole (temporary name, fchmod 0600, fsync, rename) relative to the data folder's descriptor. The credential itself is never written:
    a stale entry after a crash is harmless, because nobody but the job holds the credential it matches."""
    data_fd = os.open(data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        run_fd = open_subdirs(data_fd, ["runtime"])
        try:
            entries: dict[str, str] = {}
            try:
                fd = os.open(JOBS_RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=run_fd)
            except OSError:
                fd = -1
            if fd >= 0:
                try:
                    info = os.fstat(fd)
                    if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_size <= 4096:
                        old = json.loads(os.read(fd, 4097)).get("jobs", {})
                        entries = {k: v for k, v in old.items() if isinstance(k, str) and isinstance(v, str)}
                except (OSError, ValueError, AttributeError):
                    entries = {}
                finally:
                    os.close(fd)
            entries[name] = digest
            temp = f".{JOBS_RECORD}.{os.getpid()}"
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=run_fd)
            try:
                os.fchmod(fd, 0o600)
                os.write(fd, (json.dumps({"v": 1, "jobs": entries}) + "\n").encode())
                os.fsync(fd)
            finally:
                os.close(fd)
            os.rename(temp, JOBS_RECORD, src_dir_fd=run_fd, dst_dir_fd=run_fd)
            os.fsync(run_fd)
        finally:
            os.close(run_fd)
    finally:
        os.close(data_fd)


def serve_supervisor(
    data: Path,
    secrets_dir: Path,
    port: int,
    parent_pid: int,
    home: Path | None = None,
    lock_wait: float = LOCK_WAIT_S,
) -> int:
    """The `supervise` mode: take the lock, build the jobs, run until told to stop (SIGTERM/SIGINT or the parent is gone), then stop every job.
    Without `--parent-pid` the real parent at the start is watched: parent loss is ALWAYS checked."""
    real_parent = os.getppid()
    if parent_pid <= 1 and real_parent == 1:
        print(
            "supervisor: already orphaned (its parent is gone) and no --parent-pid names one: no job is started",
            file=sys.stderr,
        )
        return ORPHANED
    sup = Supervisor(data, [], home=home)
    watched = (
        parent_pid if parent_pid > 1 else real_parent
    )  # without --parent-pid the real parent is the one watched

    def stop(*_args: Any) -> None:
        sup.stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    def parent_gone() -> bool:
        """Checked ALWAYS: the named parent is gone, or the real parent is (this process was re-parented)."""
        try:
            os.kill(watched, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        return os.getppid() != real_parent

    if not sup.take_lock_waiting(lock_wait, lambda: sup.stopping or parent_gone()):
        if sup.stopping or parent_gone():
            print("supervisor: stopped before the lock was free: no job was started", file=sys.stderr)
            return 0
        print(
            "supervisor: another supervisor holds jobs.lock: no second set of jobs", file=sys.stderr
        )
        return LOCK_REFUSED
    sup.jobs = build_jobs(data, secrets_dir, port, os.getpid(), dict(os.environ))
    data_fd = os.open(data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.close(
            open_subdirs(data_fd, ["postman", "receipts"])
        )  # each folder made and opened relative to the one before, never through a link
    finally:
        os.close(data_fd)

    sup.event("supervisor started")
    sup.run(until=parent_gone, pause=0.25)
    return 0
