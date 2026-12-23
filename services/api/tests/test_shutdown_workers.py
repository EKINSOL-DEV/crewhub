"""Step through shutdown synchronously. No real worker, network, disk or clock."""

import asyncio
import inspect
import sqlite3
from concurrent.futures import Future
from contextlib import closing, nullcontext
from contextvars import copy_context
from functools import partial
from types import SimpleNamespace, coroutine
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import APIRouter, FastAPI, Response

from crewhub_loops import sharing_port, shutdown
from crewhub_loops.api import main, security, stream
from crewhub_loops.api.routers import (
    agent_terminal,
    auth,
    desktop_lead,
    desktop_sharing,
    host_tasks,
    hosts,
    lead_starts,
    leads,
    pane_work,
    service_setup,
    setup,
)
from crewhub_loops.api.routers import desktop_assistant as assistant_route
from crewhub_loops.auth.service import AuthService
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import claude_install, desktop_assistant, reader_log
from crewhub_loops.links.service import LinksService
from crewhub_loops.shutdown import ShutdownClock, WorkersClosedError
from crewhub_loops.uploads import service as uploads


@pytest.fixture
def db():
    with closing(Database(":memory:")) as database:
        yield database


def stop(db):
    main._finish_database(db, ShutdownClock(now=lambda: 1, deadline=1), safe=True)


def still_in_use(db):
    stop(db)
    assert db.pragma("foreign_keys") == 1


def closes(db):
    stop(db)
    with pytest.raises(sqlite3.ProgrammingError):
        db.pragma("foreign_keys")


@coroutine
def handoff(work):
    return (yield work)


@pytest.mark.parametrize("outcome", ["queued", "running", "returned", "raised"])
def test_implicit_fastapi_worker_keeps_the_database_through_its_write(db, monkeypatch, outcome):
    # Keep FastAPI's actual sync route dispatch. Only replace AnyIO's queue and thread.
    @coroutine
    def enqueue(fn, *args):
        return (yield copy_context(), partial(fn, *args))

    def disconnect():
        with pytest.raises(asyncio.CancelledError):
            caller.run(step.throw, asyncio.CancelledError())

    router = APIRouter()

    @router.post("/api/write")
    def write():
        if outcome == "running":
            disconnect()
        still_in_use(db)
        with db.write() as conn:
            conn.execute("CREATE TABLE sample AS SELECT 1 AS saved")
        if outcome == "raised":
            raise RuntimeError("after commit")
        return Response(status_code=204)

    monkeypatch.setattr(main.anyio.to_thread, "run_sync", enqueue)
    app = FastAPI()
    app.state.chl = SimpleNamespace(db=db)
    app.add_middleware(main._RequestWorkers)
    app.include_router(router)
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/write",
        "query_string": b"",
        "headers": [],
    }
    send = AsyncMock()
    caller = copy_context()
    step = app(scope, AsyncMock(), send)
    worker, work = caller.run(step.send, None)
    if outcome == "queued":
        disconnect()
        still_in_use(db)  # only the queue holds a copy until it discards this job
    elif outcome == "raised":
        with pytest.raises(RuntimeError, match="after commit") as failure:
            worker.run(work)
        with pytest.raises(RuntimeError, match="after commit"):
            caller.run(step.throw, failure.value)
    else:
        result = worker.run(work)
        assert db.query_one("SELECT saved FROM sample")[0] == 1
        if outcome == "returned":
            with pytest.raises(StopIteration):
                caller.run(step.send, result)
            assert send.await_args_list[0].args[0]["status"] == 204
    # A completed worker can leave its context in a callback or exception traceback.
    # Only cancellation requires waiting for AnyIO to release its copy.
    if outcome in {"queued", "running"}:
        del worker
    closes(db)


