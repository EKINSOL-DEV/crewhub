"""CL-858 S7: the plugins' life behind one port of two methods (`PluginLifecycle`): the order, that
`close` runs once, and that a step that raises never keeps the next one (nor the shutdown) from
running. In memory, with fakes for the four steps."""

import asyncio
import logging
from typing import Any

import pytest

from crewhub_loops.plugins import loader
from crewhub_loops.plugins.loader import PluginLifecycle


def test_the_lifecycle_opens_in_order_closes_once_and_never_lets_a_step_stop_the_next(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    steps: list[str] = []
    registry: Any = object()

    def setup(app: Any, state: Any) -> Any:
        steps.append("setup")
        return registry

    async def stop(reg: Any) -> None:
        assert reg is registry
        steps.append("stop timers")
        raise RuntimeError("a timer would not stop")

    def unload(reg: Any) -> None:
        assert reg is registry
        steps.append("undos")
        raise ValueError("an undo raised")

    monkeypatch.setattr(loader, "setup_plugins", setup)
    monkeypatch.setattr(loader, "stop_plugin_timers", stop)
    monkeypatch.setattr(loader, "unload_plugins", unload)
    life = PluginLifecycle(lambda reg: steps.append("start timers") if reg is registry else None)

    assert asyncio.run(life.close()) is None and steps == []  # nothing opened: nothing to close
    assert life.open(object(), object()) is registry  # type: ignore[arg-type]
    assert steps == ["setup", "start timers"]
    with caplog.at_level(logging.WARNING, logger=loader.log.name):
        asyncio.run(life.close())  # both steps raise: logged by class, the second still ran
    assert steps[2:] == ["stop timers", "undos"]
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in said and "ValueError" in said
    assert "would not stop" not in said and "an undo raised" not in said  # class names only
    asyncio.run(life.close())  # idempotent
    assert steps[2:] == ["stop timers", "undos"]
