"""CL-887: signal handling, request drain and app shutdown use one server's deadline."""

import signal
import socket
import threading
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock, call

import pytest
import uvicorn

from crewhub_loops import serve, sharing_port, shutdown
from crewhub_loops.api import main
from crewhub_loops.settings import Settings
from crewhub_loops.shutdown import ShutdownClock


@pytest.mark.parametrize(
    ("safe", "free", "left", "written"),
    [
        (True, True, 2, True),
        (False, True, 2, True),  # a worker that did not stop decides about the close only
        (True, False, 2, False),
        (True, True, 0, False),
    ],
)
def test_last_write_needs_a_free_database_and_time(monkeypatch, safe, free, left, written):
    db, log = Mock(), Mock()
    monkeypatch.setattr(main, "reader_log", log)
    db.lock_held.return_value = False
    db.lock.acquire.return_value = free
    main._finish_database(db, ShutdownClock(now=lambda: 0, deadline=left), safe=safe)
    # It waits for the lock only with the time the write itself does not need.
    db.lock.acquire.assert_called_once_with(timeout=max(0, left - main.LAST_WRITE_S))
    db.close_if_idle.assert_called_once_with(workers_stopped=safe and free)
    assert db.lock.release.called == free
    assert log.flush.called == written
    log.warn_unflushed.assert_called_once_with()


def test_workers_never_use_up_the_time_of_the_last_write():
    now = [0.0]
    clock = ShutdownClock(now=lambda: now[0])
    now[0] = clock.workers_deadline()  # every one of them took all it could get
    assert clock.for_workers() == 0
    assert clock.remaining() > main.LAST_WRITE_S


def _server(monkeypatch: pytest.MonkeyPatch) -> serve.Server:
    monkeypatch.setattr(uvicorn.Config, "configure_logging", lambda self: None)
    settings = cast(Settings, SimpleNamespace(host="127.0.0.1", port=8000))
    return serve.Server(serve.make_config(settings))


def test_repeated_sigterm_keeps_the_first_deadline_for_only_that_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_app = Mock()
    monkeypatch.setattr(main, "create_app", create_app)
    cleared: list[bool] = []
    monkeypatch.setattr(serve.desktop_proof, "clear_material", lambda: cleared.append(True))
    server, other = _server(monkeypatch), _server(monkeypatch)
    factory = server.config.app
    assert server.config.factory and isinstance(factory, serve.AppFactory)
    factory()
    clock = create_app.call_args.kwargs["shutdown"]
    assert clock is server.shutdown_clock and clock.deadline is None

    server.handle_exit(signal.SIGTERM, None)
    first = clock.deadline
    assert first is not None and server.should_exit and cleared == [True]
    server.handle_exit(signal.SIGTERM, None)
    assert clock.deadline == first and not server.force_exit
    assert other.shutdown_clock.deadline is None and not other.should_exit


@pytest.mark.parametrize(("left", "drain"), [(4.0, 3), (2.25, 1), (0.0, 0)])
async def test_exit_without_a_signal_charges_sharing_and_streams_before_the_request_drain(
    monkeypatch: pytest.MonkeyPatch, left: float, drain: int
) -> None:
    server = _server(monkeypatch)
    order: list[str] = []
    remaining = 4.0
    listeners: list[socket.socket] = []

    async def close_sharing() -> None:
        assert server.shutdown_clock.deadline is not None
        order.append("sharing")

    def close_streams() -> None:
        nonlocal remaining
        order.append("streams")
        remaining = left

    async def drain_requests(self: uvicorn.Server, sockets: list[socket.socket]) -> None:
        assert sockets is listeners
        assert self.config.timeout_graceful_shutdown == drain
        order.append("requests")

    monkeypatch.setattr(serve.desktop_proof, "clear_material", lambda: order.append("proof"))
    monkeypatch.setattr(type(server.shutdown_clock), "remaining", lambda self: remaining)
    monkeypatch.setattr(sharing_port, "close_all", close_sharing)
    monkeypatch.setattr(serve, "close_all", close_streams)
    monkeypatch.setattr(uvicorn.Server, "shutdown", drain_requests)
    await server.shutdown(listeners)
    assert order == ["proof", "sharing", "streams", "requests"]


