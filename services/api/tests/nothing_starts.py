"""CL-634: the safety net of the door tests. THREAT MODEL: it catches HONEST MISTAKES of a builder, a test that by accident starts real work (a process, herdr,
an agent, a thread, a task or a background job that outlives the test). It is NOT a boundary against a hostile test: one written to slip past it is out of
scope. Two parts, both installed for every test of every `test_real_door_*` module by ONE autouse fixture (`_door_guard`, at the end of conftest.py):

1. FAKES for what starts a process or an agent: a call FAILS the test, is recorded and asserted at teardown (`PROCESS_STARTERS`, a timer that is not the viewer
   keys' read-count flush, the watchdog unless its mode is `off`). The service never runs herdr itself (the postman and the host scripts do, outside the
   service): the only herdr in its source is data (`herdr_session`), so there is no herdr call to replace.
2. ONE INVARIANT at the end of the test: before the test (once the world exists) the guard snapshots the threads (`threading.enumerate()`), the asyncio tasks
   of the world's loop (`asyncio.all_tasks()`, read through the world's portal) and the queued jobs of the known executors (the login, device-login and setup
   pools of the auth routers, and the loop's default executor); after the test, anything NEW that is still alive or still queued fails the test, named by its
   callable (`module.qualname`: the thread's real `run` or target, the task's coroutine, the queued function), unless it is on `ALLOWED`, the exact list of the
   world's own pieces. Nothing is intercepted: no thread, task or executor entry point is patched, so there is no entry point to bypass. No file is shared:
   the state is per process (safe under `pytest-xdist`)."""

import asyncio
import concurrent.futures
import concurrent.futures.thread
import functools
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

import anyio._backends._asyncio as anyio_asyncio
import pytest

import crewhub_loops.api.routers.auth as auth_routes
import crewhub_loops.api.routers.setup as setup_routes
import crewhub_loops.domain.desktop_trust as desktop_trust
import crewhub_loops.domain.reader_log as reader_log
from crewhub_loops.watchdog.runner import Watchdog

# Every function of the service's source (and of the standard library it calls) that starts a process or an agent, found by reading the source:
# `subprocess.run` (desktop_assistant, desktop_command, uploads/decode_worker), `subprocess.Popen` (domain/claude_install), the alias `desktop_trust._RUN`,
# and the process primitives no code of ours calls but a regression could.
PROCESS_STARTERS = (
    "subprocess.run",
    "subprocess.Popen",
    "subprocess.call",
    "subprocess.check_call",
    "subprocess.check_output",
    "crewhub_loops.domain.desktop_trust._RUN",
    "os.system",
    "os.popen",
    "os.fork",
    "os.posix_spawn",
    "os.posix_spawnp",
    "os.execv",
    "os.execve",
    "os.execvp",
    "os.execvpe",
    "asyncio.create_subprocess_exec",
    "asyncio.create_subprocess_shell",
)

# The world's own pieces that may be NEW and alive at the end of a test, exact, each with its reason. The before-snapshot is taken after the world exists, so
# its lifespan pieces (the portal thread, the janitor, the pane sweeper, the lifespan task, the recorder `reset` starts before each test) are already in it.
ALLOWED: dict[str, str] = {
    "crewhub_loops.auth.write_boundary_record.Recorder._run": "the write-boundary recorder's thread: `reset` starts a fresh one before each test (already in the snapshot), and a test that calls `door.reset()` itself gets another",
    "crewhub_loops.domain.reader_log.flush": "the viewer keys' read-count flush timer, armed by any viewer-key request (conftest `reset` cancels and joins it before the next test)",
}


def callable_name(function: Any) -> str:
    """`module.qualname` of what a thread, a task or a queued job runs (a partial and a bound method unwrapped)."""
    while isinstance(function, functools.partial):
        function = function.func
    function = getattr(function, "__func__", function)
    frame = getattr(function, "cr_frame", None) or getattr(function, "ag_frame", None)
    module = (
        frame.f_globals.get("__name__", "?")
        if frame is not None
        else getattr(function, "__module__", None) or "?"
    )
    return f"{module}.{getattr(function, '__qualname__', type(function).__qualname__)}"


def thread_name(thread: threading.Thread) -> str:
    """The callable a thread actually executes: its target when it runs `Thread.run` itself, else the `run` its class resolves to (a subclass' own, or an
    inherited one from a base class)."""
    if isinstance(thread, threading.Timer):  # a Timer runs its `function`
        return callable_name(thread.function)
    run = type(thread).run
    if run is threading.Thread.run:
        target = getattr(thread, "_target", None)
        if target is not None:
            return callable_name(target)
    return callable_name(run)


class StartRefusedError(Exception):
    """What a refused starter raises on a thread other than the test's own."""


