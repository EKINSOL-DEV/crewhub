"""One monotonic deadline per server, from the first stop signal through lifespan."""

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from functools import partial
from weakref import WeakSet

import anyio

from crewhub_loops import fault_record

# What the stop keeps for its last write (`reader_log`): two tries 100 ms apart, and the write.
LAST_WRITE_S = 0.45
# The workers stop a little earlier, so that the database lock can be waited for as well.
WORKERS_MARGIN_S = 0.5
# From the first stop signal through lifespan.
STOP_S = 4.0


@dataclass
class ShutdownClock:
    now: Callable[[], float] = time.monotonic
    deadline: float | None = None
    sharing_timed_out: bool = False
    # Set when the stop has written the read log and said what becomes of the database: from then
    # on the process may end itself, with the database held (`serve.end_itself`).
    hold_database: Callable[[float], bool] | None = None
    # What still wants to look at the database after the last write, when nobody writes any more. It
    # gets `remaining` and keeps to it.
    after_last_write: Callable[[Callable[[], float]], None] | None = None

    def begin(self) -> float:
        if self.deadline is None:
            self.deadline = self.now() + STOP_S
        return self.deadline

    def remaining(self) -> float:
        return max(0.0, self.begin() - self.now())

    def workers_deadline(self) -> float:
        """The end for everything that must stop before the last write. A worker that does not
        listen uses up its own time, never the time of that write."""
        return self.begin() - WORKERS_MARGIN_S

    def for_workers(self) -> float:
        return max(0.0, self.workers_deadline() - self.now())


_pools: list[ThreadPoolExecutor] = []


def process_pool(max_workers: int, name: str) -> ThreadPoolExecutor:
    """A pool that lives as long as the process. Its idle threads are not jobs, but Python cannot
    tell them apart: `close_process_pools` sends them home before anyone counts."""
    pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=name)
    _pools.append(pool)
    return pool


def close_process_pools() -> None:
    """At the end of the process only: these pools take no work afterwards."""
    for pool in _pools:
        pool.shutdown(wait=False)


class WorkersClosedError(RuntimeError):
    """The database has passed its final idle check."""


class _Request:
    """A marker with no reference to the request or the database."""

    __slots__ = ("__weakref__",)


_request: ContextVar[_Request] = ContextVar("database_request")


class DatabaseWorkers:
    """One tracker per connection. Never hold its lock across work or database access.

    An async caller can disappear before a worker even starts. Reserve before submitting,
    then release at actual completion or on a proven cancellation before entry. A failed
    idle check leaves the database open, including for follow-up work such as upload cleanup.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: set[object] = set()
        self._requests: WeakSet[_Request] = WeakSet()
        self._closed = False

    @contextmanager
    def request(self) -> Iterator[bool]:
        """FastAPI dispatches synchronous routes and dependencies through AnyIO itself.

        AnyIO copies the calling context before handing work to a thread. A response
        or ordinary exception means that dispatch finished. Release its marker even
        when a callback or traceback retains a context. Detached work reserves its
        own place. On cancellation the worker can still be running, so only then
        rely on the last context releasing its copy.
        """
        marker = _Request()
        with self._lock:
            admitted = not self._closed
            if admitted:
                self._requests.add(marker)
        if not admitted:
            yield False
            return
        token = _request.set(marker)
        del marker  # only the contexts should keep it alive, even on an exception
        interrupted = False
        try:
            yield True
        except BaseException as exc:
            # Includes raw task cancellation and generator exit during teardown.
            interrupted = not isinstance(exc, Exception)
            raise
        finally:
            if not interrupted:
                with self._lock:
                    self._requests.discard(_request.get())
            _request.reset(token)

    def reserve(self) -> Callable[[], None]:
        marker = object()
        with self._lock:
            if self._closed:
                raise WorkersClosedError("Database workers stopped")
            self._active.add(marker)

        def finish() -> None:
            with self._lock:
                self._active.discard(marker)

        return finish

    def seal_if_idle(self) -> bool:
        """Either exclude all later starts or tell the coordinator to leave the DB open."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self._active or self._requests:
                return False
            self._closed = True
            return True
        finally:
            self._lock.release()

    def submit[T](self, pool: Executor, fn: Callable[[], T]) -> Future[T]:
        """Preserve the real completion signal even if submit fails after queueing."""
        finish = self.reserve()
        claim: Future[T] = Future()

        def guarded() -> T:
            if not claim.set_running_or_notify_cancel():
                raise asyncio.CancelledError
            try:
                claim.set_result(fn())
            except BaseException as exc:
                claim.set_exception(exc)
            return claim.result()

        try:
            job = pool.submit(fault_record.carried(guarded))
        except BaseException:
            # A thread pool can enqueue the work before starting another thread fails.
            # Disarm it, or let the caller follow a job an existing worker already took.
            if claim.cancel():
                finish()
                raise
            job = claim
        job.add_done_callback(lambda _: finish())
        return job

    async def run_sync[T, **P](self, fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        return await self._run(anyio.to_thread.run_sync, partial(fn, *args, **kwargs))

    async def run_in_threadpool[T, **P](
        self, fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        """Track an explicit route offload while keeping Starlette's usual worker pool."""
        from starlette.concurrency import run_in_threadpool

        return await self._run(run_in_threadpool, partial(fn, *args, **kwargs))

    async def offload[T, **P](self, fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        return await self._run(run_daemon, partial(fn, *args, **kwargs))

    async def _run[T](
        self, launch: Callable[[Callable[[], T]], Awaitable[T]], fn: Callable[[], T]
    ) -> T:
        """A thread can lose its awaiting task. Give it ownership at its first step."""
        finish = self.reserve()
        claim: Future[None] = Future()

        def worker() -> T:
            if not claim.set_running_or_notify_cancel():
                raise asyncio.CancelledError
            try:
                return fn()
            finally:
                finish()

        try:
            return await launch(worker)
        finally:
            if claim.cancel():
                finish()

    def start_daemon(self, name: str, fn: Callable[[], None]) -> None:
        """Cover the handoff and completion of an existing background job."""
        finish = self.reserve()
        claim: Future[None] = Future()

        def worker() -> None:
            if not claim.set_running_or_notify_cancel():
                return
            try:
                fn()
            finally:
                finish()

        try:
            threading.Thread(target=worker, name=name, daemon=True).start()
        except BaseException:
            # start() may be interrupted after the OS thread was created.
            if claim.cancel():
                finish()
            raise


async def run_daemon[T, **P](fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Offload a bounded background operation without joining asyncio's default executor.
    Carry the caller's context as asyncio.to_thread does. Cancellation can only disarm a
    queued call, so the owner must track the actual worker while it uses the database.
    """
    context = copy_context()
    result: Future[T] = Future()

    def worker() -> None:
        if not result.set_running_or_notify_cancel():
            return
        try:
            result.set_result(context.run(fn, *args, **kwargs))
        except BaseException as exc:
            result.set_exception(exc)

    threading.Thread(target=worker, name="service-work", daemon=True).start()
    return await asyncio.wrap_future(result)