async def test_timed_out_sharing_marks_the_database_busy_without_another_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _server(monkeypatch).shutdown_clock
    clock.begin()
    monkeypatch.setattr(type(clock), "remaining", lambda self: 0.75)
    cleanup = Mock()
    cleanup.done.return_value = False

    async def elapsed(
        tasks: tuple[object, ...], *, timeout: float
    ) -> tuple[set[object], set[object]]:
        assert tasks == (cleanup,) and timeout == 0.25
        return set(), set(tasks)

    close = Mock()
    loop = SimpleNamespace(create_task=Mock(return_value=cleanup), wait=elapsed)
    monkeypatch.setattr(serve, "asyncio", loop)
    await serve.close_sharing(clock, close)
    assert clock.sharing_timed_out
    cleanup.cancel.assert_called_once_with()
    await serve.close_sharing(clock, close)  # lifespan must not re-enter the same blocked lock
    close.assert_called_once_with()


@pytest.fixture
def ending(monkeypatch):
    """A finished stop with a job that did not listen. Records what happens, in order."""
    happened: list[object] = []
    monkeypatch.setattr(shutdown, "_pools", [])  # the real ones serve every later login test
    job = SimpleNamespace(daemon=False, join=lambda wait: happened.append(f"job had {wait}"))
    monkeypatch.setattr(serve.threading, "enumerate", lambda: [job])
    monkeypatch.setattr(serve.logging, "shutdown", lambda: happened.append("log out"))
    seconds = [0.0]
    clock = ShutdownClock(now=lambda: seconds[0], deadline=0)

    def end(*, failed: bool = False, free: bool = True, **how: bool) -> list[object]:
        def hold(wait: float) -> bool:
            if not free and seconds[0] < 5:  # the write ends 5 s after the four of the stop
                limit = serve.STILL_WAITING_S if seconds[0] else serve.OPEN_WRITE_S
                assert wait == pytest.approx(limit)
                seconds[0] += wait - 0.001  # a wait may end a little early
                happened.append("write open")
                return False
            happened.append("database held")
            return True

        clock.hold_database = hold
        serve.end_itself(clock, failed=failed, leave=happened.append, **how)
        return happened

    return SimpleNamespace(end=end, clock=clock, job=job, happened=happened)


@pytest.mark.parametrize("failed", [False, True])
def test_process_ends_itself_with_the_database_held_and_the_log_out(ending, failed, caplog):
    assert ending.end(failed=failed) == ["job had 0.5", "database held", "log out", int(failed)]
    assert [r.levelname for r in caplog.records] == ["WARNING"]  # seen after a deploy, code 0 too


@pytest.mark.parametrize("daemon", [False, True])  # Python would not wait for a watchdog's write
def test_process_never_ends_during_a_write_of_any_thread(ending, daemon, caplog):
    ending.job.daemon = daemon
    happened = ending.end(free=False)
    assert happened[-1] == ("database held" if daemon else 0)
    assert happened.index("write open") < happened.index("database held")
    waited = [r.args for r in caplog.records if "database is still in use" in r.message]
    assert waited == [
        (pytest.approx(4.8, abs=0.01),),
        (pytest.approx(9.8, abs=0.01),),
    ]  # it says for how long already, again and again


def test_a_write_that_nobody_can_finish_is_not_waited_for(ending, caplog):
    ending.clock.hold_database = lambda _: False  # at once: it is this thread's own
    serve.end_itself(ending.clock, failed=False, leave=pytest.fail)
    assert not caplog.records


@pytest.fixture
def signals(monkeypatch):
    """The signals the server gives itself. The real ones would end the test run."""
    sent: list[int] = []
    fake = SimpleNamespace(
        SIGTERM=signal.SIGTERM, SIGINT=signal.SIGINT, SIG_DFL=signal.SIG_DFL,
        signal=Mock(), raise_signal=sent.append,
    )  # fmt: skip
    monkeypatch.setattr(serve, "signal", fake)
    return sent


