"""CL-634: the shared door guard (`_door_guard` in conftest.py, tests/nothing_starts.py) bites. THREAT MODEL: honest mistakes of a builder, not a hostile test.
Each case makes the mistake and shows the guard names it; the case then undoes it, so the guard's own check at the end of the test passes."""

import asyncio
import subprocess
import threading
import time

import pytest

import crewhub_loops.api.routers.auth as auth_routes
import nothing_starts


def test_a_process_starter_fails_the_test(_door_guard) -> None:  # type: ignore[no-untyped-def]
    """`subprocess.run` (and with it `Popen`, `os.system` ... see `PROCESS_STARTERS`) is a fake that fails the test and is recorded."""
    with pytest.raises(pytest.fail.Exception):
        subprocess.run(["true"], check=False)
    assert _door_guard.called == ["subprocess.run"]
    _door_guard.called.clear()  # taken, so the check at the end of this test passes


def test_a_thread_left_running_is_named(real_door, _door_guard) -> None:  # type: ignore[no-untyped-def]
    release = threading.Event()
    thread = threading.Thread(target=release.wait)
    thread.start()
    try:
        assert _door_guard.leftover() == ["thread threading.Event.wait"]
    finally:
        release.set()
        thread.join(5)
    assert _door_guard.leftover() == []


def test_a_task_left_running_is_named(real_door, _door_guard) -> None:  # type: ignore[no-untyped-def]
    async def lingering() -> None:
        await asyncio.sleep(60)

    # in a list: `portal.call` would await a bare task
    [task] = real_door.portal.call(lambda: [asyncio.get_running_loop().create_task(lingering())])
    try:
        left = _door_guard.leftover()
        assert len(left) == 1 and left[0].startswith("task ") and left[0].endswith("lingering"), (
            left
        )
    finally:
        real_door.portal.call(task.cancel)
        real_door.portal.call(asyncio.sleep, 0.01)  # the loop runs the cancellation
    assert _door_guard.leftover() == []


def test_a_task_the_portal_carries_is_named_by_the_coroutine_it_wraps(
    real_door, _door_guard
) -> None:  # type: ignore[no-untyped-def]
    """`portal.start_task_soon(f)` runs `f` inside anyio's `_call_func`: the leftover is named `f`, not the carrier."""

    async def lingering() -> None:
        await asyncio.sleep(60)

    future = real_door.portal.start_task_soon(lingering)
    try:
        left = _door_guard.leftover()
        assert len(left) == 1 and left[0].startswith("task ") and left[0].endswith("lingering"), (
            left
        )
    finally:
        future.cancel()
        real_door.portal.call(asyncio.sleep, 0.01)
    assert _door_guard.leftover() == []


def test_an_executor_job_left_queued_is_counted_and_not_taken_out(
    real_door, _door_guard, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    """The device-login pool has ONE worker: a job that holds it and a second one behind it, which stays queued. The guard only COUNTS (a guard must not change
    behaviour): the queued job is still there afterwards and still runs."""
    monkeypatch.setattr(nothing_starts, "BUSY_GRACE_S", 0.01)
    release = threading.Event()
    pool = auth_routes._TRUSTED_POOL  # noqa: SLF001
    running = pool.submit(release.wait)
    ran = []
    queued = pool.submit(lambda: ran.append("it ran"))
    try:
        left = _door_guard.leftover()
        assert "queued 1 jobs in the device-login pool" in left, left
        assert pool._work_queue.qsize() == 1  # noqa: SLF001  (still waiting: nothing was drained)
    finally:
        release.set()
        running.result(5)
        queued.result(5)
    assert ran == ["it ran"]
    assert _door_guard.leftover() == []


def test_a_pool_job_that_started_and_is_still_running_is_named(
    real_door, _door_guard, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    """The queue is EMPTY once a worker has taken the job: the guard reads the worker's stack. Busy is a leftover; idle (the job done) is fine, with the
    worker still alive."""
    monkeypatch.setattr(
        nothing_starts, "BUSY_GRACE_S", 0.01
    )  # a job that is really still running is reported after this
    release, started = threading.Event(), threading.Event()
    pool = auth_routes._TRUSTED_POOL  # noqa: SLF001

    def holding() -> None:
        started.set()
        release.wait()

    job = pool.submit(holding)
    assert started.wait(5)
    try:
        assert _door_guard.leftover() == [
            f"running job {__name__}.test_a_pool_job_that_started_and_is_still_running_is_named.<locals>.holding (in a pool worker)"
        ]
    finally:
        release.set()
        job.result(5)
    deadline = time.monotonic() + 5
    while (
        _door_guard.leftover() and time.monotonic() < deadline
    ):  # the worker returns to its queue a moment after the result
        time.sleep(0.001)
    assert _door_guard.leftover() == []  # idle workers are fine


def test_a_thread_a_pool_job_starts_and_that_ends_within_the_grace_is_still_caught(
    real_door, _door_guard
) -> None:  # type: ignore[no-untyped-def]
    """A pool job that starts a thread after the guard saw it busy and then finishes while the guard waits: the threads are listed AFTER the wait."""
    release, started = threading.Event(), threading.Event()
    pool = auth_routes._TRUSTED_POOL  # noqa: SLF001
    holder: list[threading.Thread] = []

    def starts_a_thread() -> None:
        started.set()
        time.sleep(0.01)  # still running when the guard first looks
        thread = threading.Thread(target=release.wait)
        thread.start()
        holder.append(thread)

    job = pool.submit(starts_a_thread)
    assert started.wait(5)
    try:
        left = _door_guard.leftover()
        assert "thread threading.Event.wait" in left, left
    finally:
        job.result(5)
        release.set()
        for thread in holder:
            thread.join(5)
    assert _door_guard.leftover() == []


def test_a_thread_left_by_a_test_without_a_world_is_named(_door_guard) -> None:  # type: ignore[no-untyped-def]
    """No `real_door` here: the thread and pool checks still run (only the task check needs the world's loop)."""
    release = threading.Event()
    thread = threading.Thread(target=release.wait)
    thread.start()
    try:
        assert _door_guard.leftover() == ["thread threading.Event.wait"]
    finally:
        release.set()
        thread.join(5)
    assert _door_guard.leftover() == []


def test_a_loop_the_test_blocked_fails_with_a_message_not_a_hang(
    real_door, _door_guard, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    release = threading.Event()
    blocked = real_door.portal.start_task_soon(
        release.wait
    )  # a sync function that blocks the loop's thread
    try:
        # Only the deliberate stall needs a short deadline. Check recovery at normal speed.
        with monkeypatch.context() as stalled:
            stalled.setattr(nothing_starts, "PORTAL_DEADLINE_S", 0.02)
            assert _door_guard.leftover() == [nothing_starts.LOOP_DID_NOT_ANSWER]
    finally:
        release.set()
        blocked.result(5)
    assert _door_guard.leftover() == []


def test_a_thread_is_named_by_the_run_it_executes(_door_guard) -> None:  # type: ignore[no-untyped-def]
    """A target, a `Thread` subclass' own `run`, and a `Timer` (which runs its function) are each named by what they run."""
    release = threading.Event()

    class Held(threading.Thread):
        def run(self) -> None:
            release.wait()

    assert nothing_starts.thread_name(Held()).endswith("Held.run")
    assert (
        nothing_starts.thread_name(threading.Thread(target=release.wait)) == "threading.Event.wait"
    )
    assert nothing_starts.thread_name(threading.Timer(1, release.wait)) == "threading.Event.wait"
