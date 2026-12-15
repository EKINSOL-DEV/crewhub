"""CL-536 (the owner's Mac update, 28/10): the update never claims a service runs without proof, and it does not mistake its OWN closing service for a foreign program. In memory: the update
world of test_service_update.py with the service's stop, its pid and its port faked to take a while.
Part 2: the own service still holds the port for a few seconds after the stop, then it is gone: the update waits for the own job and pid, THEN proves the port free, and goes on. A port
that stays held is named (pid and program) and the update restores the old release.
Part 1: the restore says 'the old release is running again' only when its health GET names the old release; where it never answers, the sentence is the honest one and the exit is not 0."""

import os
import signal

import pytest
import service_update

from test_service_commands import fake_tools  # noqa: F401  (autouse, as in test_service_update)
from test_service_update import OLD_RID, World, service_cmd

HOLDER = "pid 4711 (python3)"


def update(world: World, **over: object) -> tuple[int, list[str]]:
    said: list[str] = []
    return world.update_new(out=said.append, **over), said


def closing(world: World, until: float) -> dict[str, object]:
    """The own service as launchd shows it: its pid is known BEFORE the stop only (the job is unloaded at once: no pid, state inactive), and THAT process, with its identity, holds the port until the
    fake clock says `until`."""
    alive = lambda: world.clock[0] < until  # noqa: E731
    return {
        "unit_pid": lambda _u: 4242 if world.active else 0,
        "unit_state": lambda _u, deadline=None: "active" if world.active else "inactive",
        "pid_alive": lambda _p: alive(),
        "pid_identity": lambda _p, deadline=None: "Tue Oct 28 15:00:00 2026 python3 launcher",
        "ports_open": lambda _p: [8420] if alive() else [],
    }


@pytest.mark.parametrize(
    ("platform", "ready_at", "elapsed", "answered"),
    [("darwin", 82, 82, True), ("darwin", 96, 95, False), ("linux", 82, 60, False)],
)
def test_update_and_restore_allow_the_launcher_time_to_release_old_connections(
    platform: str, ready_at: int, elapsed: int, answered: bool
) -> None:
    world = World()
    deps = world.deps(
        platform=platform,
        health=lambda port: world.health(port) if world.clock[0] >= ready_at else None,
    )
    lay = service_cmd.layout_of(deps)
    assert service_update._answers(service_cmd, deps, lay, OLD_RID) is answered
    assert world.clock[0] == elapsed


def test_the_update_never_restarts_the_health_deadline_after_recording_success() -> None:
    world = World()

    def health(port: int) -> dict | None:
        assert world.journal()[-1]["phase"] != "done"
        return world.health(port) if world.clock[0] >= 59 else None

    assert world.update_new(health=health) == service_cmd.EXIT_OK
    assert world.clock[0] == 59 and world.journal()[-1]["phase"] == "done"


def test_the_update_waits_for_its_own_closing_service_and_never_claims_what_it_did_not_prove(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # part 2, the race (macOS shape): the job is unloaded at once but the process closes for 5 more seconds, holding its port; the update waits for THAT process, then goes on
    world = World()
    code, said = update(world, **closing(world, 5))
    assert code == 0 and world.pointer() == "v2" and world.clock[0] >= 5, said
    # a pid that was reused by another process (another identity) is not the service: gone
    world = World()
    reused = {**closing(world, 10_000), "ports_open": lambda _p: []}
    seen = iter(
        ["Tue Oct 28 15:00:00 2026 python3 launcher"] + ["Wed Oct 29 08:00:00 2026 other"] * 99
    )
    reused["pid_identity"] = lambda _p, deadline=None: next(seen)
    assert update(world, **reused)[0] == 0 and world.pointer() == "v2" and world.clock[0] < 5
    # a failed identity read (ps said nothing) is UNKNOWN, not gone: with the pid still alive the update keeps waiting, at the capture too
    world = World()
    code, said = update(
        world, **{**closing(world, 5), "pid_identity": lambda _p, deadline=None: None}
    )
    assert code == 0 and world.pointer() == "v2" and world.clock[0] >= 5, said
    world = World()
    reads = iter(
        ["Tue Oct 28 15:00:00 2026 python3 launcher"] + [None] * 999
    )  # read at the capture, then ps fails
    code, said = update(
        world, **{**closing(world, 5), "pid_identity": lambda _p, deadline=None: next(reads)}
    )
    assert code == 0 and world.pointer() == "v2" and world.clock[0] >= 5, said
    world = World()
    code, said = update(
        world, **{**closing(world, 10_000), "pid_identity": lambda _p, deadline=None: None}
    )
    assert code == 6 and world.pointer() == "v1" and world.clock[0] >= 30
    assert "the service did not stop within 30 s" in capsys.readouterr().err
    # the tool reader: a tool that stalls with its output open is cut at its deadline, its whole group killed and reaped; output is capped at 8 KB
    killed: list[tuple[int, int]] = []

    class Tool:
        pid = 31337

        def __init__(self, out: bytes) -> None:
            r, w = os.pipe()
            os.write(w, out)
            self.stdout = os.fdopen(r, "rb", buffering=0)
            self.w, self.waited = w, False  # the write end stays open: the pipe never ends

        def wait(self) -> int:
            self.waited = True
            os.close(self.w)
            return 0

    stalled, flood = Tool(b""), Tool(b"x" * 20_000)
    assert (
        service_cmd._read_bounded(
            ["ps"], 8192, 0.01, lambda *a, **k: stalled, lambda g, sg: killed.append((g, sg))
        )
        is None
    )
    assert stalled.waited and killed == [(31337, signal.SIGKILL)]
    assert (
        len(
            service_cmd._read_bounded(
                ["ps"], 8192, 1.0, lambda *a, **k: flood, lambda g, sg: killed.append((g, sg))
            )
            or ""
        )
        == 8192
        and flood.waited
    )
    # it does not stop in time: the honest sentence, the old release restored and proven, a non-zero exit, and never "foreign" or "still held"
    world = World()
    code, said = update(world, **closing(world, 10_000))
    err = capsys.readouterr().err
    assert code == 6 and world.pointer() == "v1" and 30 <= world.clock[0] < 100
    assert "the service did not stop within 30 s: nothing was changed" in err
    assert "foreign" not in err and "still held" not in err
    assert any("is running again" in t for t in said)
    # the own service is gone but the port stays held (a foreign program): named, never "something"; the old release is restored and proven
    world = World()
    code, said = update(
        world,
        **{**closing(world, 0), "ports_open": lambda _p: [8420]},
        port_holder=lambda _p: HOLDER,
    )
    err = capsys.readouterr().err
    assert code == 6 and world.pointer() == "v1" and "something" not in err and HOLDER in err
    assert any("the old release" in t and "is running again" in t for t in said), said
    # part 1: where the restored release never answers, the honest sentence and a non-zero exit, after a real 60 s deadline
    world = World()
    code, said = update(
        world,
        **{**closing(world, 0), "ports_open": lambda _p: [8420]},
        port_holder=lambda _p: None,
        health=lambda _p: None,
    )
    text = "\n".join(said) + capsys.readouterr().err
    assert code != 0 and world.clock[0] >= 60
    assert (
        "the old release did not come back: crewhub is stopped. Start it, then look at it, with these:\n    crewhub service start\n    crewhub service status"
        in text
    )
    assert "is running again" not in text and "a program that could not be named" in text
