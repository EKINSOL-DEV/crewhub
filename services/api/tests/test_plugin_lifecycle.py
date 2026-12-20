"""CL-858 S7: the plugins' life behind one port of two methods (`PluginLifecycle`) is exactly the
calls the lifespan made before: the order, what propagates from each step (and that the steps after
it do not run), that `close` runs once and that it does nothing after a start that failed. In
memory, with fakes for the four steps."""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.plugins import loader
from crewhub_loops.plugins.loader import PluginLifecycle


class _World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, fail: str = "") -> None:
        self.steps: list[str] = []
        self.registry = loader.PluginRegistry()
        world = self

        def step(name: str) -> None:
            world.steps.append(name)
            if name == fail:
                raise RuntimeError(name)

        def setup(app: Any, state: Any) -> Any:
            step("setup")
            return world.registry

        async def stop(reg: Any, *, deadline: float) -> None:
            assert reg is world.registry
            assert deadline == reg.progress.deadline
            step("stop timers")

        def unload(reg: Any) -> None:
            assert reg is world.registry
            step("undos")

        monkeypatch.setattr(loader, "setup_plugins", setup)
        monkeypatch.setattr(loader, "stop_plugin_timers", stop)
        monkeypatch.setattr(loader, "unload_plugins", unload)
        self.life = PluginLifecycle(lambda reg: step("start timers"))

    def open(self) -> Any:
        return self.life.open(object(), SimpleNamespace(services={}))  # type: ignore[arg-type]

    def close(self) -> None:
        asyncio.run(self.life.close())


def test_the_lifecycle_opens_and_closes_in_order_and_closes_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _World(monkeypatch)
    world.close()
    assert world.steps == []  # nothing opened: nothing to close
    assert world.open() is world.registry
    assert world.steps == ["setup", "start timers"]
    world.close()
    world.close()  # a second close does nothing
    assert world.steps[2:] == ["stop timers", "undos"]


@pytest.mark.parametrize("failing", ["setup", "start timers"])
def test_a_start_that_fails_propagates_and_leaves_nothing_to_close(
    monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    world = _World(monkeypatch, fail=failing)
    with pytest.raises(RuntimeError, match=failing):
        world.open()
    world.close()  # as documented: a no-op
    assert world.steps == (["setup"] if failing == "setup" else ["setup", "start timers"])


def test_a_timer_stop_that_raises_propagates_and_the_undos_do_not_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _World(monkeypatch, fail="stop timers")
    world.open()
    with pytest.raises(RuntimeError, match="stop timers"):
        world.close()
    assert world.steps[2:] == ["stop timers"]


def test_an_undo_that_raises_propagates_after_the_timers_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _World(monkeypatch, fail="undos")
    world.open()
    with pytest.raises(RuntimeError, match="undos"):
        world.close()
    assert world.steps[2:] == ["stop timers", "undos"]
