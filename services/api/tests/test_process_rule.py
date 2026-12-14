"""CL-638: the process rule of `tests/conftest.py` (`PROCESS_MODULES`) BITES. This module is NOT on the list, so every start below is refused; what the rule recorded is taken
back with `conftest._take_process_starts()` (a recorded start would fail the test at its teardown). The hooks are called by hand on stand-in items, as test_live_paths_guard does.
Nothing here can start a process even when the rule is broken: the programs are `/nonexistent/...`, and `os.fork` is tried only behind a fake."""

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import conftest

STARTERS = [
    "system", "posix_spawn", "posix_spawnp", "fork", "forkpty",
    *(f"spawn{kind}" for kind in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")),
    *(f"exec{kind}" for kind in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")),
]  # fmt: skip


@pytest.mark.parametrize("name", [name for name in STARTERS if hasattr(os, name)])
def test_every_way_to_start_a_process_is_held(name: str) -> None:
    assert getattr(getattr(os, name), "__process_rule__", False), (
        f"os.{name} is not behind the process rule"
    )


def test_a_start_by_a_module_not_on_the_list_is_refused_before_it_runs_and_recorded() -> None:
    with pytest.raises(AssertionError, match="test_process_rule started a process"):
        os.spawnv(
            os.P_WAIT, "/nonexistent/program", ["program"]
        )  # the child would fail to exec: nothing runs either way
    with pytest.raises(AssertionError, match="os.execv"):
        os.execv(
            "/nonexistent/program", ["program"]
        )  # an exec that worked would replace this process: it is refused first
    ran: list[str] = []
    forked = conftest._guarded("fork", lambda: ran.append("forked"))  # noqa: SLF001  (a fork is never tried for real)
    with pytest.raises(AssertionError, match="os.fork"):
        forked()
    assert ran == []
    recorded = conftest._take_process_starts()  # noqa: SLF001
    assert len(recorded) == 3 and all("test_process_rule" in line for line in recorded)


def test_a_module_on_the_list_may_start_one(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[str] = []
    forked = conftest._guarded("fork", lambda: ran.append("forked") or 0)  # noqa: SLF001
    monkeypatch.setattr(conftest, "_process_module", ["test_child_env"])
    assert forked() == 0 and ran == ["forked"]
    assert conftest._take_process_starts() == []  # noqa: SLF001


def test_a_start_while_a_module_is_imported_belongs_to_it_and_one_outside_any_module_is_judged_after_the_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Module:  # stands in for pytest.Module: only the path is read
        path = Path("test_imported_elsewhere.py")

    monkeypatch.setattr(pytest, "Module", Module)
    monkeypatch.setattr(
        conftest, "_process_module", ["test_process_rule"]
    )  # put back by monkeypatch
    ran: list[str] = []
    forked = conftest._guarded("fork", lambda: ran.append("forked"))  # noqa: SLF001
    conftest.pytest_collectstart(Module())
    with pytest.raises(AssertionError, match="test_imported_elsewhere started a process"):
        forked()
    conftest.pytest_collectreport(None)
    assert conftest._process_module[0] is None  # noqa: SLF001
    with pytest.raises(AssertionError, match="outside any test module"):
        forked()  # collection is over and the module is armed: a start nobody owns is judged
    monkeypatch.setattr(
        conftest, "_process_armed", [False]
    )  # before the first module: pytest's own set-up, xdist starting workers
    assert forked() is None and ran == ["forked"]
    assert len(conftest._take_process_starts()) == 2  # noqa: SLF001


def test_a_start_made_in_a_module_fixture_is_not_lost_when_the_next_test_starts_and_is_reported_at_a_teardown(
    request: pytest.FixtureRequest,
) -> None:
    stand_in = SimpleNamespace(nodeid="tests/fake.py::a_test")
    conftest._process_starts.append("test_fake started a process (true) ...")  # noqa: SLF001  (made while a module fixture was set up)
    try:
        conftest.pytest_runtest_setup(stand_in)  # a test starting must NOT clear it
        assert conftest._process_starts == ["test_fake started a process (true) ..."]  # noqa: SLF001
        wrapper = conftest.pytest_runtest_teardown(stand_in, None)
        next(wrapper)
        with pytest.raises(pytest.fail.Exception, match="test_fake started a process"):
            wrapper.send(None)
        assert conftest._process_starts == []  # noqa: SLF001
    finally:
        conftest.pytest_runtest_setup(request.node)


def test_a_start_after_the_last_teardown_is_handed_to_the_session_and_fails_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    conftest._process_starts.append("test_fake started a process (late)")  # noqa: SLF001
    worker = SimpleNamespace(config=SimpleNamespace(workeroutput={}), exitstatus=0)
    conftest.pytest_sessionfinish(worker, 0)  # an xdist worker hands it to the controller
    assert worker.config.workeroutput["process_held"] == ["test_fake started a process (late)"]
    conftest._process_from_workers.append("test_fake started a process (late)")  # noqa: SLF001  (what the controller got)
    controller = SimpleNamespace(config=SimpleNamespace(), exitstatus=0)
    conftest.pytest_sessionfinish(controller, 0)
    assert controller.exitstatus == pytest.ExitCode.TESTS_FAILED
    assert "after the last test" in capsys.readouterr().err
    assert conftest._process_from_workers == [] and conftest._process_starts == []  # noqa: SLF001


def test_no_module_is_started_while_a_given_up_world_may_still_be_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(conftest, "_abandoned_worlds", ["test_some_module (the default setting)"])
    with pytest.raises(pytest.exit.Exception, match="test_some_module"):
        conftest.pytest_runtest_setup(SimpleNamespace(nodeid="tests/fake.py::next_module"))