@pytest.mark.parametrize("sign", [signal.SIGTERM, signal.SIGINT])
@pytest.mark.parametrize("later", [0.0, 0.99, 1.01, 3.9, 4.1])
def test_a_second_signal_is_the_same_stop_or_a_new_one(monkeypatch, signals, sign, later):
    server = _server(monkeypatch)
    now = [50.0]
    server.shutdown_clock.now = lambda: now[0]
    monkeypatch.setattr(serve.desktop_proof, "clear_material", lambda: None)
    server.handle_exit(sign, None)
    # uvicorn sends itself again what it caught, before the database is held: never SIGTERM
    first = [sign] if sign == signal.SIGINT else []
    assert server.should_exit and server._captured_signals == first
    now[0] += later
    order = Mock()
    order.attach_mock(serve.signal.signal, "signal")
    monkeypatch.setattr(serve.signal, "raise_signal", order.raise_signal)
    server.handle_exit(sign, None)
    assert (server._captured_signals == [*first, sign]) is (later > serve.SAME_STOP_S)
    assert server.force_exit is (sign == signal.SIGINT and later > serve.SAME_STOP_S)
    # At once only when the stop is longer than its own four seconds. The default comes first:
    # with this handler the signal would come back here for ever.
    at_once = [call.signal(sign, signal.SIG_DFL), call.raise_signal(sign)]
    assert order.mock_calls == (at_once if later > 4 else [])


def test_ctrl_c_and_a_stop_signal_together_are_one_stop(monkeypatch, signals):
    for pair in ((signal.SIGINT, signal.SIGTERM), (signal.SIGTERM, signal.SIGINT)):
        server = _server(monkeypatch)
        for sign in pair:
            server.handle_exit(sign, None)
        assert server.terminated and not server.force_exit and signals == []
        assert signal.SIGTERM not in server._captured_signals


def test_the_stop_signal_ends_the_process_after_the_database_is_held(monkeypatch, signals):
    server, order = _server(monkeypatch), signals
    monkeypatch.setattr(uvicorn.Server, "run", lambda *_, **__: None)
    server.lifespan = SimpleNamespace(error_occurred=False, should_exit=False)
    server.terminated = True

    def end(clock, *, failed, terminated):
        assert terminated and not failed
        # one more Ctrl-C ends the wait for a write
        serve.signal.signal.assert_called_once_with(signal.SIGINT, signal.SIG_DFL)
        order.append("held")

    monkeypatch.setattr(serve, "end_itself", end)
    serve.serve(server, Mock(), Mock())
    assert order == ["held", signal.SIGTERM]


def test_a_job_does_not_change_how_the_process_ended(ending, signals):
    ending.end(terminated=True)
    assert signals == [signal.SIGTERM] and ending.happened[-2:] == ["log out", 0]
    # Ctrl-C and then SIGTERM, to the server only: with 0 systemd would leave it down.
    try:
        raise KeyboardInterrupt
    except KeyboardInterrupt:
        ending.end(terminated=True)
    assert signals == [signal.SIGTERM] * 2


def test_process_never_ends_itself_before_the_stop_said_its_lines(ending):
    serve.end_itself(ending.clock, failed=False, leave=ending.happened.append)
    assert ending.happened == []


def test_nothing_changes_when_no_thread_is_left(ending):
    ending.job.daemon = True
    assert ending.end() == ["database held"]


def test_an_idle_login_thread_is_not_a_job(monkeypatch, caplog):
    every, before = threading.enumerate, set(threading.enumerate())
    # An earlier test can have left a thread of its own: only the one made here counts.
    monkeypatch.setattr(
        serve.threading, "enumerate", lambda: [t for t in every() if t not in before]
    )
    monkeypatch.setattr(shutdown, "_pools", [])
    shutdown.process_pool(1, "login").submit(int).result()
    assert len(serve._jobs()) == 1
    clock = ShutdownClock(hold_database=lambda _: True)
    serve.end_itself(clock, failed=False, leave=pytest.fail)
    assert not caplog.records


@pytest.mark.parametrize("error, code", [(KeyboardInterrupt(), 0), (SystemExit(3), 3)])
def test_an_asked_stop_is_no_error_and_an_exit_code_is_kept(ending, error, code, caplog):
    try:
        raise error
    except BaseException:  # noqa: BLE001
        assert ending.end()[-1] == code
    assert "ended with an error" not in caplog.text


def test_error_that_ends_the_server_is_logged_and_in_the_exit_code(ending, caplog):
    try:
        raise OSError("the reason")
    except OSError:
        assert ending.end()[-1] == 1
    assert "the reason" in caplog.text


def test_the_stop_allows_the_exit_only_after_its_own_line(monkeypatch):
    db, clock = Mock(), ShutdownClock(now=lambda: 0, deadline=2)
    monkeypatch.setattr(main, "reader_log", Mock())
    db.lock_held.return_value = False
    db.close_if_idle.side_effect = lambda **_: clock.hold_database is None or pytest.fail("early")
    main._finish_database(db, clock, safe=False)
    db.close_if_idle.assert_called_once()
    assert clock.hold_database is not None
