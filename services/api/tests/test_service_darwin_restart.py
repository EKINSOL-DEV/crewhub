"""Darwin service restarts after web traffic. No real launchctl, network or server."""

import errno
import fcntl
import json
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_service_commands import fake_tools, service_cmd  # noqa: F401
from test_service_status_probe import Mac

ports = service_cmd.service_ports
SERVER = "dev.crewhub.service"
WATCH = "dev.crewhub.host-watch"
INSTALL_ID = "0123456789abcdef0123"
HEALTH = {"ok": True, "installId": INSTALL_ID, "releaseId": "v1"}
HEADER = "Proto Recv-Q Send-Q  Local Address  Foreign Address  (state)\n"


@pytest.fixture(autouse=True)
def no_host_probes(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("the Darwin regression suite must use fake processes, sockets and locks")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(fcntl, "flock", forbidden)


def test_in_use_looks_up_the_listener_inventory_at_call_time(monkeypatch):
    monkeypatch.setattr(ports, "listening_ports", lambda: {8420})
    assert ports.in_use(8420)


def test_mac_launch_path_without_sbin_distinguishes_time_wait_from_listeners(monkeypatch):
    monkeypatch.setattr(ports, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setenv("PATH", "/usr/local/bin:/usr/bin:/bin")
    monkeypatch.setattr(ports.shutil, "which", lambda _: None)
    monkeypatch.setattr(ports, "_probe", lambda _: False)
    monkeypatch.setattr(ports, "_bind_trial", lambda _: pytest.fail("bind sees TIME_WAIT"))
    output = (
        HEADER
        + "tcp4 0 0 127.0.0.1.8420 127.0.0.1.51001 TIME_WAIT\n"
        + "tcp4 0 0 *.8421 *.* LISTEN\n"
        + "tcp6 0 0 ::1.8422 *.* LISTEN\n"
    )

    def run(argv, **kwargs):
        assert argv == ["/usr/sbin/netstat", "-an", "-p", "tcp"]
        return subprocess.CompletedProcess(argv, 0, output, "")

    def listening():
        return ports._listening_from_netstat(run)

    assert not ports.in_use(8420, listening)
    assert ports.in_use(8421, listening) and ports.in_use(8422, listening)
    monkeypatch.setattr(ports, "_probe", lambda _: True)
    assert ports.in_use(8420, listening)  # a listener appeared after the snapshot


@pytest.mark.parametrize("reason", ["missing", "failed", "unreadable"])
def test_mac_does_not_fall_back_to_bind_for_a_broken_netstat(monkeypatch, reason):
    monkeypatch.setattr(ports, "sys", SimpleNamespace(platform="darwin"))

    def run(argv, **kwargs):
        if reason == "missing":
            raise FileNotFoundError
        return subprocess.CompletedProcess(argv, int(reason == "failed"), HEADER + "tcp4 ?\n", "")

    with pytest.raises(ports.ListenUnreadable):
        ports._listening_from_netstat(run)


@pytest.fixture
def no_list(monkeypatch):
    state = SimpleNamespace(
        now=0.0, probes=[], binds=[], busy_until={}, listener=None, error=None, probe_error=None
    )

    def sleep(seconds):
        assert 0 < seconds <= 1
        state.now += seconds

    class Trial:
        def __init__(self, family, kind):
            assert kind == socket.SOCK_STREAM
            self.v6 = family == socket.AF_INET6
            self.v6_only = False

        def settimeout(self, seconds):
            assert 0 < seconds <= 1

        def setsockopt(self, level, option, value):
            assert self.v6
            assert (level, option, value) == (socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            self.v6_only = True

        def connect_ex(self, address):
            state.probes.append(address)
            if state.listener == address:
                return 0
            return state.probe_error or errno.ECONNREFUSED

        def bind(self, address):
            assert self.v6_only == self.v6
            state.binds.append(address)
            if state.error:
                raise OSError(state.error, "bind failed")
            if state.now < state.busy_until.get(address, 0):
                raise OSError(errno.EADDRINUSE, "still busy")

        def close(self):
            pass

    def silent(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(ports, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(ports, "time", SimpleNamespace(monotonic=lambda: state.now, sleep=sleep))
    monkeypatch.setattr(
        ports, "socket", SimpleNamespace(**{**vars(socket), "socket": Trial, "has_ipv6": True})
    )
    monkeypatch.setattr(ports, "listening_ports", lambda: ports._listening_from_netstat(silent))
    return state


def guarded(bind="both"):
    return ports.ports_ok(8420, bind=bind, serve_ports=set)


def test_empty_netstat_requires_a_strict_bind_on_all_addresses_after_time_wait(no_list):
    no_list.busy_until = {("127.0.0.1", 8420): 31, ("::", 8421): 34}
    assert guarded() == []
    assert no_list.now == 34
    assert no_list.binds[-8:] == [
        (host, port) for port in (8420, 8421) for host in ("127.0.0.1", "0.0.0.0", "::1", "::")
    ]
    assert len(no_list.probes) == 35 * 4


def test_time_wait_on_both_ports_shares_one_hard_deadline(no_list):
    no_list.busy_until = {("::1", 8420): 30, ("0.0.0.0", 8421): 76}
    problems = guarded()
    assert len(problems) == 1 and "75 seconds" in problems[0]
    assert no_list.now == 75
    assert ("127.0.0.1", 8420) in no_list.probes


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_a_listener_on_the_other_port_is_refused_without_waiting(no_list, host):
    no_list.busy_until = {("127.0.0.1", 8420): 31}
    no_list.listener = (host, 8421)
    assert "8421 is already in use" in guarded()[0]
    assert no_list.now == 0


def test_sharing_checks_only_the_sharing_port_and_none_checks_neither(no_list):
    no_list.listener = ("127.0.0.1", 8420)
    assert guarded("none") == []
    assert not no_list.probes and not no_list.binds
    assert guarded("sharing") == []
    assert all(port == 8421 for _, port in no_list.probes + no_list.binds)


@pytest.mark.parametrize("problem", ["error", "probe_error"])
def test_unexpected_socket_failures_are_never_retried_or_treated_as_free(no_list, problem):
    setattr(no_list, problem, errno.EACCES)
    assert "failed" in guarded()[0]
    assert no_list.now == 0


@pytest.mark.parametrize(
    ("rc", "stdout", "stderr"),
    [(1, "", ""), (0, " ", ""), (0, "\n", ""), (0, "", "error"), (0, HEADER, "error")],
)
def test_only_zero_bytes_on_both_streams_with_success_selects_the_fallback(
    no_list, monkeypatch, rc, stdout, stderr
):
    def bad(argv, **kwargs):
        return subprocess.CompletedProcess(argv, rc, stdout, stderr)

    monkeypatch.setattr(ports, "listening_ports", lambda: ports._listening_from_netstat(bad))
    assert "netstat" in guarded()[0]
    assert not no_list.binds and not no_list.probes
    assert no_list.now == 0


class ClosingMac(Mac):
    """bootout returns at t=0. The label, launcher PID and inherited API lock go at distinct times."""

    install_id = INSTALL_ID

    def __init__(self, path: Path, lock):
        super().__init__(path, {}, plists=(SERVER, WATCH))
        self.now = 0.0
        self.lock = lock
        self.removing = set()
        self.bootstrapped = {}
        self.disappear = {SERVER: 1.0, WATCH: 2.0}
        self.release_at = 4.0
        self.stale = False
        self.unknown = False
        self.say = []
        self.hold(101)

    def hold(self, pid):
        self.held = True
        self.lock.seek(0)
        self.lock.truncate()
        self.lock.write(
            json.dumps({"road": "service", "install": INSTALL_ID, "release": "v1", "pid": pid})
        )
        self.lock.flush()

    def sleep(self, seconds):
        self.now += seconds
        if SERVER in self.removing and self.now >= self.release_at:
            self.held = False
            self.removing.remove(SERVER)

    def __call__(self, argv, **kwargs):
        verb, arg = argv[1], argv[-1]
        name = Path(arg).name.removesuffix(".plist")
        if verb == "print":
            if self.unknown:
                return subprocess.CompletedProcess(argv, 1, "", "unknown")
            pid = 202 if name in self.bootstrapped else 101
            visible = name in self.bootstrapped or self.now < self.disappear[name]
            self.printed[name] = (0, f"\tstate = running\n\tpid = {pid}") if visible else (113, "")
        elif verb == "bootout":
            self.removing.add(name)
        elif verb == "bootstrap":
            self.bootstrapped[name] = self.now
            if name == SERVER and not self.stale:
                self.hold(202)
        else:
            pytest.fail(f"unexpected {verb} while unloading")
        return super().__call__(argv, **kwargs)

    def command(self, name, **over):
        options = {
            "monotonic": lambda: self.now,
            "sleep": self.sleep,
            "health": lambda _: HEALTH,  # even the old server has the right install and release
            "pid_identity": lambda _, deadline=None: "old launcher",
            "pid_alive": lambda _: self.now < 3,
            "out": self.say.append,
            **over,
        }
        return service_cmd.main(["service", name], self.deps(**options))


@pytest.fixture
def mac(tmp_path, monkeypatch):
    state = tmp_path / "machome/.local/state/crewhub-loops/state"
    state.mkdir(parents=True)
    file = state / ".owner.lock"
    file.touch(mode=0o600)
    with file.open("r+") as lock:
        model = ClosingMac(tmp_path, lock)

        def probe(fd, flags):
            assert flags == fcntl.LOCK_EX | fcntl.LOCK_NB
            if model.held:
                raise BlockingIOError

        monkeypatch.setattr(fcntl, "flock", probe)
        yield model


def test_stop_waits_for_the_inherited_database_lock_and_never_rewrites_it(mac):
    before = Path(mac.lock.name).read_bytes()
    assert mac.command("stop") == 0
    assert mac.now == 4 and mac.say == ["crewhub is stopped"]
    assert Path(mac.lock.name).read_bytes() == before


def test_restart_waits_out_bootout_and_bootstraps_each_agent_again(mac):
    assert mac.command("restart") == 0
    assert mac.bootstrapped == {SERVER: 4, WATCH: 4}
    assert mac.say[-1].startswith("crewhub is running")


@pytest.mark.parametrize("stuck", ["label", "launcher", "lock"])
def test_restart_refuses_a_stuck_shutdown_without_a_kickstart_or_bootstrap(mac, stuck, capsys):
    over = {}
    if stuck == "label":
        mac.disappear[WATCH] = 100
    elif stuck == "launcher":
        over["pid_alive"] = lambda _: True
    else:
        mac.release_at = 100
    assert mac.command("restart", **over) == 6
    assert mac.now == 30 and not mac.bootstrapped and not mac.say
    assert SERVER in mac.removing or mac.now >= mac.release_at
    assert mac.now >= mac.disappear[SERVER]
    err = capsys.readouterr().err
    assert "Automatic startup is stopped" in err
    assert "crewhub service status" in err and "crewhub service start" in err


def test_a_new_database_owner_is_reported_without_waiting_or_starting(mac, capsys):
    def change_owner(seconds):
        mac.sleep(seconds)
        if mac.now == 3:
            mac.hold(303)

    assert mac.command("restart", sleep=change_owner) == 6
    assert mac.now == 3 and not mac.bootstrapped
    assert "another or unidentified process" in capsys.readouterr().err
    assert json.loads(Path(mac.lock.name).read_text())["pid"] == 303


def test_delayed_shutdown_can_be_followed_by_a_manual_start(mac, capsys):
    mac.release_at = 31
    assert mac.command("restart") == 6
    assert "crewhub service start" in capsys.readouterr().err
    assert mac.now == 30 and not mac.bootstrapped
    mac.sleep(1)
    assert mac.command("start") == 0
    assert mac.bootstrapped == {SERVER: 31, WATCH: 31}
    assert mac.say[-1].startswith("crewhub is running")


def test_stale_health_alone_is_never_success(mac):
    mac.stale = True
    assert mac.command("restart") == 6
    assert mac.say[0] == "crewhub is stopped"
    assert len(mac.say) == 2 and mac.say[1].startswith("Waiting for the local service")


def test_restart_refuses_another_homes_label(mac):
    mac.foreign.add(SERVER)
    assert mac.command("restart") == 6
    assert not mac.removing and not mac.bootstrapped


def test_stale_health_with_the_wrong_launcher_pid_is_not_our_server(mac):
    assert mac.command("restart", pid_alive=lambda _: False, unit_pid=lambda _: 101) == 6
    assert mac.say[0] == "crewhub is stopped"
    assert len(mac.say) == 2 and mac.say[1].startswith("Waiting for the local service")


@pytest.mark.parametrize("operation", ["start", "restart"])
def test_unknown_launchctl_answer_cannot_authorize_start_or_stop(mac, operation):
    mac.unknown = True
    assert mac.command(operation) == 6
    assert not mac.say and not mac.removing and not mac.bootstrapped


def test_manual_start_after_external_bootout_refuses_a_held_lock(mac):
    mac.disappear = {SERVER: 0, WATCH: 0}
    assert mac.command("start") == 6
    assert not mac.bootstrapped and not mac.say


def test_restart_allows_slow_closing_clients_before_launchd_confirms_the_new_owner(mac):
    assert mac.command("restart", health=lambda _: HEALTH if mac.now >= 82 else None) == 0
    assert mac.now == 82
    assert sum(line.startswith("Waiting for the local service") for line in mac.say) == 1
    assert mac.say[-1].startswith("crewhub is running")