@pytest.mark.parametrize("has_child", [False, True])
def test_finished_stream_leaves_only_actual_background_work_tracked(db, has_child):
    async def stream(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await handoff((copy_context(), db.workers.reserve() if has_child else None))
        await send({"type": "http.response.body", "body": b""})

    app = SimpleNamespace(state=SimpleNamespace(chl=SimpleNamespace(db=db)))
    scope = {"type": "http", "path": "/api/events", "app": app}
    step = main._RequestWorkers(stream)(scope, AsyncMock(), AsyncMock())
    child, finish = step.send(None)
    still_in_use(db)
    with pytest.raises(StopIteration):
        step.send(None)
    if finish is not None:
        still_in_use(db)
        child.run(finish)
    closes(db)


async def test_sealed_database_refuses_a_late_request_before_dispatch(db):
    closes(db)
    app = SimpleNamespace(state=SimpleNamespace(chl=SimpleNamespace(db=db)))
    scope = {"type": "http", "path": "/api/write", "app": app}
    dispatch, send = AsyncMock(), AsyncMock()
    await main._RequestWorkers(dispatch)(scope, AsyncMock(), send)
    dispatch.assert_not_awaited()
    assert send.await_args_list[0].args[0]["status"] == 503


async def test_startup_inventory_and_requests_without_workers_pass_through(db):
    dispatch = AsyncMock()
    middleware = main._RequestWorkers(dispatch)
    state = SimpleNamespace()
    scope = {"type": "http", "path": "/api/health", "app": SimpleNamespace(state=state)}
    await middleware({"type": "lifespan"}, AsyncMock(), AsyncMock())
    await middleware(scope, AsyncMock(), AsyncMock())
    state.chl = SimpleNamespace(db=None)
    await middleware(scope, AsyncMock(), AsyncMock())
    state.chl.db = db
    await middleware(scope, AsyncMock(), AsyncMock())
    assert dispatch.await_count == 4
    closes(db)


def test_shutdown_excludes_late_workers_and_a_double_release_cannot_hide_a_writer(db):
    first, second = db.workers.reserve(), db.workers.reserve()
    first()
    first()
    still_in_use(db)
    second()
    closes(db)
    pool = Mock()
    with pytest.raises(WorkersClosedError):
        db.workers.submit(pool, Mock())
    pool.submit.assert_not_called()


def test_shutdown_does_not_wait_for_a_registration_in_progress(db):
    with db.workers._lock:
        still_in_use(db)
    closes(db)


def test_shutdown_does_not_reenter_the_lock_of_a_request_on_the_same_thread(db):
    with db.write() as conn:
        stop(db)
        assert conn.in_transaction
        finish = db.workers.reserve()
    finish()
    closes(db)


def test_a_failed_pool_submission_releases_its_place(db):
    pool = Mock()
    pool.submit.side_effect = RuntimeError
    work = Mock()
    with pytest.raises(RuntimeError):
        db.workers.submit(pool, work)
    closes(db)
    with pytest.raises(asyncio.CancelledError):
        pool.submit.call_args.args[0]()  # queued before the pool could start its thread
    work.assert_not_called()


def test_a_submission_error_after_an_existing_worker_took_the_job_preserves_its_result(db):
    def submit(work):
        work()
        still_in_use(db)
        raise RuntimeError

    pool = Mock()
    pool.submit.side_effect = submit
    assert db.workers.submit(pool, lambda: "created").result() == "created"
    closes(db)


@pytest.mark.parametrize("route", ["login", "device", "setup"])
@pytest.mark.parametrize("running", [False, True])
def test_disconnected_account_request_keeps_the_database_until_the_job_ends(
    db, monkeypatch, route, running
):
    state = SimpleNamespace(db=db)
    request = SimpleNamespace(headers={}, cookies={})
    service = Mock()
    pool = Mock()
    future = Future()
    pool.submit.return_value = future
    if route == "setup":
        monkeypatch.setattr(setup, "_POOL", pool)
        monkeypatch.setattr(setup, "parse_capped", AsyncMock(return_value=Mock()))
        monkeypatch.setattr(setup, "asyncio", SimpleNamespace(wrap_future=handoff))
        task = setup.setup_admin(request, service, state)
    else:
        service.admit_login.return_value.trusted = route == "device"
        monkeypatch.setattr(auth, "_TRUSTED_POOL" if route == "device" else "_LOGIN_POOL", pool)
        body = b'{"id":"sample","password":"example"}'
        monkeypatch.setattr(auth, "_read_capped_body", AsyncMock(return_value=body))
        monkeypatch.setattr(auth, "asyncio", SimpleNamespace(wrap_future=handoff))
        task = auth.login(request, service, state)
    assert task.send(None) is future
    still_in_use(db)  # submitted, the pool has not yet started it
    if running:
        assert future.set_running_or_notify_cancel()
    with pytest.raises(asyncio.CancelledError):
        task.throw(asyncio.CancelledError())
    assert future.cancel() is not running
    if running:
        still_in_use(db)  # hashing may still be followed by a database write
        service.release_login.assert_not_called()
        future.set_result(None)
    if route != "setup":
        service.release_login.assert_called_once_with(service.admit_login.return_value)
    closes(db)


@pytest.mark.parametrize("trusted", [True, False])
def test_login_admission_does_not_touch_the_database_until_verification(db, trusted):
    service = AuthService(db, hasher=Mock())
    service.devices = Mock()
    service.devices.nonce_for.return_value = "device" if trusted else None
    service.store = Mock()
    service.store.get_user.side_effect = sqlite3.OperationalError
    ticket = service.admit_login("Sample")
    assert ticket.trusted is trusted
    service.store.get_user.assert_not_called()
    with pytest.raises(sqlite3.OperationalError):
        service.login("Sample", "example", user_agent=None, ticket=ticket)
    service.store.get_user.assert_called_once_with("sample")
    service.release_login(ticket)
    service.release_login(service.admit_login("Sample"))


@pytest.mark.parametrize("running", [False, True])
def test_cancelled_pane_sweeper_tracks_the_actual_sweep(db, monkeypatch, running):
    state = SimpleNamespace(db=db)
    monkeypatch.setattr(main, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(main.anyio.to_thread, "run_sync", handoff)
    task = main._pane_sweeper(state)

    def interrupt():
        with pytest.raises(asyncio.CancelledError):
            task.throw(asyncio.CancelledError())

    def sweep(arg):
        assert arg is state
        interrupt()
        still_in_use(db)

    monkeypatch.setattr(main.pane_service, "sweep", sweep)
    worker = task.send(None)
    still_in_use(db)
    if running:
        worker()
    else:
        interrupt()
        with pytest.raises(asyncio.CancelledError):
            worker()
    closes(db)


@pytest.fixture
def threads(monkeypatch):
    queued = {}

    def fake(*, name, target, daemon):
        assert daemon and name not in queued
        return SimpleNamespace(start=lambda: queued.update({name: target}))

    monkeypatch.setattr(shutdown, "threading", SimpleNamespace(Thread=fake))
    return queued


def test_cancelled_sharing_write_stays_tracked_without_the_default_executor(
    db, threads, monkeypatch
):
    state = SimpleNamespace(db=db, bus=None)
    monkeypatch.setattr(
        shutdown,
        "asyncio",
        SimpleNamespace(wrap_future=handoff, CancelledError=asyncio.CancelledError),
    )

    def write(*args, **kwargs):
        assert future.running()
        with pytest.raises(asyncio.CancelledError):
            step.throw(asyncio.CancelledError())
        still_in_use(db)

    monkeypatch.setattr(desktop_sharing.desktop_sharing, "set_host", write)
    step = desktop_sharing._change(state, Mock(), "owner", "owner", None)
    future = step.send(None)
    still_in_use(db)
    threads["service-work"]()
    assert future.result() is None
    closes(db)


def test_cancelled_sharing_read_never_touches_a_closed_connection(db, threads, monkeypatch):
    monkeypatch.setattr(
        shutdown,
        "asyncio",
        SimpleNamespace(wrap_future=handoff, CancelledError=asyncio.CancelledError),
    )
    port = sharing_port.SharingPort(None, "127.0.0.1", 0, workers=db.workers)
    read = Mock()
    step = port.reconcile(read)
    pending = step.send(None)
    still_in_use(db)
    with pytest.raises(asyncio.CancelledError):
        step.throw(asyncio.CancelledError())
    closes(db)
    threads["service-work"]()
    read.assert_not_called()
    assert isinstance(pending.exception(), asyncio.CancelledError)


@pytest.mark.parametrize(
    ("job", "name"), [(desktop_assistant, "assistant-setup"), (claude_install, "claude-install")]
)
def test_desktop_job_keeps_the_database_through_the_completion_audit(
    db, threads, monkeypatch, job, name
):
    settings = Mock()
    outcomes = []
    monkeypatch.setattr(job, "try_lock", lambda _: 0)
    monkeypatch.setattr(job, "status_path", Mock())
    monkeypatch.setattr(job, "write_state", Mock())
    monkeypatch.setattr(job, "read_state", Mock(return_value={"answer": "ok"}))
    monkeypatch.setattr(job, "write_tx", lambda *args: nullcontext())

    def audit(tx, *, outcome, **kwargs):
        outcomes.append(outcome)
        if outcome == "finished":
            still_in_use(db)

    monkeypatch.setattr(job.audit, "record", audit)
    if job is desktop_assistant:
        monkeypatch.setattr(job, "plan", lambda _: {"digest": "example"})
        monkeypatch.setattr(job, "rules", Mock())
        monkeypatch.setattr(job, "model_list", Mock())
        monkeypatch.setattr(job, "_environment", Mock())
        monkeypatch.setattr(job, "folder_path", Mock())
        monkeypatch.setattr(job, "argv", Mock())
        monkeypatch.setattr(job, "refusal_sentence", Mock())
        monkeypatch.setattr(
            job, "_run", lambda *args: job._finish(settings, db, None, "owner", 1, "ok", [])
        )
        job.start(
            settings, db, None, "owner", kind="codex", model="", effort="", plan_digest="example"
        )
    else:
        monkeypatch.setattr(job, "offer", lambda _: ({"digest": "example"}, None))
        monkeypatch.setattr(job, "_MEMORY_HOLD", [False])
        monkeypatch.setattr(
            job, "_run", lambda *args: job._finish(settings, db, None, "owner", 1, "ok")
        )
        job.start(settings, db, None, "owner", "example", env=Mock())
    assert outcomes == ["started"]
    still_in_use(db)
    threads[name]()
    assert outcomes == ["started", "finished"]
    closes(db)


def test_desktop_thread_start_failure_does_not_hold_the_database(db, monkeypatch):
    thread = Mock()
    thread.return_value.start.side_effect = RuntimeError
    monkeypatch.setattr(shutdown, "threading", SimpleNamespace(Thread=thread))
    with pytest.raises(RuntimeError):
        db.workers.start_daemon("example", Mock())
    closes(db)


def test_interrupted_daemon_start_disarms_a_late_writer(db, monkeypatch):
    thread = Mock()
    thread.return_value.start.side_effect = KeyboardInterrupt
    monkeypatch.setattr(shutdown, "threading", SimpleNamespace(Thread=thread))
    writer = Mock()
    with pytest.raises(KeyboardInterrupt):
        db.workers.start_daemon("example", writer)
    closes(db)
    # The OS thread can already exist when its creator is interrupted during start.
    thread.call_args.kwargs["target"]()
    writer.assert_not_called()


@pytest.fixture
def batch(monkeypatch):
    pending = {("agent", "sample", "GET", "route", 200, "minute"): [3, "project"]}
    monkeypatch.setattr(reader_log, "_counts", pending)
    monkeypatch.setattr(reader_log, "_rows", [])
    monkeypatch.setattr(reader_log, "_writing", 0)
    monkeypatch.setattr(reader_log, "_timer", Mock())
    monkeypatch.setattr(reader_log, "_flushed_at", 0)
    monkeypatch.setattr(reader_log, "_pruned_at", 0)
    monkeypatch.setattr(reader_log, "time", SimpleNamespace(monotonic=lambda: 60))
    return pending


@pytest.fixture
def reads(db):
    with db.exclusive("test table") as conn:
        conn.execute(
            "CREATE TABLE reader_reads (ts, agent_id, fingerprint, method, route, project,"
            " status, minute, hits)"
        )
        conn.execute(
            "CREATE UNIQUE INDEX once ON reader_reads"
            " (agent_id, fingerprint, method, route, status, minute) WHERE minute IS NOT NULL"
        )
    return lambda: [row["hits"] for row in db.query("SELECT hits FROM reader_reads")]


def stop_in_time(db, *, safe=True):
    main._finish_database(db, ShutdownClock(now=lambda: 0, deadline=2), safe=safe)


UNSURE = "Shutdown could not confirm the final read log write (3 reads)"
LEFT_OPEN = "Database left open at shutdown because a worker may still be using it"


def test_stop_says_which_reads_an_open_transaction_still_holds(
    db, batch, reads, monkeypatch, caplog
):
    insert = reader_log._insert

    def stop_before_the_commit(*args):
        insert(*args)
        assert not batch
        stop_in_time(db)

    monkeypatch.setattr(reader_log, "_insert", stop_before_the_commit)
    reader_log.flush(db)
    assert caplog.messages == [UNSURE, LEFT_OPEN]
    assert reads() == [3]


def test_a_stored_batch_is_never_reported_once_the_database_is_free(db, batch, reads, monkeypatch):
    # CL-922: the mark used to outlive the commit, so a stop in between warned about stored rows.
    seen = []
    release = type(db.lock).release

    def spy(lock):
        if not batch:
            seen.append((lock._block.active, reader_log._writing))
        release(lock)

    monkeypatch.setattr(type(db.lock), "release", spy)
    reader_log.flush(db)
    # The write block leaves the lock first, then the outer hold: that one frees the database.
    assert seen[-1] == (None, 0)
    monkeypatch.undo()
    assert reads() == [3]


def test_reads_kept_out_by_a_late_write_are_stored_before_the_process_ends(db, batch, reads):
    clock = ShutdownClock(now=lambda: 0, deadline=2)
    with db.write():  # still open when the stop wants to write
        main._finish_database(db, clock, safe=True)
        assert not clock.hold_database(0)
    assert reads() == []
    assert clock.hold_database(0)
    assert reads() == [3]


def test_late_timer_leaves_the_batch_to_the_shutdown_coordinator(db, batch, reads):
    assert db.workers.seal_if_idle()
    reader_log.flush(db)
    assert batch
    assert reads() == []


@pytest.mark.parametrize("busy", ["job", "worker that did not stop"])
def test_stop_writes_the_reads_while_something_keeps_the_database(db, batch, reads, caplog, busy):
    finish = db.workers.reserve() if busy == "job" else Mock()
    stop_in_time(db, safe=busy == "job")
    assert reads() == [3]
    assert caplog.messages == [LEFT_OPEN]
    assert db.pragma("busy_timeout") == 5000
    reader_log.flush(db)  # a timer that comes late
    with db.write() as conn:  # the job goes on
        conn.execute("INSERT INTO reader_reads (hits) VALUES (1)")
    finish()
    assert reads() == [3, 1]


@pytest.mark.parametrize("moment", ["queued", "cancelled"])
def test_stop_writes_a_read_whose_own_write_never_ran(db, batch, reads, monkeypatch, moment):
    """The answer is out, the thread that stores its log line has not started."""
    batch.clear()

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200})

    monkeypatch.setattr(shutdown.anyio.to_thread, "run_sync", handoff)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/tickets",
        "app": SimpleNamespace(state=SimpleNamespace(chl=SimpleNamespace(db=db))),
        "state": {"reader_log": ("agent", "f" * 12, False)},
    }
    step = security.ReaderReadLog(app)(scope, AsyncMock(), AsyncMock())
    step.send(None)
    if moment == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            step.throw(asyncio.CancelledError())
    stop_in_time(db)
    if moment == "queued":
        assert [row["status"] for row in db.query("SELECT status FROM reader_reads")] == [200]
        step.close()
    assert not reader_log._rows


