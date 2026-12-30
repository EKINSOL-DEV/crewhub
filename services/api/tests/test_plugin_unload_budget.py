"""Shutdown with a deterministic clock and a worker that may never return."""

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from crewhub_loops.hooks import Dispatcher, Registration, Registry, dispatch, hookimpl
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins import hook_load, loader
from crewhub_loops.shutdown import ShutdownClock


def test_deployment_reader_contract_preserves_both_lines_and_accounting():
    guide = (Path(__file__).resolve().parents[3] / "docs/plugins.md").read_text(encoding="utf-8")
    assert "unload: done N of M; timed_out K; errors E" in guide
    expected = """Line 1 keeps its format. From now on its failures field does NOT count unload failures; those are in line 2 (errors E).

The deployer's reader judges CLEAN = line 1 clean AND line 2 with timed_out 0 and errors 0.

A missing line 2 is an ALARM.

Require `N + K = M`. A count mismatch fails the check.

A rejected awaitable counts in N and in E (closed if it is a coroutine)."""
    assert expected in guide


def test_drain_and_lifespan_cannot_restart_a_stop_clock() -> None:
    now = 3.0
    clock = ShutdownClock(now=lambda: now)
    assert clock.begin() == 7.0
    now += 3.25
    assert clock.begin() == 7.0 and clock.remaining() == 0.75
    now = 9.0
    assert clock.remaining() == 0.0


@pytest.fixture
def world(monkeypatch, caplog):
    seen = []
    now = SimpleNamespace(value=10.0, expire=False)
    clock = SimpleNamespace(monotonic=lambda: now.value)
    monkeypatch.setattr(loader, "time", clock)
    monkeypatch.setattr(dispatch, "time", clock)
    caplog.set_level(logging.INFO)

    @hookimpl("on_unload")
    def base():
        seen.append("base")

    @hookimpl("on_unload")
    def dependent():
        seen.append("dependent")
        if now.expire:
            now.value = 12.0
        raise ValueError("unpublished detail")

    table = Registry(SPECS)
    table.publish(
        [
            Registration("base", (base,), rank=0),
            Registration("dependent", (dependent,), rank=1),
        ]
    )
    dispatcher = Dispatcher(table)
    state = SimpleNamespace(services={"hooks": dispatcher})
    registry = loader.PluginRegistry()
    registry.unload_registered = hook_load.unloader(state.services, registry.progress)
    registry.report_observation = hook_load.report_observer(state.services)
    monkeypatch.setattr(loader, "setup_plugins", lambda app, state: registry)
    life = loader.PluginLifecycle(lambda registry: None)
    life.open(None, state)
    line = dispatcher.report_line()

    async def timers(reg, *, deadline):
        assert caplog.messages == [line]  # the ten original fields before any plugin wait
        seen.append(("timers", deadline))
        now.value += 0.25
        return True

    monkeypatch.setattr(loader, "stop_plugin_timers", timers)
    return SimpleNamespace(life=life, seen=seen, clock=now, registry=registry, line=line)


async def test_never_returning_worker_is_left_alone_and_a_late_return_starts_nothing(
    world, monkeypatch, caplog
):
    pending = loader._WorkerCompletion()
    monkeypatch.setattr(loader, "_unload_worker", lambda registry: pending)

    async def elapsed(workers, *, timeout):
        assert workers == [pending.future] and timeout == 0.5
        world.clock.value += timeout
        return set(), set(workers)

    monkeypatch.setattr(asyncio, "wait", elapsed)
    await world.life.close(deadline=10.75)
    await world.life.close()
    assert world.seen == [("timers", 10.75)]
    assert not world.life.workers_stopped() and not pending.future.cancelled()
    assert caplog.messages == [
        world.line,
        "plugin unload timed out (TimeoutError)",
        "unload: done 0 of 2; timed_out 2; errors 0",
    ]
    loader.unload_plugins(world.registry)
    assert world.seen == [("timers", 10.75)]
    pending.finish()
    assert not pending.future.done()  # the event loop has not delivered the wake-up
    assert world.life.workers_stopped()


async def test_daemon_has_two_seconds_and_errors_are_in_the_second_line(world, monkeypatch, caplog):
    def thread(*, target, daemon):
        assert daemon
        return SimpleNamespace(start=target)

    monkeypatch.setattr(loader, "threading", SimpleNamespace(Thread=thread))
    await world.life.close(deadline=14.0)
    assert world.life.workers_stopped()
    assert world.seen == [("timers", 12.0), "dependent", "base"]
    assert caplog.messages == [
        world.line,
        "hooks: on_unload: dependent raised (ValueError)",
        "unload: done 2 of 2; timed_out 0; errors 1",
    ]


async def test_no_worker_is_started_after_drain_uses_the_remaining_time(world, monkeypatch, caplog):
    monkeypatch.setattr(loader, "_unload_worker", lambda reg: pytest.fail("late worker"))
    await world.life.close(deadline=10.25)
    assert world.life.workers_stopped()
    assert world.seen == [("timers", 10.25)]
    assert caplog.messages[-1] == "unload: done 0 of 2; timed_out 2; errors 0"


def test_dispatch_checks_the_deadline_again_before_the_next_implementation(world):
    progress = world.registry.progress
    progress.deadline = 12.0
    world.clock.expire = True
    loader.unload_plugins(world.registry)
    assert world.seen == ["dependent"]
    assert (progress.done, progress.errors, progress.expired) == (0, 0, True)


async def test_empty_registry_does_not_start_a_worker(world, monkeypatch, caplog):
    monkeypatch.setattr(loader, "_unload_worker", lambda reg: pytest.fail("empty worker"))
    world.registry.progress.total = 0
    world.registry.unload_registered = None
    await world.life.close()
    await world.life.close()
    assert world.seen == [("timers", 12.0)]
    assert caplog.messages == [world.line, "unload: done 0 of 0; timed_out 0; errors 0"]


def test_a_returned_awaitable_is_closed_and_counted_as_a_failed_return():
    async def async_cleanup():
        pytest.fail("never awaited")

    result = async_cleanup()

    @hookimpl("on_unload")
    def cleanup():
        return result

    table = Registry(SPECS)
    table.publish([Registration("cleanup", (cleanup,))])
    services = {"hooks": Dispatcher(table)}
    hook_load.execute_unloads(services)
    progress = loader.PluginRegistry().progress
    try:
        assert hook_load.unloader(services, progress)() == 1
        assert result.cr_frame is None
        assert (progress.total, progress.done, progress.errors) == (1, 1, 1)
    finally:
        result.close()