PORTAL_DEADLINE_S = 2.0
BUSY_GRACE_S = 0.5  # a worker returns to its queue a moment AFTER it handed its result back: a busy worker is looked at again for this long before it is reported
LOOP_DID_NOT_ANSWER = "the world's event loop did not answer in 2 s (blocked by the test?)"


def _is_worker(thread: threading.Thread) -> bool:
    """A worker of a standard thread pool, or of anyio's: busy or idle is read from its stack (`_busy_job`), never allowlisted as such."""
    return getattr(thread, "_target", None) is concurrent.futures.thread._worker or isinstance(  # noqa: SLF001
        thread, anyio_asyncio.WorkerThread
    )


def _busy_job(thread: threading.Thread) -> str | None:
    """The job a pool worker is running right now, named by its callable, or None when the worker is idle. A standard pool's worker is idle when its innermost
    frame is `_worker` itself (blocked in `work_queue.get`); a job adds frames below it (`_WorkItem.run`, the function). An anyio worker is idle when its
    innermost non-`threading` frame is `queue.Queue.get` called from `WorkerThread.run`; a job puts its own frames (or only `threading` ones: `Event.wait`)
    between. A job is named by the callable the worker holds; failing that by the innermost frame."""
    frame = sys._current_frames().get(thread.ident or -1)  # noqa: SLF001
    if frame is None:
        return None
    worker_code = concurrent.futures.thread._worker.__code__  # noqa: SLF001
    run_code = anyio_asyncio.WorkerThread.run.__code__
    if frame.f_code is worker_code:
        return None
    seen_queue_get = False
    walk: Any = frame
    while walk is not None:
        code = walk.f_code
        if (
            code is queue.Queue.get.__code__
            and walk.f_back is not None
            and walk.f_back.f_code is run_code
        ):
            seen_queue_get = True
        if code is concurrent.futures.thread._WorkItem.run.__code__:  # noqa: SLF001
            return callable_name(walk.f_locals["self"].fn)
        if code is run_code:
            if seen_queue_get:
                return None
            held = walk.f_locals.get("func")
            return callable_name(held) if held is not None else callable_name(frame.f_code)
        walk = walk.f_back
    return f"{frame.f_globals.get('__name__', '?')}.{frame.f_code.co_qualname}"


def _task_name(task: Any) -> str:
    """A task by its coroutine. The carriers anyio puts around a function are looked through: a task group's `TaskHandle._run_coro` awaits the coroutine it was
    given, and a portal's `BlockingPortal._call_func` awaits the function it carries; the leftover is named by that function."""
    coro = task.get_coro()
    for _ in range(4):  # the carriers nest: _run_coro -> _call_func -> the function
        name = callable_name(coro)
        frame = getattr(coro, "cr_frame", None)
        if frame is None:
            return name
        if name == "anyio._core._tasks.TaskHandle._run_coro":
            coro = getattr(frame.f_locals.get("self"), "_coro", None) or coro
            if callable_name(coro) == name:
                return name
        elif name == "anyio.from_thread.BlockingPortal._call_func":
            held = frame.f_locals.get("func")
            return callable_name(held) if held is not None else name
        else:
            return name
    return callable_name(coro)