def test_a_read_waits_for_the_next_write_when_the_database_refuses_one(
    db, batch, reads, monkeypatch
):
    with monkeypatch.context() as busy:
        busy.setattr(db, "write", Mock(side_effect=sqlite3.OperationalError("database is locked")))
        reader_log.flush(db)
        assert batch
        busy.setattr(reader_log, "WAITING_MAX", 0)
        reader_log.flush(db)
        assert not batch  # it never grows without a bound
    batch[("agent", "sample", "GET", "route", 200, "minute")] = [2, None]
    reader_log.flush(db)
    assert reads() == [2]


def test_stop_writes_the_hits_and_leaves_the_due_retention_to_the_next_start(
    db, batch, reads, monkeypatch
):
    monkeypatch.setattr(reader_log, "_pruned_at", -reader_log.PRUNE_EVERY_S)
    with db.write() as conn:
        conn.execute("INSERT INTO reader_reads (ts, hits) VALUES ('2000', 9)")
    db.workers.reserve()
    stop_in_time(db)
    assert reads() == [9, 3]


@pytest.fixture
def upload(db, monkeypatch):
    service = uploads.UploadService.__new__(uploads.UploadService)
    service.db = db
    monkeypatch.setattr(uploads.store, "discard", Mock())
    monkeypatch.setattr(uploads.anyio.to_thread, "run_sync", handoff)
    return service


