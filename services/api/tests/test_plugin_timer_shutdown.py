"""Drain plugin callbacks on one shutdown budget, using an in-memory clock and worker."""

import asyncio
from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import role_asks
from crewhub_loops.plugins import loader


@pytest.fixture
async def worker(monkeypatch):
    """Keep the real timer loop and future. Let the test decide when the worker runs."""
    loop = asyncio.get_running_loop()
    starts = []

    def forbidden(*args, **kwargs):
        pytest.fail("a plugin timer used the default executor")

    def thread(*, target, daemon):
        assert daemon
        return SimpleNamespace(start=lambda: starts.append(target))

    monkeypatch.setattr(loop, "run_in_executor", forbidden)
    monkeypatch.setattr(loader, "threading", SimpleNamespace(Thread=thread))
    return starts


async def test_failure_logs_just_the_class_and_the_next_tick_still_runs(
    worker, monkeypatch, caplog
):
    runs = []
    delays = []

    def callback():
        runs.append("started")
        if len(runs) == 1:
            raise RuntimeError("private detail")

    timer = loader._Timer("example", 60, callback)

    async def tick(waiter, timeout):
        waiter.close()
        assert len(delays) < 3
        delays.append(timeout)
        if len(delays) == 3:
            timer.stop.set()  # a stop racing the next tick wins
        asyncio.get_running_loop().call_soon(lambda: worker and worker.pop()())
        raise TimeoutError

    monkeypatch.setattr(asyncio, "wait_for", tick)
    await loader._timer_loop(timer)
    assert delays == [5, 60, 60] and len(runs) == 2 and not worker
    assert timer.inflight is None
    assert caplog.messages == ["plugin example: a timer function failed (RuntimeError)"]


@pytest.mark.parametrize(
    "fault, said",
    [
        (role_asks.no_role("comment.create"), "ApiError: no role allows comment.create"),
        (role_asks.no_role("comment.create", "left"), "ApiError: no role allows comment.create"),
        (ApiError("forbidden", "private detail", {"reason": "no_role", "action": "x"}), "ApiError"),
        (ApiError("forbidden", "private detail", {"reason": "no_role"}), "ApiError"),
        (ApiError("forbidden", "private detail"), "ApiError"),
    ],
)
async def test_a_timer_that_a_role_refuses_says_so_and_never_the_text(worker, caplog, fault, said):
    def callback():
        raise fault

    completion = loader._timer_worker(loader._Timer("example", 60, callback))
    worker.pop()()
    await completion.future
    assert caplog.messages == [f"plugin example: a timer function failed ({said})"]


@pytest.mark.parametrize("deadline, waits", [(None, [1.0]), (99, [1.0]), (10.25, [0.25]), (10, [])])
async def test_the_drain_shares_one_budget_and_keeps_late_workers_visible(
    deadline, waits, monkeypatch, caplog
):
    timers = [loader._Timer(name, 60, lambda: None) for name in ("first", "second")]
    registry = loader.PluginRegistry(timers=timers)
    pending = [loader._WorkerCompletion() for _ in timers]
    for timer, completion in zip(timers, pending, strict=True):
        timer.inflight = completion
    seen = []

    async def drain(running, *, timeout):
        assert running == [completion.future for completion in pending]
        assert all(timer.stop.is_set() for timer in timers)
        seen.append(timeout)
        return set(), set(running)

    monkeypatch.setattr(loader, "time", SimpleNamespace(monotonic=lambda: 10.0))
    monkeypatch.setattr(asyncio, "wait", drain)
    assert not await loader.stop_plugin_timers(registry, deadline=deadline)
    assert not registry.timers and registry.abandoned_timers == pending
    pending[0].finish()
    assert not await loader.stop_plugin_timers(registry)
    assert registry.abandoned_timers == [pending[1]]
    pending[1].finish()
    assert await loader.stop_plugin_timers(registry)
    assert not registry.abandoned_timers and seen == waits
    assert caplog.messages == ["plugin timer shutdown timed out (TimeoutError)"]


async def test_a_worker_that_finishes_in_the_budget_allows_close(monkeypatch, caplog):
    timer = loader._Timer("example", 60, lambda: None)
    timer.inflight = loader._WorkerCompletion()
    registry = loader.PluginRegistry(timers=[timer])

    async def drain(running, *, timeout):
        assert timer.stop.is_set() and 0 < timeout <= 1
        timer.inflight.finish()
        return set(), set(running)  # the loop has not delivered the completion yet

    monkeypatch.setattr(asyncio, "wait", drain)
    assert await loader.stop_plugin_timers(registry)
    assert not registry.abandoned_timers and not caplog.messages


async def test_cancelling_the_timer_does_not_cancel_its_worker_or_start_late_work(
    worker, monkeypatch
):
    loop = asyncio.get_running_loop()
    submitted = loop.create_future()
    calls = []
    timer = loader._Timer("example", 60, lambda: calls.append("started"))

    async def tick(waiter, timeout):
        waiter.close()
        submitted.set_result(None)
        raise TimeoutError

    monkeypatch.setattr(asyncio, "wait_for", tick)
    timer.task = loop.create_task(loader._timer_loop(timer))
    await submitted
    registry = loader.PluginRegistry(timers=[timer])
    assert not await loader.stop_plugin_timers(registry, deadline=0)
    with pytest.raises(asyncio.CancelledError):
        await timer.task
    (completion,) = registry.abandoned_timers
    assert not completion.done() and not completion.future.done()
    worker.pop()()
    await completion.future
    assert not calls and await loader.stop_plugin_timers(registry)


async def test_database_can_close_after_the_callback_returns_before_the_loop_wakes(
    worker, monkeypatch
):
    life = loader.PluginLifecycle(lambda registry: None)
    life._closing = loader.PluginRegistry()
    decisions = []
    timer = loader._Timer("example", 60, lambda: decisions.append(life.workers_stopped()))
    completion = loader._timer_worker(timer)
    life._closing.abandoned_timers.append(completion)
    posted = []
    monkeypatch.setattr(asyncio.get_running_loop(), "call_soon_threadsafe", posted.append)
    worker.pop()()
    assert decisions == [False]  # still using the database inside the callback
    assert posted and not completion.future.done()
    assert life.workers_stopped()


async def test_a_late_worker_can_finish_after_the_loop_closed(worker, monkeypatch):
    calls = []

    def callback():
        calls.append("ran")
        raise ValueError("private detail")

    def closed(*args):
        calls.append("closed")
        raise RuntimeError("Event loop is closed")

    timer = loader._Timer("example", 60, callback)
    loader._timer_worker(timer)
    monkeypatch.setattr(asyncio.get_running_loop(), "call_soon_threadsafe", closed)
    worker.pop()()
    assert calls == ["ran", "closed"]
