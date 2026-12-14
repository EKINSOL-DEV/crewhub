"""CL-638: the close of a door world is bounded (`conftest.close_within`, called by `_DoorWorlds.close`): a close that never returns is reported, not waited for."""

import threading
from types import SimpleNamespace

import pytest

import conftest


def test_a_close_that_never_returns_is_given_up_and_one_that_ends_or_fails_is_not() -> None:
    release = threading.Event()
    assert conftest.close_within(release.wait, 0.02) is False  # still running after the limit
    release.set()  # the left thread ends by itself
    assert conftest.close_within(lambda: None, 1) is True
    failing = (
        conftest.close_within
    )  # an error of the close is raised to the caller, not lost in the thread
    try:
        failing(lambda: 1 / 0, 1)
    except ZeroDivisionError:
        return
    raise AssertionError("the error of the close was lost")


def test_a_world_given_up_is_recorded_before_the_next_one_is_closed_even_when_that_one_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Outside review r2 on #1323: a module with several world settings; world A's close times out, then world B's close RAISES. A must already be recorded, so the next module's setup stops the run naming A."""
    closed: list[str] = []

    def world(name: str, outcome: object) -> SimpleNamespace:
        def close(_seconds: float) -> bool:
            closed.append(name)
            if isinstance(outcome, BaseException):
                raise outcome
            return bool(outcome)

        return SimpleNamespace(close=close)

    worlds = conftest._DoorWorlds(
        SimpleNamespace(module=SimpleNamespace(__name__="test_two_settings")), None
    )  # noqa: SLF001
    worlds.worlds = {"a": world("a", False), "b": world("b", RuntimeError("b broke"))}
    monkeypatch.setattr(conftest, "_abandoned_worlds", [])
    with pytest.raises(pytest.fail.Exception, match="World\\(s\\): a"):
        worlds.close()
    assert closed == ["a", "b"]  # B was still closed after A was given up
    assert conftest._abandoned_worlds == ["test_two_settings (a)"]  # noqa: SLF001
    with pytest.raises(pytest.exit.Exception, match=r"test_two_settings \(a\)"):
        conftest.pytest_runtest_setup(SimpleNamespace(nodeid="tests/fake.py::the_next_module"))
    worlds.worlds = {"b": world("b", RuntimeError("b broke"))}
    with pytest.raises(
        RuntimeError, match="b broke"
    ):  # no world given up: the error of the close itself goes on
        worlds.close()


def test_a_test_with_no_door_world_runs_the_products_own_pane_sweep() -> None:
    """CL-641: the sweep gate belongs to the door world (installed when the first one is built, put back when the last closes); this module has no world, so the product's own
    `pane_service.sweep` is what a test sees, with no shared lock."""
    from crewhub_loops.domain import pane_service

    assert conftest._sweep_worlds[0] == 0  # noqa: SLF001
    assert pane_service.sweep is conftest._original_sweep  # noqa: SLF001


def test_a_world_whose_close_fails_early_still_puts_the_sweep_gate_back() -> None:
    """CL-641 (outside review r1): the recorder's lookup and stop come first in `close`; if they raise, the world count must still go down, or later modules keep the wrapper."""
    from crewhub_loops.domain import pane_service

    before = conftest._sweep_worlds[0]  # noqa: SLF001
    conftest._gate_sweeps()  # noqa: SLF001  (a world's start)
    world = SimpleNamespace(
        _gated=True, app=SimpleNamespace(state=SimpleNamespace())
    )  # no `chl`: the lookup raises
    with pytest.raises(AttributeError):
        conftest._DoorWorld.close(world, 1)  # noqa: SLF001
    assert conftest._sweep_worlds[0] == before and world._gated is False  # noqa: SLF001
    assert before > 0 or pane_service.sweep is conftest._original_sweep  # noqa: SLF001