@pytest.mark.parametrize("when", ["queued", "writing", "committed"])
def test_cancelled_attachment_hands_off_temp_file_and_undo_exactly_once(db, threads, upload, when):
    tmp, row, undo = Mock(), Mock(), Mock()

    def interrupt():
        with pytest.raises(asyncio.CancelledError):
            step.throw(asyncio.CancelledError())

    def write():
        if when == "writing":
            interrupt()
            still_in_use(db)
        return row

    commit = Mock(side_effect=write)
    step = upload.commit_file(tmp, commit, undo=undo)
    worker = step.send(None)
    still_in_use(db)
    if when == "queued":
        interrupt()
        closes(db)
        worker()
        commit.assert_not_called()
        uploads.store.discard.assert_called_once_with(tmp)
        assert not threads
        return
    worker()
    if when == "committed":
        still_in_use(db)
        interrupt()
    uploads.store.discard.assert_not_called()
    still_in_use(db)
    undo.assert_not_called()
    threads["upload-cleanup"]()
    undo.assert_called_once_with(row)
    closes(db)


def test_cancelled_picture_swap_finishes_without_removing_the_committed_picture(db, upload):
    def swap():
        with pytest.raises(asyncio.CancelledError):
            step.throw(asyncio.CancelledError())
        still_in_use(db)

    step = upload.commit_file(Mock(), swap)
    step.send(None)()
    uploads.store.discard.assert_not_called()
    closes(db)


