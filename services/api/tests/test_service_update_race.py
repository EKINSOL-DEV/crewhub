"""CL-536 (the owner's Mac update, 28/10): the update never claims a service runs without proof, and it does not mistake its OWN closing service for a foreign program. In memory: the update
world of test_service_update.py with the service's stop, its pid and its port faked to take a while.
Part 2: the own service still holds the port for a few seconds after the stop, then it is gone: the update waits for the own job and pid, THEN proves the port free, and goes on. A port
that stays held is named (pid and program) and the update restores the old release.
Part 1: the restore says 'the old release is running again' only when its health GET names the old release; where it never answers, the sentence is the honest one and the exit is not 0."""

import json
import os
import signal
import subprocess
from pathlib import Path, PosixPath
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import service_update

from test_service_commands import fake_tools  # noqa: F401  (autouse)
from test_service_update import HOME, OLD_RID, XS, World, service_cmd, tarball

HOLDER = "pid 4711 (python3)"
WATCHES = ("dev.crewhub.host-watch", "dev.crewhub.postman-watch", "dev.crewhub.lane-watch")
AGENTS = ("dev.crewhub.service", *WATCHES)
PLIST = (
    b'<?xml version="1.0"?>\n<!-- crewhub-service: test -->\n'
    b'<plist version="1.0"><dict><key>Label</key><string>@LABEL@</string>'
    b"<key>ProgramArguments</key><array><string>@XD@/bin/crewhub-launch</string></array>"
    b"<key>EnvironmentVariables</key><dict><key>HOME</key><string>@HOME@</string>"
    b"<key>CREWHUB_LAB_SUFFIX</key><string>@SUFFIX@</string></dict></dict></plist>"
)
MAC_TARBALL = tarball(
    {f"infra/service/launchd/{unit}": PLIST for unit in service_cmd.Names(True).units}
)


