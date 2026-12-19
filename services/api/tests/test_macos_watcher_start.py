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
KEY = "/private/agent-lane-watch.key"
PENDING = "/private/.pending-agent-lane-watch"


class ChildStartedError(Exception):
    """Stop the test at the child process boundary."""


class RejectedError(Exception):
    """What the release client raises for an API error (its CliError: "code: message", and the HTTP status)."""

    def __init__(self, code, status=401):
        super().__init__(f"{code}: refused")
        self.status = status


@pytest.fixture
def mac(monkeypatch):
    state = SimpleNamespace(
        now=0.0, files={SOCKET: stat.S_IFSOCK}, handlers={}, log=io.StringIO(), tick=lambda: None
    )
    state.presented = []  # when the launcher presented the lane key to the API (the fake release client below)
    # the API that answers now
    state.answer = lambda: {"lanes": [], "watcher_age_s": None}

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

    class FakeApi:  # the release's client: the lane state read with the agent's own key file
        def __init__(self, agent, **_options):
            assert agent == "lane-watch"

        def request(self, method, path, timeout):
            assert (method, path) == ("GET", "/api/lane-watch/state") and timeout <= 2.0
            state.presented.append(state.now)
            return state.answer()

    client = SimpleNamespace(Api=FakeApi)
    monkeypatch.setattr(service_jobs, "_release_client", lambda: client)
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
            mac.files[KEY] = stat.S_IFREG | 0o400
            mac.files[PENDING] = stat.S_IFREG
        if mac.now >= 4:
            mac.files.pop(PENDING, None)

    mac.tick = provision
    with pytest.raises(ChildStartedError):
        service_jobs.scrub_run(command)
    assert mac.now == (4 if command == LANE else 2)
    # the key was judged by the live API, right before the start
    assert mac.presented == ([4] if command == LANE else [])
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
    if cause == "not confirmed":  # a fit key file whose key the API does not accept now
        mac.files[KEY] = stat.S_IFREG | 0o400
        mac.answer = Mock(side_effect=RejectedError("invalid_api_key"))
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
        if cause != "not confirmed":
            mac.probe.connect.assert_not_called()
            assert mac.presented == []  # the key is presented only once everything else is there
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


@pytest.mark.parametrize(
    "answer",
    [
        # an older key file restored, or the key revoked or replaced since provisioning
        RejectedError("invalid_api_key"),
        RejectedError("agent_disabled", 403),
        RejectedError("too_many_attempts", 429),
        RejectedError("internal_error", 500),
        ConnectionResetError(),
    ],
)
def test_lane_watch_waits_on_a_key_the_live_api_refuses_and_backs_off(mac, answer):
    """CL-843 (review r1, r2): a fit lane key file (0400, no pending marker) and keys-ready are not enough: the API that
    answers now must take the key itself. A refused key is presented at most seven times in the 95 s wait (the API paces
    invalid keys in one limit shared by every caller). The real API's answers: `test_lane_watch_live_key.py`."""
    mac.files[READY] = stat.S_IFREG
    mac.files[KEY] = stat.S_IFREG | 0o400
    mac.answer = Mock(side_effect=answer)
    assert service_jobs.scrub_run(LANE) == 1
    mac.start.assert_not_called()
    assert mac.presented == [0, 2, 6, 14, 30, 62, 94]
    assert "confirm the lane watcher key" in mac.log.getvalue().splitlines()[-1]


def test_an_api_restart_between_checks_is_judged_by_the_new_api_before_the_start(mac):
    """CL-843 (review r1): the API is replaced while the launcher waits. The lane key is judged at the moment of use, by the API
    that answers then: the start follows the new API's own answer, never an earlier one."""
    mac.files[READY] = stat.S_IFREG
    mac.files[KEY] = stat.S_IFREG | 0o400
    # the old API goes, the new one does not know the key yet
    answers = iter([ConnectionResetError(), RejectedError("invalid_api_key")])

    def answer():
        reply = next(answers, None)
        if reply is None:
            raise RejectedError("forbidden", 403)  # the new API: lane-watch before its first batch
        raise reply

    mac.answer = answer
    with pytest.raises(ChildStartedError):
        service_jobs.scrub_run(LANE)
    assert mac.presented == [0, 2, 6]
    assert mac.now == 6  # started at the moment of the accepted check, not before