def test_failed_cleanup_launch_leaves_an_unbound_draft_for_the_janitor(
    db, upload, monkeypatch, caplog
):
    thread = Mock()
    thread.return_value.start.side_effect = RuntimeError("unreported worker detail")
    monkeypatch.setattr(shutdown, "threading", SimpleNamespace(Thread=thread))
    undo = Mock()
    step = upload.commit_file(Mock(), Mock(), undo=undo)
    step.send(None)()
    with pytest.raises(asyncio.CancelledError):
        step.throw(asyncio.CancelledError())
    thread.return_value.start.assert_called_once()
    undo.assert_not_called()
    uploads.store.discard.assert_not_called()
    assert caplog.messages == ["Upload cleanup worker could not start, leaving draft to janitor"]
    closes(db)


@pytest.mark.parametrize("fails", [True, False])
def test_upload_returns_the_row_or_discards_the_temp_file_on_failure(db, upload, fails):
    tmp, row, undo = Mock(), Mock(), Mock()
    write = Mock(side_effect=ValueError if fails else None, return_value=row)
    step = upload.commit_file(tmp, write, undo=undo)
    step.send(None)()
    if fails:
        with pytest.raises(ValueError):
            step.send(None)
        uploads.store.discard.assert_called_once_with(tmp)
    else:
        with pytest.raises(StopIteration) as done:
            step.send(None)
        assert done.value.value is row
        uploads.store.discard.assert_not_called()
    undo.assert_not_called()
    closes(db)