class UpdatingMac:
    """A booted-out agent can still be loaded with state 'not running' after the API exits."""

    def __init__(self, suffix: str) -> None:
        self.world = World(MAC_TARBALL)
        fs = self.world.fs

        class AgentPath(PosixPath):
            """launchctl's ownership checks see the same files the updater places in FakeFs."""

            def read_text(self) -> str:
                return fs.read_bytes(self).decode()

            def is_file(self) -> bool:
                entry = fs.lstat(self)
                return entry is not None and entry.kind == "file"

            def is_symlink(self) -> bool:
                return fs.readlink(self) is not None

        self.lay = service_cmd.Layout(AgentPath(HOME), service_cmd.Names(True, suffix))
        if suffix:
            manifest = {**self.world.manifest(), "label_suffix": suffix}
            fs.put(self.lay.xc / "service.json", json.dumps(manifest))
        template = (
            PLIST.replace(b"@XD@", str(self.lay.xd).encode())
            .replace(b"@HOME@", str(HOME).encode())
            .replace(b"@SUFFIX@", suffix.encode())
        )
        for unit in self.lay.names.units:
            label = self.lay.names.label(unit)
            fs.put(self.lay.units / unit, template.replace(b"@LABEL@", label.encode()))
        fs.sync_all()
        self.printed = dict.fromkeys(
            (f"{name}.{suffix}" if suffix else name for name in AGENTS), "state = running"
        )
        self.foreign: set[str] = set()
        self.removing: set[str] = set()
        self.gone_at: dict[str, float] = {}
        self.bootstrapped: dict[str, float] = {}
        self.dropped = ""
        self.calls: list[tuple[str, str, float, float]] = []
        self.latency = 0.0
        self.stop_probes: list[str] = []
        self.fail_server_probe: int | None = None
        self.server_probe_failed = False

    def __call__(self, argv: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        if argv[0] != "/bin/launchctl":
            return self.world.run(argv, **kwargs)
        verb, name = argv[1], Path(argv[-1]).name.removesuffix(".plist")
        timeout = kwargs["timeout"]
        self.calls.append((verb, name, self.world.clock[0], timeout))
        if verb == "print":
            assert 0 < timeout <= 3
        self.world.sleep(min(timeout, self.latency))
        if timeout < self.latency:
            raise subprocess.TimeoutExpired(argv, timeout)
        now = self.world.clock[0]
        if verb == "bootout":
            self.removing.add(name)
            self.printed[name] = "state = not running\nlast exit code = 0"
        elif verb == "print":
            if name in self.removing and now >= self.gone_at.get(name, 0):
                self.removing.remove(name)
                self.printed.pop(name)
            if name not in self.printed:
                if (
                    "in-progress-written" in self.world.seen
                    and "units-stopped" not in self.world.seen
                ):
                    self.stop_probes.append(name)
                    if (
                        not self.printed
                        and name == self.lay.names.label(self.lay.names.server)
                        and len(self.stop_probes) == self.fail_server_probe
                    ):
                        self.server_probe_failed = True
                        return subprocess.CompletedProcess(argv, 5, "", "launchctl failed")
                return subprocess.CompletedProcess(argv, 113, "", "")
            path = (
                "/elsewhere/other.plist"
                if name in self.foreign
                else self.lay.units / f"{name}.plist"
            )
            return subprocess.CompletedProcess(
                argv, 0, f"path = {path}\n{self.printed[name]}\n", ""
            )
        elif verb == "bootstrap":
            self.bootstrapped[name] = now
            if name != self.dropped:
                self.printed[name] = "state = running"
        else:
            pytest.fail(f"unexpected launchctl {verb} for {name}")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def overrides(self) -> dict[str, object]:
        return {
            "platform": "darwin",
            "home": self.lay.home,
            "clients": self.lay.home / "clients",
            "run": self,
            "unit_state": None,
            "unit_pid": None,
        }

    def run_update(self, *, recover: bool = False) -> int:
        update = self.world.update if recover else self.world.update_new
        return update(**self.overrides())

    def assert_preflight_refused(self, name: str) -> None:
        assert self.run_update() == service_cmd.EXIT_REFUSED
        assert all(verb == "print" for verb, *_ in self.calls)
        assert name in {label for _, label, *_ in self.calls}
        assert self.world.pointer() == "v1" and self.world.snapshots == 0
        assert not self.world.fs.exists(XS / "update/IN-PROGRESS")

    def assert_refused_without_launchctl(self, verb: str = "update") -> None:
        before = self.printed.copy()
        if verb == "update":
            code = self.run_update()
        else:
            code = service_cmd.main(["service", verb], self.world.deps(**self.overrides()))
        assert code == service_cmd.EXIT_REFUSED
        assert not self.calls and self.printed == before
        assert self.world.pointer() == "v1" and self.world.snapshots == 0
        assert not self.world.fs.exists(XS / "update/IN-PROGRESS")


@pytest.fixture
def updating_mac(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> UpdatingMac:
    # All fake paths are absolute and canonical. Avoid realpath's host filesystem lookups.
    monkeypatch.setattr(
        service_cmd.service_jobs, "os", SimpleNamespace(path=SimpleNamespace(realpath=os.fspath))
    )
    monkeypatch.setattr(service_cmd, "_mac_owner", lambda _: None)
    suffix = getattr(request, "param", "")
    monkeypatch.setenv("CREWHUB_LAB_SUFFIX", suffix)
    return UpdatingMac(suffix)


@pytest.mark.parametrize(
    ("updating_mac", "verb"),
    [("", "update"), ("lab-27", "update"), ("lab-27", "start"), ("lab-27", "restart")],
    indirect=["updating_mac"],
)
def test_mac_update_rejects_wrong_lab_suffix_before_any_probe(updating_mac, monkeypatch, verb):
    mac = updating_mac
    assert len(mac.printed) == 4
    if mac.lay.names.suffix:
        # A stale but otherwise valid plist must not override the installed manifest.
        service = mac.lay.units / mac.lay.names.server
        stale = mac.lay.units / "dev.crewhub.service.other-lab.plist"
        mac.world.fs.put(stale, mac.world.fs.read_bytes(service).replace(b"lab-27", b"other-lab"))
    monkeypatch.setenv("CREWHUB_LAB_SUFFIX", "other-lab")
    mac.assert_refused_without_launchctl(verb)


def test_mac_start_refuses_after_failed_pending_start(updating_mac, monkeypatch, capsys):
    pending = Mock(return_value=False)
    monkeypatch.setattr(service_update, "pending_start", pending)
    updating_mac.assert_refused_without_launchctl("start")
    pending.assert_called_once()
    assert "crewhub service update" in capsys.readouterr().err


@pytest.mark.parametrize("updating_mac", ["lab-27"], indirect=True)
def test_mac_update_targets_only_the_installed_lab(updating_mac):
    mac = updating_mac
    expected = {f"{name}.lab-27" for name in AGENTS}
    assert mac.run_update() == service_cmd.EXIT_OK
    assert {name for _, name, *_ in mac.calls} == set(mac.bootstrapped) == expected
    assert mac.world.pointer() == "v2" and mac.world.manifest()["label_suffix"] == "lab-27"


@pytest.mark.parametrize(
    ("installed", "wrong"),
    [
        (b"dev.crewhub.service", b"dev.crewhub.service.other"),
        (b"/bin/crewhub-launch", b"/bin/other"),
        (b"<string>/home/u</string>", b"<string>/home/other</string>"),
        (b"<string></string>", b"<string>other-lab</string>"),
        (b"crewhub-service:", b"other:"),
    ],
)
def test_mac_update_rejects_wrong_service_plist_before_any_probe(updating_mac, installed, wrong):
    mac = updating_mac
    path = mac.lay.units / mac.lay.names.server
    original = mac.world.fs.read_bytes(path)
    assert installed in original
    mac.world.fs.put(path, original.replace(installed, wrong))
    mac.assert_refused_without_launchctl()


def test_mac_update_refuses_unknown_final_server_stop_status(updating_mac):
    mac = updating_mac
    mac.fail_server_probe = 4
    assert mac.run_update() == service_cmd.EXIT_REFUSED
    assert mac.server_probe_failed
    assert mac.stop_probes == [*WATCHES, AGENTS[0]]
    assert not mac.bootstrapped and mac.world.snapshots == 0
    assert mac.world.pointer() == "v1" and mac.world.fs.exists(XS / "update/IN-PROGRESS")


def test_mac_update_does_not_repeat_the_final_stop_probe_as_is_active(updating_mac):
    mac = updating_mac
    mac.fail_server_probe = 5
    assert mac.run_update() == service_cmd.EXIT_OK
    # Each agent was positively reported absent. A second is-active print could
    # treat an unexpected status as inactive and silently lose that guarantee.
    assert not mac.server_probe_failed
    assert sorted(mac.stop_probes) == sorted(AGENTS)
    assert mac.world.pointer() == "v2" and set(mac.bootstrapped) == set(AGENTS)


@pytest.mark.parametrize("watch", AGENTS)
def test_mac_update_waits_for_each_inactive_but_loaded_watch(updating_mac, watch):
    mac = updating_mac
    mac.gone_at[watch] = 4
    assert mac.run_update() == service_cmd.EXIT_OK
    first_stop = next(i for i, (verb, *_) in enumerate(mac.calls) if verb == "bootout")
    assert {name for verb, name, *_ in mac.calls[:first_stop] if verb == "print"} == set(AGENTS)
    assert mac.bootstrapped == dict.fromkeys(AGENTS, 4)
    assert mac.world.pointer() == "v2" and mac.world.journal()[-1]["phase"] == "done"


def test_mac_update_timeout_preserves_the_old_release_until_recovery(updating_mac):
    mac = updating_mac
    mac.gone_at = dict(zip(WATCHES, (10, 20, 31), strict=True))
    before = mac.world.database()
    assert mac.run_update() == service_cmd.EXIT_REFUSED
    assert mac.world.clock[0] == 30 and not mac.bootstrapped
    assert mac.world.pointer() == "v1" and mac.world.database() == before
    assert mac.world.snapshots == 0
    assert mac.world.fs.exists(XS / "update/IN-PROGRESS")
    assert mac.run_update(recover=True) == service_cmd.EXIT_OK
    assert mac.bootstrapped == dict.fromkeys(AGENTS, 31)
    assert mac.world.pointer() == "v1" and mac.world.journal()[-1]["phase"] == "rolled-back"


def test_mac_update_preflight_bootout_and_wait_share_one_deadline(updating_mac):
    mac = updating_mac
    mac.latency = 0.5
    mac.gone_at[WATCHES[-1]] = 60
    assert mac.run_update() == service_cmd.EXIT_REFUSED
    assert {name for verb, name, *_ in mac.calls if verb == "bootout"} == set(AGENTS)
    assert all(0 < timeout <= 30 - start for _, _, start, timeout in mac.calls)
    assert any(timeout < 3 for verb, _, _, timeout in mac.calls if verb == "print")
    assert mac.world.clock[0] == 30 and not mac.bootstrapped
    assert mac.world.pointer() == "v1" and mac.world.snapshots == 0


@pytest.mark.parametrize("watch", AGENTS)
def test_mac_update_rejects_a_foreign_watch_before_any_bootout(updating_mac, watch):
    mac = updating_mac
    mac.foreign.add(watch)
    mac.assert_preflight_refused(watch)


def test_mac_update_missing_server_does_not_block_ordinary_start(updating_mac):
    mac = updating_mac
    mac.world.fs.unlink(mac.lay.units / mac.lay.names.server)
    mac.assert_refused_without_launchctl()


@pytest.mark.parametrize("watch", WATCHES)
@pytest.mark.parametrize("condition", ["missing", "unmarked", "unreadable"])
def test_mac_update_refuses_loaded_watch_without_our_plist(
    updating_mac, watch, condition, monkeypatch
):
    mac = updating_mac
    fs = mac.world.fs
    path = mac.lay.units / f"{watch}.plist"
    if condition == "missing":
        fs.unlink(path)
    elif condition == "unmarked":
        fs.put(path, fs.read_bytes(path).replace(b"crewhub-service:", b"other:"))
    else:
        read = fs.read_bytes

        def unreadable(file, *args, **kwargs):
            if file == path:
                raise PermissionError
            return read(file, *args, **kwargs)

        monkeypatch.setattr(fs, "read_bytes", unreadable)
    mac.assert_preflight_refused(watch)


@pytest.mark.parametrize("watch", WATCHES)
def test_mac_update_installs_a_genuinely_absent_watch(updating_mac, watch):
    mac = updating_mac
    path = mac.lay.units / f"{watch}.plist"
    mac.world.fs.unlink(path)
    del mac.printed[watch]
    assert mac.run_update() == service_cmd.EXIT_OK
    first_stop = next(i for i, (verb, *_) in enumerate(mac.calls) if verb == "bootout")
    assert watch in {name for verb, name, *_ in mac.calls[:first_stop] if verb == "print"}
    assert watch not in {name for verb, name, *_ in mac.calls if verb == "bootout"}
    assert mac.lay.names.ours(path.read_text())
    assert set(mac.bootstrapped) == set(AGENTS)
    assert mac.world.pointer() == "v2" and mac.world.journal()[-1]["phase"] == "done"


def test_mac_update_does_not_report_success_when_a_watch_disappears(updating_mac):
    mac = updating_mac
    mac.dropped = WATCHES[-1]
    assert mac.run_update() == service_cmd.EXIT_RED
    assert mac.dropped in mac.bootstrapped
    assert mac.world.pointer() == "v2" and mac.world.journal()[-1]["phase"] != "done"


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