class Guard:
    """What the fixture hands a test: the refused calls, and the snapshot to compare with."""

    def __init__(self, portal: Any = None) -> None:
        self.called: list[str] = []
        self.portal = portal  # the world's portal (None for a test with no world: then no task and no default-executor check)
        self.threads: set[threading.Thread] = set()
        self.tasks: set[Any] = set()
        self.queued: dict[
            str, int
        ] = {}  # how many jobs wait in each known pool at the snapshot (empty in practice)
        self._own: set[threading.Thread] = set()  # the guard's own helper threads (see `_ask`)

    # -- reads through the world's portal, with a deadline: a loop the test blocked must fail the test, not hang it ----------------------------------------
    def _ask(self, function: Callable[[], Any]) -> Any:
        """Run `function` on the world's loop and wait at most `PORTAL_DEADLINE_S`. The portal call BLOCKS its caller until the loop answers, so it runs on a
        helper thread of the guard (a daemon, never counted as the test's own); a loop the test blocked fails the test with a message instead of hanging it."""
        box: list[tuple[bool, Any]] = []
        done = threading.Event()

        def run() -> None:
            try:
                box.append((True, self.portal.call(function)))
            except BaseException as error:  # noqa: BLE001  (handed to the caller)
                box.append((False, error))
            finally:
                done.set()

        helper = threading.Thread(target=run, name="door-guard-read", daemon=True)
        self._own.add(helper)
        helper.start()
        if not done.wait(PORTAL_DEADLINE_S):
            raise LoopDidNotAnswerError(LOOP_DID_NOT_ANSWER)
        ok, value = box[0]
        if not ok:
            raise value
        return value

    def _executors(self) -> dict[str, Any]:
        pools = {
            "login": auth_routes._LOGIN_POOL,  # noqa: SLF001
            "device-login": auth_routes._TRUSTED_POOL,  # noqa: SLF001
            "setup": setup_routes._POOL,  # noqa: SLF001
        }
        if self.portal is not None:
            default = self._ask(
                lambda: getattr(asyncio.get_running_loop(), "_default_executor", None)
            )
            if default is not None:
                pools["default"] = default
        return pools

    def _tasks_now(self) -> list[Any]:
        if self.portal is None:
            return []

        def read() -> list[Any]:
            here = asyncio.current_task()
            return [task for task in asyncio.all_tasks() if task is not here and not task.done()]

        return list(self._ask(read))

    # -- the snapshot --------------------------------------------------------------------------------------------------------------------------------
    def snapshot(self) -> None:
        """Before the test. A loop that does not answer fails here, at once."""
        try:
            self.tasks = set(self._tasks_now())
            self.queued = {
                name: pool._work_queue.qsize()  # noqa: SLF001  (a read: nothing is taken out)
                for name, pool in self._executors().items()
            }
        except LoopDidNotAnswerError as error:
            pytest.fail(str(error))
        self.threads = set(threading.enumerate())

    # -- the invariant -------------------------------------------------------------------------------------------------------------------------------
    def leftover(self) -> list[str]:
        """What is new since the snapshot and still alive or queued, or a pool worker that is BUSY, and not on `ALLOWED`; each named by its callable. A pool
        worker that is idle is fine, whenever it started. The busy workers are waited for first (`BUSY_GRACE_S`), and the threads are listed AFTER that wait,
        so a pool job that starts a thread and then ends within it is still caught. Nothing is taken out of a queue: a pool with more waiting jobs than at the
        snapshot fails as 'N queued jobs in <pool> pool'."""
        deadline = time.monotonic() + BUSY_GRACE_S
        while True:
            busy = [
                job
                for t in threading.enumerate()
                if _is_worker(t) and t.is_alive() and (job := _busy_job(t)) is not None
            ]
            if not busy or time.monotonic() >= deadline:
                break
            time.sleep(0.002)
        found = [
            ("thread", thread_name(t), "")
            for t in threading.enumerate()
            if t not in self.threads and t.is_alive() and not _is_worker(t) and t not in self._own
        ]
        found += [("running job", job, " (in a pool worker)") for job in busy]
        try:
            found += [("task", _task_name(t), "") for t in self._tasks_now() if t not in self.tasks]
            for name, pool in self._executors().items():
                waiting = pool._work_queue.qsize() - self.queued.get(name, 0)  # noqa: SLF001
                if waiting > 0:
                    found.append(("queued", f"{waiting} jobs", f" in the {name} pool"))
        except LoopDidNotAnswerError as error:
            return [str(error)]
        return [f"{kind} {what}{where}" for kind, what, where in found if what not in ALLOWED]


class LoopDidNotAnswerError(Exception):
    """The world's event loop did not answer a read of the guard within `PORTAL_DEADLINE_S`."""


def install(monkeypatch: pytest.MonkeyPatch, portal: Any = None) -> Guard:
    """Replace every process starter, the foreign timer and a watchdog that is not `off` with a fake that fails the test; returns the `Guard`."""
    guard = Guard(portal)
    main_thread = threading.main_thread()

    def refuse(what: str, message: str) -> None:
        guard.called.append(what)
        if threading.current_thread() is main_thread:
            pytest.fail(message)
        raise StartRefusedError(
            message
        )  # an ordinary error (a BaseException would leave a portal waiting); the test fails at its end on the record

    def process(name: str) -> Callable[..., Any]:
        def fake(*args: Any, **kwargs: Any) -> Any:
            refuse(name, f"{name} was called: a test must never start a process, an agent or herdr")

        return fake

    owners: dict[str, Any] = {
        "subprocess": subprocess,
        "os": os,
        "asyncio": asyncio,
        "crewhub_loops.domain.desktop_trust": desktop_trust,
    }
    for name in PROCESS_STARTERS:
        target, _, attr = name.rpartition(".")
        monkeypatch.setattr(owners[target], attr, process(name))

    real_timer_start = threading.Timer.start

    def timer_start(self: threading.Timer) -> None:
        if (
            self.function is not reader_log.flush
        ):  # the viewer keys' read-count flush: the one timer of the test world
            refuse(
                f"timer {callable_name(self.function)}",
                f"a timer was started for {callable_name(self.function)}",
            )
        real_timer_start(self)

    monkeypatch.setattr(threading.Timer, "start", timer_start)

    def watchdog_start(self: Watchdog) -> None:
        if (
            self.cfg.mode != "off"
        ):  # the app calls start() at boot; in mode `off` it returns before it starts a thread
            refuse(
                "watchdog", "the watchdog (the scheduled-task sweep and its fast loop) was started"
            )

    monkeypatch.setattr(Watchdog, "start", watchdog_start)
    return guard