def disconnect_before_start(db, step, worker=None):
    if worker is None:
        worker = step.send(None)
    still_in_use(db)
    with pytest.raises(asyncio.CancelledError):
        step.throw(asyncio.CancelledError())
    closes(db)
    with pytest.raises(asyncio.CancelledError):
        worker()


@pytest.mark.parametrize("running", [False, True])
def test_disconnect_after_owner_check_protects_the_start_request_write(db, monkeypatch, running):
    @coroutine
    def submit(fn, *args):
        return (yield partial(fn, *args))

    def disconnect():
        with pytest.raises(asyncio.CancelledError):
            step.throw(asyncio.CancelledError())

    def create(*args):
        disconnect()
        still_in_use(db)

    owner = Mock(return_value=True)
    write = Mock(side_effect=create)
    monkeypatch.setattr(lead_starts, "is_owner", owner)
    monkeypatch.setattr(lead_starts.lead_starts, "request_start", write)
    monkeypatch.setattr(main.anyio.to_thread, "run_sync", submit)
    state = SimpleNamespace(db=db, settings=SimpleNamespace(owner_user_id="owner"))
    step = lead_starts.request_start("example", SimpleNamespace(id="owner"), state)
    check = step.send(None)
    worker = step.send(check())
    owner.assert_called_once_with(db, "owner", "owner")
    still_in_use(db)
    if running:
        worker()
        write.assert_called_once_with(db, "example", "owner")
        closes(db)
    else:
        disconnect()
        closes(db)
        with pytest.raises(asyncio.CancelledError):
            worker()
        write.assert_not_called()


