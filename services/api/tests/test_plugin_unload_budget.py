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


def test_deployment_reader_contract_preserves_both_lines_and_the_skip_rule():
    guide = (Path(__file__).resolve().parents[3] / "docs/plugins.md").read_text(encoding="utf-8")
    assert "unload: done N of M; timed_out K; errors E" in guide
    expected = """Line 1 keeps its format. From now on its failures field does NOT count unload failures; those are in line 2 (errors E).

The deployer's reader judges CLEAN = line 1 clean AND line 2 with timed_out 0 and errors 0.

A missing line 2 is an ALARM.

N + K not equal to M (without an explicit rule for skipped callbacks) is a FAIL.

N + K = M, except when E > 0: then N + K may be smaller than M, because SDK 1 callbacks after a failure in the same plugin are skipped. N + K > M is always FAIL; N + K < M with E = 0 is FAIL. CLEAN = line 1 clean AND timed_out 0 AND errors 0.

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


async def test_daemon_and_both_sdks_share_two_seconds_and_errors_are_in_the_second_line(
    world, monkeypatch, caplog
):
    def thread(*, target, daemon):
        assert daemon
        return SimpleNamespace(start=target)

    monkeypatch.setattr(loader, "threading", SimpleNamespace(Thread=thread))
    legacy = object.__new__(loader.PluginContext)
    legacy.undo = [lambda: world.seen.append("first"), lambda: world.seen.append("second")]
    world.registry.installed["legacy"] = SimpleNamespace(context=legacy)
    await world.life.close(deadline=14.0)
    assert world.life.workers_stopped()
    assert world.seen == [("timers", 12.0), "second", "first", "dependent", "base"]
    assert caplog.messages == [
        world.line,
        "hooks: on_unload: dependent raised (ValueError)",
        "unload: done 4 of 4; timed_out 0; errors 1",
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


@pytest.fixture
def legacy(world, monkeypatch):
    def thread(*, target, daemon):
        assert daemon
        return SimpleNamespace(start=target)

    monkeypatch.setattr(loader, "threading", SimpleNamespace(Thread=thread))
    world.registry.unload_registered = None
    world.registry.progress.total = 0
    ctx = object.__new__(loader.PluginContext)
    ctx.undo = []
    world.registry.installed["legacy"] = SimpleNamespace(context=ctx)
    return ctx


async def test_a_timer_undo_registered_during_drain_is_budgeted(world, legacy, monkeypatch, caplog):
    def schedule(*, target, daemon):
        assert daemon

        def start():
            world.seen.append("worker")
            target()

        return SimpleNamespace(start=start)

    async def drain(reg, *, deadline):
        legacy.on_unload(lambda: world.seen.append("drained"))
        return True

    monkeypatch.setattr(loader, "threading", SimpleNamespace(Thread=schedule))
    monkeypatch.setattr(loader, "stop_plugin_timers", drain)
    await world.life.close()
    assert world.seen == ["worker", "drained"]
    assert caplog.messages[-1] == "unload: done 1 of 1; timed_out 0; errors 0"


async def test_late_registration_cannot_enter_the_empty_inline_batch(
    world, legacy, monkeypatch, caplog
):
    original = loader.unload_plugins

    def late(registry):
        legacy.on_unload(lambda: pytest.fail("unbudgeted callback"))
        original(registry)

    monkeypatch.setattr(loader, "unload_plugins", late)
    await world.life.close()
    assert caplog.messages == [world.line, "unload: done 0 of 0; timed_out 0; errors 0"]


async def test_a_broken_undo_list_does_not_skip_drain_or_reporting(world, legacy, caplog):
    legacy.undo = legacy.on_unload(lambda: None)
    await world.life.close()
    await world.life.close()
    assert world.seen == [("timers", 12.0)]
    assert caplog.messages == [
        world.line,
        "plugin unload list invalid (TypeError)",
        "unload: done 0 of 0; timed_out 0; errors 1",
    ]


async def test_an_sdk1_failure_skips_only_that_plugins_remaining_undos(world, legacy, caplog):
    def bad():
        raise ValueError("private detail")

    legacy.undo = [lambda: pytest.fail("skipped"), bad]
    other = object.__new__(loader.PluginContext)
    other.undo = [lambda: world.seen.append("other")]
    world.registry.installed["next"] = SimpleNamespace(context=other)
    with pytest.raises(ValueError):
        await world.life.close()
    assert world.seen == [("timers", 12.0), "other"]
    assert caplog.messages == [world.line, "unload: done 2 of 3; timed_out 0; errors 1"]


async def test_an_awaitable_is_closed_and_counted_as_a_failed_return(world, legacy, caplog):
    async def async_cleanup():
        pytest.fail("never awaited")

    result = async_cleanup()
    try:
        legacy.on_unload(lambda: result)
        await world.life.close()
        assert result.cr_frame is None
        assert caplog.messages[-1] == "unload: done 1 of 1; timed_out 0; errors 1"
    finally:
        result.close()
