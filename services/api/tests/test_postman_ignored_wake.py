"""CL-925: on 21/12 the postman lane ignored its wake-ups; the 20 oldest deliveries filled the watcher's window and nothing went out for a day. The real watcher
with a fake clock; the queue, the lane and `deliver next` are fakes in memory."""

from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

WATCH = Path(__file__).resolve().parents[3] / "scripts" / "postman-watch"


class World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, waiting: int) -> None:
        loader = SourceFileLoader("postman_watch_ignored", str(WATCH))
        spec = spec_from_loader(loader.name, loader)
        assert spec is not None
        self.watch = module_from_spec(spec)
        loader.exec_module(self.watch)
        monkeypatch.setenv("POSTMAN_WATCH_STATE", str(tmp_path / "state.json"))
        self.queue = [f"dl_{n}" for n in range(waiting)]
        self.status, self.woken, self.delivered = "idle", 0, list[str]()
        self.nudger = self.start()

    def start(self) -> Any:
        def oldest(_method: str, _path: str) -> dict[str, Any]:
            return {"deliveries": [{"id": i} for i in self.queue[:20]]}

        def wake(*_: Any) -> Any:
            self.woken += 1
            return SimpleNamespace(returncode=0)

        client = SimpleNamespace(
            herdr_agent_status=lambda *_: self.status,
            HerdrDown=OSError,
            run_herdr=wake,
            _herdr_timeout=lambda *_: 1.0,
            MAX_DELIVER_LIMIT=5,
        )
        nudger = self.watch.Nudger(client, SimpleNamespace(request=oldest), "s")
        nudger._run_delivery = self.deliver_next
        return nudger

    def deliver_next(self, _reason: str | None) -> list[dict[str, str]]:
        taken, self.queue = self.queue[:5], self.queue[5:]
        self.delivered += taken
        return [{"deliveryId": i} for i in taken]


def test_the_watcher_delivers_what_an_idle_postman_left_also_behind_a_full_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = World(monkeypatch, tmp_path, waiting=23)
    everything = list(world.queue)
    world.nudger.tick(0.0)
    world.nudger = world.start()  # a restart in between: the wake-up is remembered, not repeated
    world.nudger.tick(10.0)
    assert world.nudger.deadline() == 70.0
    world.nudger.tick(129.0)
    assert (world.woken, world.delivered) == (1, [])
    assert world.nudger.deadline() == 130.0
    world.nudger.tick(130.0)
    assert (world.woken, world.delivered) == (1, everything)


def test_a_postman_that_works_is_left_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = World(monkeypatch, tmp_path, waiting=2)
    world.nudger.tick(0.0)
    world.status = "working"
    world.nudger.tick(200.0)
    world.queue = ["dl_new"]  # it took both; it was never woken for this one
    world.nudger.tick(300.0)
    world.status = "idle"
    world.nudger.tick(510.0)
    assert (world.woken, world.delivered) == (2, [])