def test_disconnect_disarms_the_session_refresh_before_the_route_runs(db, monkeypatch):
    resolve, route = Mock(), AsyncMock()
    monkeypatch.setattr(security, "resolve_principal", resolve)
    monkeypatch.setattr(main.anyio.to_thread, "run_sync", handoff)
    app = SimpleNamespace(
        state=SimpleNamespace(chl=SimpleNamespace(db=db)), dependency_overrides={}
    )
    scope = {"type": "http", "method": "GET", "path": "/api/team", "headers": [], "app": app}
    disconnect_before_start(db, security.AuthGuard(route)(scope, AsyncMock(), AsyncMock()))
    resolve.assert_not_called()
    route.assert_not_awaited()


def test_disconnect_disarms_stream_revalidation_before_it_refreshes_the_session(db, monkeypatch):
    refresh = Mock()
    monkeypatch.setattr(stream, "TIMING", stream.Timing(clock=lambda: 0, revalidate=0))
    monkeypatch.setattr(main.anyio.to_thread, "run_sync", handoff)
    events = stream.stream_events(
        db, SimpleNamespace(closing=False), after=0, flt=Mock(), revalidate=refresh
    )
    disconnect_before_start(db, anext(events))
    refresh.assert_not_called()


@pytest.mark.parametrize(
    "route",
    [
        agent_terminal.open_view,
        agent_terminal.read_view,
        agent_terminal.heartbeat_view,
        agent_terminal.activity_view,
        agent_terminal.enable_input,
        agent_terminal.send_key,
        agent_terminal.send_text,
        agent_terminal.answer_trust,
        agent_terminal.close_view,
        pane_work.pane_work,
        pane_work.answer_pane_work,
        pane_work.check_lease,
        host_tasks.read_tasks,
        host_tasks.answer_task,
        hosts.put_report,
        lead_starts.host_lead_starts,
        lead_starts.host_lead_start_answer,
        lead_starts.host_lead_first_key,
        desktop_lead.post_lead,
        leads.post_server_lead,
        assistant_route.post_trust_terminal,
        service_setup.post_setup_code,
    ],
)
def test_disconnect_disarms_queued_route_writes_including_pane_audits(db, monkeypatch, route):
    @coroutine
    def run_sync(fn, *args):
        if fn is leads.require_owner:
            return None
        if fn is desktop_lead._lists:
            return (), ()
        if fn is hosts.host_service.is_folders_only:
            return False
        return (yield fn)

    monkeypatch.setattr(main.anyio.to_thread, "run_sync", run_sync)
    monkeypatch.setattr(agent_terminal, "_session_of", lambda _: "sample")
    monkeypatch.setattr(assistant_route, "_owner", AsyncMock())
    monkeypatch.setattr(desktop_lead, "_owner", AsyncMock())
    monkeypatch.setattr(host_tasks, "read_capped_body", AsyncMock())
    monkeypatch.setattr(host_tasks, "HostTaskAnswer", Mock())
    monkeypatch.setattr(pane_work, "read_capped_body", AsyncMock())
    monkeypatch.setattr(pane_work, "PaneAnswerIn", Mock())
    monkeypatch.setattr(hosts, "parse_capped", AsyncMock(return_value=Mock()))
    args = {name: Mock() for name in inspect.signature(route).parameters}
    args["state"].db = db
    if "request" in args:
        args["request"].headers = {"origin": "example"}
        args["request"].scope = {"server": ("example", None)}
    disconnect_before_start(db, route(**args))


