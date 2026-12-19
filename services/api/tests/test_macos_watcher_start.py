"""First launch and restart of the macOS service. No agent, socket or key leaves memory."""

import io
import os
import signal
import stat
from contextlib import nullcontext
from pathlib import PosixPath
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import service_jobs

XD = "/install"  # the launcher runs as XD/bin/service_jobs.py; the plists name XD/current/...
PYTHON = f"{XD}/current/.venv/bin/python"
HOST = [PYTHON, "-B", f"{XD}/current/clients/crewhub.py", "host", "watch"]
POSTMAN = [PYTHON, "-B", f"{XD}/current/scripts/postman-watch"]
LANE = [PYTHON, "-I", "-B", f"{XD}/current/scripts/lane-watch"]
SOCKET = "/local/run/api.sock"
READY = "/local/run/keys-ready"
LANE_READY = "/local/run/lane-ready"
KEY = "/private/agent-lane-watch.key"
PENDING = "/private/.pending-agent-lane-watch"


class ChildStartedError(Exception):
    """Stop the test at the child process boundary."""


@pytest.fixture
def mac(monkeypatch):
    state = SimpleNamespace(
        now=0.0, files={SOCKET: stat.S_IFSOCK}, handlers={}, log=io.StringIO(), tick=lambda: None
    )
    state.ids = {}  # the run id in each readiness file of the API (keys-ready, lane-ready)

    class FakePath(PosixPath):
        def resolve(self):
            return self

        def lstat(self):
            mode = state.files.get(str(self))
            if mode is None:
                raise FileNotFoundError(str(self))
            return SimpleNamespace(st_mode=mode, st_uid=os.getuid(), st_nlink=1)

    def advance(seconds):
        state.now += seconds
        assert state.now <= 96
        state.tick()

    monkeypatch.setattr(service_jobs, "Path", FakePath)
    monkeypatch.setattr(service_jobs, "__file__", f"{XD}/bin/service_jobs.py")
    monkeypatch.setattr(service_jobs, "_read_marker", lambda path: state.ids.get(str(path)))
    monkeypatch.setattr(
        service_jobs, "sys", SimpleNamespace(platform="darwin", path=[], stderr=state.log)
    )
    env = {"CREWHUB_SECRETS_DIR": "/private", "CREWHUB_SOCKET": SOCKET}
    monkeypatch.setattr(
        service_jobs, "os", SimpleNamespace(environ=env, getuid=os.getuid, fspath=os.fspath)
    )
    monkeypatch.setattr(
        service_jobs, "time", SimpleNamespace(monotonic=lambda: state.now, sleep=advance)
    )
    state.probe = Mock()
    monkeypatch.setattr(
        service_jobs,
        "socket",
        SimpleNamespace(AF_UNIX=1, SOCK_STREAM=1, socket=lambda *_: nullcontext(state.probe)),
    )
    monkeypatch.setattr(signal, "signal", state.handlers.__setitem__)
    state.start = Mock(side_effect=ChildStartedError)
    monkeypatch.setattr(
        service_jobs, "subprocess", SimpleNamespace(Popen=state.start, DEVNULL=-3, PIPE=-1)
    )
    return state


@pytest.mark.parametrize("command", [HOST, POSTMAN, LANE])
def test_first_launch_waits_for_provisioning_then_starts_once(mac, command):
    def provision():
        if mac.now >= 2:
            mac.files[READY] = stat.S_IFREG
            mac.ids[READY] = "run-2"
            mac.files[KEY] = stat.S_IFREG | 0o400
            mac.files[PENDING] = stat.S_IFREG
        if mac.now >= 4:
            mac.files.pop(PENDING, None)
            mac.ids[LANE_READY] = "run-2"  # the API confirmed the lane watcher's key in this run

    mac.tick = provision
    with pytest.raises(ChildStartedError):
        service_jobs.scrub_run(command)
    assert mac.now == (4 if command == LANE else 2)
    assert mac.start.call_count == 1
    assert mac.start.call_args.args == (command,)
    env = mac.start.call_args.kwargs["env"] or {}
    assert ("CHL_LANE_SERVICE_START" in env) == (command == LANE)
    assert len(mac.log.getvalue().splitlines()) == 1
    assert "waiting for" in mac.log.getvalue() and "/" not in mac.log.getvalue()


