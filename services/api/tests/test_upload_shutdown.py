"""The upload sweeper and the decoder share a deadline. No files, threads or processes."""

import subprocess
import threading
from types import SimpleNamespace

import pytest

from crewhub_loops.uploads import decode_worker, janitor
from crewhub_loops.uploads.service import UploadService


class Child:
    stdin = stdout = None

    def __init__(self):
        self.events = []
        self.exited = True

    def kill(self):
        self.events.append("kill")

    def wait(self, *, timeout):
        self.events.append(("wait", timeout))
        if not self.exited:
            raise subprocess.TimeoutExpired("decoder", timeout)


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=10.0)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(janitor, "time", clock)
    monkeypatch.setattr(decode_worker, "time", clock)
    return clock


def uploads():
    service = UploadService.__new__(UploadService)
    service.janitor = janitor.Janitor.__new__(janitor.Janitor)
    service.janitor._stop = threading.Event()
    service.worker = decode_worker.DecodeWorker(command=["unused"])
    child = Child()
    service.worker._proc = child
    return service, child


@pytest.mark.parametrize("sweep_done", [True, False])
def test_sweep_and_decoder_use_only_the_time_left_on_the_same_clock(clock, sweep_done):
    service, child = uploads()
    thread = SimpleNamespace(alive=True)

    def join(*, timeout):
        assert service.janitor._stop.is_set()
        child.events.append(("join", timeout))
        clock.now += 0.25 if sweep_done else timeout
        thread.alive = not sweep_done

    thread.is_alive = lambda: thread.alive
    thread.join = join
    service.janitor._thread = thread
    assert service.close(deadline=10.5) is sweep_done
    assert child.events == [("join", 0.5), "kill", ("wait", 0.25 if sweep_done else 0.0)]
    assert service.janitor.is_alive() is not sweep_done


def test_expired_deadline_still_stops_the_sweep_and_kills_the_decoder(clock):
    service, child = uploads()
    service.janitor._thread = SimpleNamespace(is_alive=lambda: True)
    child.exited = False
    assert not service.close(deadline=9)
    assert service.janitor._stop.is_set()
    assert child.events == ["kill", ("wait", 0)]
    assert service.worker._proc is child
    child.exited = True
    assert service.worker.close(deadline=9)
    assert service.worker._proc is None


@pytest.mark.parametrize("deadline, attempts", [(9, [None]), (10.25, [None, 0.25])])
def test_a_busy_decoder_is_signalled_before_waiting_for_its_lock(clock, deadline, attempts):
    service, child = uploads()
    service.janitor = None
    waits = []

    def acquire(*, blocking=True, timeout=None):
        if blocking:
            assert child.events == ["kill"] and timeout is not None
        waits.append(timeout)
        return False

    service.worker._lock = SimpleNamespace(acquire=acquire)
    assert not service.close(deadline=deadline)
    assert child.events == ["kill"] and waits == attempts


def test_a_shutdown_during_spawn_kills_the_child_and_prevents_replacement(clock, monkeypatch):
    worker = decode_worker.DecodeWorker(command=["unused"])
    child = Child()

    def spawn(*args, **kwargs):
        worker.close(deadline=clock.now)  # shutdown saw no process while spawn was in progress
        return child

    monkeypatch.setattr(decode_worker, "subprocess", SimpleNamespace(Popen=spawn, PIPE=-1))
    monkeypatch.setattr(decode_worker, "threading", SimpleNamespace())  # no stderr thread
    with worker._lock, pytest.raises(decode_worker.DecodeRefusedError, match="worker_unavailable"):
        worker._spawn()
    assert child.events == ["kill", ("wait", 0)]
    worker._replace()
    with pytest.raises(decode_worker.DecodeRefusedError, match="worker_unavailable"):
        worker.decode("unused", "image/png")
    assert worker.generation == 1


def test_a_failed_join_does_not_skip_decoder_shutdown(clock):
    service, child = uploads()

    def fail(*, timeout):
        raise RuntimeError("join failed")

    service.janitor._thread = SimpleNamespace(is_alive=lambda: True, join=fail)
    with pytest.raises(RuntimeError, match="join failed"):
        service.close(deadline=11)
    assert child.events == ["kill", ("wait", 1)]


def test_ordinary_close_still_accepts_no_argument_workers():
    service = UploadService.__new__(UploadService)
    seen = []
    service.janitor = SimpleNamespace(close=lambda: seen.append("sweep"))
    service.worker = SimpleNamespace(close=lambda: seen.append("decoder"))
    assert service.close()
    assert seen == ["sweep", "decoder"]