@pytest.mark.parametrize("phase", ["stale", "initial", "write", "error", "reread"])
def test_background_link_refresh_cannot_touch_the_database_after_close(db, monkeypatch, phase):
    service = LinksService(SimpleNamespace(db=db), Mock(), Mock())
    service.get = Mock()
    service._store = Mock()
    error = "failed" if phase == "error" else None
    service.fetcher.fetch = AsyncMock(return_value=Mock(skipped=False, error=error))
    monkeypatch.setattr(main.anyio.to_thread, "run_sync", handoff)
    if phase == "stale":
        disconnect_before_start(db, service.refresh_stale_in_background("example"))
        return
    step = service.fetch("example")
    work = step.send(None)
    if phase != "initial":
        work = step.send(work())
    if phase == "reread":
        work = step.send(work())
    disconnect_before_start(db, step, work)
    assert service.get.call_count == int(phase != "initial")
    assert service._store.call_count == int(phase == "reread")


def test_ticket_lookup_finishes_an_active_read_and_skips_one_queued_after_shutdown(db, monkeypatch):
    service = LinksService(SimpleNamespace(db=db), Mock(), Mock())

    def lookup(*args):
        still_in_use(db)
        return {"title": "sample", "status": "active"}

    query = Mock(side_effect=lookup)
    monkeypatch.setattr(db, "query_one", query)
    assert service._lookup_ticket("TEST-1").title == "sample"
    closes(db)
    assert service._lookup_ticket("TEST-2") is None
    query.assert_called_once()