@pytest.mark.parametrize(
    "cause",
    [
        "no marker",
        "linked marker",
        "stale socket",
        "no lane key",
        "linked lane key",
        "pending",
        "not confirmed",
        "confirmed in an earlier run",
    ],
)
def test_missing_or_unusable_key_times_out_without_paths_or_child(mac, cause):
    if cause != "no marker":
        mac.files[READY] = stat.S_IFLNK if cause == "linked marker" else stat.S_IFREG
    if cause == "stale socket":
        mac.probe.connect.side_effect = ConnectionRefusedError(SOCKET)
    if cause == "linked lane key":
        mac.files[KEY] = stat.S_IFLNK
    if cause == "pending":
        mac.files[KEY] = stat.S_IFREG | 0o400
        mac.files[PENDING] = stat.S_IFREG
    if (
        cause.startswith("confirmed") or cause == "not confirmed"
    ):  # a fit key file the API did not confirm now
        mac.files[KEY] = stat.S_IFREG | 0o400
        mac.ids[READY] = "run-2"
        if cause.startswith("confirmed"):
            mac.ids[LANE_READY] = "run-1"
    command = HOST if cause in ("no marker", "linked marker", "stale socket") else LANE
    code = service_jobs.scrub_run(command)
    assert code == 1 and mac.now == 95
    result = service_jobs.launchd_values(f"state = waiting\nlast exit code = {code}")
    assert service_jobs.job_entry(result, False)["state"] == "backoff"
    mac.start.assert_not_called()
    waiting, failure = mac.log.getvalue().splitlines()
    assert "waiting" in waiting and "timed out" in failure
    if command == LANE:
        assert "lane watcher key" in failure
        assert ("confirm" in failure) == ("confirm" in cause)
        mac.probe.connect.assert_not_called()
    else:
        assert ("socket" if cause == "stale socket" else "service keys") in failure
    assert "/" not in mac.log.getvalue()


@pytest.mark.parametrize(
    "command",
    [
        [PYTHON, "-B", f"{XD}/current/scripts/team-probe.py"],
        ["/bin/crewhub-backup"],
        POSTMAN,
        [*LANE, "--once"],  # a manual run with an extra option
        ["/usr/bin/python3", "-I", "-B", f"{XD}/current/scripts/lane-watch"],  # another interpreter
        [p.replace(XD, "/other") for p in HOST],  # a watcher of another install
    ],
)
def test_scheduled_jobs_and_ready_watchers_start_without_waiting(mac, command):
    if command == POSTMAN:
        mac.files[READY] = stat.S_IFREG
    with pytest.raises(ChildStartedError):
        service_jobs.scrub_run(command)
    assert mac.now == 0 and not mac.log.getvalue()
    assert mac.start.call_args.kwargs["env"] is None


def test_stop_during_startup_does_not_launch_a_late_watcher(mac):
    mac.tick = lambda: mac.handlers[signal.SIGTERM](signal.SIGTERM, None)
    assert service_jobs.scrub_run(LANE) == 128 + signal.SIGTERM
    assert mac.now < 1
    mac.start.assert_not_called()
    assert "timed out" not in mac.log.getvalue()


def test_a_probe_that_finishes_after_the_deadline_cannot_start_a_child(mac):
    mac.files[READY] = stat.S_IFREG
    mac.probe.connect.side_effect = lambda _: setattr(mac, "now", 96)
    assert service_jobs.scrub_run(POSTMAN) == 1
    mac.start.assert_not_called()
    assert "timed out" in mac.log.getvalue()


def test_a_stop_that_arrives_while_the_child_is_created_reaches_it_exactly_once(mac):
    child = Mock()
    child.poll.return_value = None

    def create(*_args, **_kwargs):
        mac.handlers[signal.SIGTERM](signal.SIGTERM, None)  # launchd's stop, before Popen returned
        return child

    mac.start.side_effect = create
    service_jobs.scrub_run(
        ["/bin/crewhub-backup"]
    )  # the scrubber cannot start here: the job is stopped (exit 6)
    assert child.send_signal.call_args_list == [((signal.SIGTERM,),)]
