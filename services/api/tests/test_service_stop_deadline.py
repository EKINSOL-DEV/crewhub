"""Shutdown probes share one clock. No system tools or live process checks."""

import subprocess

import pytest
import service_update

from test_service_commands import fake_tools  # noqa: F401
from test_service_update import World, service_cmd


@pytest.fixture(autouse=True)
def forbid_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kw: object) -> None:
        pytest.fail("the shutdown test tried to start a real process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setenv("PATH", "/untrusted")


def test_mac_stop_shares_one_deadline_across_all_labels_state_and_ps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    waits = []
    durations = iter([8, 11, 9.875])

    def run(argv: list[str], *, timeout: float, **_kw: object) -> subprocess.CompletedProcess[str]:
        assert argv[:2] == ["/bin/launchctl", "print"]
        waits.append(timeout)
        world.sleep(next(durations))
        return subprocess.CompletedProcess(argv, 113, "", "")

    def read(argv: list[str], limit: int, deadline_s: float) -> str:
        assert argv == ["/bin/ps", "-o", "lstart=,command=", "-p", "101"]
        waits.append(deadline_s)
        world.sleep(1)
        return "still the old launcher"

    monkeypatch.setattr(service_cmd, "_read_bounded", read)
    deps = world.deps(platform="darwin", run=run, unit_state=None, pid_alive=lambda _: True)
    lay = service_cmd.layout_of(deps)
    with pytest.raises(service_cmd.Refused, match="did not stop within 30 s"):
        service_cmd._mac_wait_stopped(
            deps, lay, [lay.names.jobs[0], lay.names.server], (101, "still the old launcher")
        )
    assert waits == [30, 22, 11, 1.125]
    assert world.clock[0] == 30  # even the final sleep had only 0.125 s left


def test_mac_stop_aborts_when_a_launchctl_print_uses_the_remaining_time() -> None:
    world = World()
    waits = []

    def run(argv: list[str], *, timeout: float, **_kw: object) -> subprocess.CompletedProcess[str]:
        assert argv[:2] == ["/bin/launchctl", "print"]
        waits.append(timeout)
        if len(waits) == 1:
            world.sleep(29.5)
            return subprocess.CompletedProcess(argv, 113, "", "")
        world.sleep(timeout)
        raise subprocess.TimeoutExpired(argv, timeout)

    deps = world.deps(platform="darwin", run=run)
    lay = service_cmd.layout_of(deps)
    with pytest.raises(service_cmd.Refused, match="did not stop within 30 s"):
        service_cmd._mac_wait_stopped(deps, lay, [lay.names.jobs[0], lay.names.server], None)
    assert waits == [30, 0.5]
    assert world.clock[0] == 30


@pytest.mark.parametrize(
    ("platform", "ps", "manager"),
    [("darwin", "/bin/ps", "/bin/launchctl"), ("linux", "/usr/bin/ps", "/usr/bin/systemctl")],
)
def test_update_checks_the_same_process_with_system_ps_and_the_remaining_budget(
    monkeypatch: pytest.MonkeyPatch, platform: str, ps: str, manager: str
) -> None:
    world = World()
    waits = []

    def read(argv: list[str], limit: int, deadline_s: float) -> str:
        assert argv == [ps, "-o", "lstart=,command=", "-p", "101"]
        waits.append(deadline_s)
        if world.clock[0]:
            world.sleep(3.625)
        return "old launcher"

    def run(argv: list[str], *, timeout: float, **_kw: object) -> subprocess.CompletedProcess[str]:
        assert argv[0] == manager
        waits.append(timeout)
        world.sleep(26.25)
        return subprocess.CompletedProcess(argv, 113, "inactive", "")

    monkeypatch.setattr(service_cmd, "_read_bounded", read)
    deps = world.deps(
        platform=platform,
        run=run,
        unit_state=None,
        unit_pid=lambda _: 101,
        pid_alive=lambda _: True,
    )
    lay = service_cmd.layout_of(deps)
    own = service_update._capture_own(deps, lay)
    assert own == (101, "old launcher")
    assert not service_update._wait_own_gone(deps, lay, own)
    assert world.clock[0] == 30
    with pytest.raises(subprocess.TimeoutExpired):
        deps.pid_identity(101, deadline=30)
    assert waits == [10, 30, 3.75]


def test_probes_without_a_deadline_still_accept_one_argument_callbacks() -> None:
    deps = World().deps(
        unit_state=lambda _: "inactive", pid_alive=lambda _: True, pid_identity=lambda _: "new"
    )
    assert service_update._own_gone(deps, service_cmd.layout_of(deps), (101, "old"))
