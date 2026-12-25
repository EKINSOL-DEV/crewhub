"""Bound the time a host writer can spend waiting for trusted, pure veto checks.

The worker receives an immutable change and a callable only. No transaction, writer or
principal is handed to it. A stuck callback cannot be killed safely, so its slot stays
occupied until it returns. Saturation fails closed without queuing more work.
"""

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from contextvars import ContextVar
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic
from typing import TYPE_CHECKING, Any, Protocol
from weakref import WeakKeyDictionary

from crewhub_loops import fault_record

if TYPE_CHECKING:
    from crewhub_loops.db.connection import Database

log = logging.getLogger(__name__)
MOST_FAULTS = 3
WITHIN_S = 3600.0
AGAIN_S = 60.0  # a required check that stands still is tried again this often
SLOW_S = 0.1  # an answer in time that took this long is counted, and is no fault
OFTEN_SLOW = 10  # within `WITHIN_S`: then the admins are told
_MOST_COUNTED = 1000
checking: ContextVar[bool] = ContextVar("a plugin checks a write", default=False)

_MAX_SECONDS = 0.1
_slots = BoundedSemaphore(4)


def deadline() -> float:
    return monotonic() + _MAX_SECONDS


class Watch:
    """The one place of one plugin of somebody else (`plugin_vetoes`), and its faults. Its required
    checks and the others are counted apart, so that neither decides what happens to the other."""

    def __init__(self, plugin: str, title: str, *, clock: Callable[[], float] = monotonic) -> None:
        self.plugin, self.title = plugin, title
        self.slots = BoundedSemaphore(1)
        self.still = False  # its other checks failed too often and are not asked any more
        self.stopped = False  # its required checks did: they refuse, and are tried now and then
        self.required = False  # what was asked last, for whoever counts the fault
        self._faults: deque[float] = deque()
        self._required_faults: deque[float] = deque()
        self._tried = 0.0
        self._slow: deque[float] = deque(maxlen=_MOST_COUNTED)
        self._lock = Lock()
        self._clock = clock
        self._began: float | None = None  # of the last question: when the plugin really ran
        self._ran = 0.0

    def run(self, check: Callable[[Any], bool], change: Any) -> bool:
        """The runner that core gives the plugin, on the thread of its question."""
        self._began = began = monotonic()
        try:
            return check(change)
        finally:
            self._ran += monotonic() - began
            self._began = None

    def ran(self) -> float:
        """How long the plugin ran since this was asked last, also when it has not come back."""
        began, ran = self._began, self._ran
        self._ran = 0.0
        return ran if began is None else ran + monotonic() - began

    def hangs(self) -> bool:
        """Asked inside a write, and there is one write at a time: a taken place is an old one."""
        if not self.slots.acquire(blocking=False):
            return True
        self.slots.release()
        return False

    def fault(self) -> None:
        """Of the check that was asked last."""
        faults = self._required_faults if self.required else self._faults
        with self._lock:
            now = self._clock()
            faults.append(now)
            while now - faults[0] >= WITHIN_S:
                faults.popleft()
            many = len(faults) >= MOST_FAULTS
            if self.required:
                self.stopped, self._tried = self.stopped or many, now
            else:
                self.still = self.still or many
        if self.required and self.stopped:
            log.error("plugin %s: its required check stands still and refuses", self.plugin)
        elif self.still and not self.required:
            log.error("plugin %s: its check stands still, writes go on without it", self.plugin)
        else:
            log.warning("plugin %s: its check gave no usable answer", self.plugin)

    def may_try(self) -> bool:
        """Ask a required check: always while it works, else one write a minute."""
        with self._lock:
            now = self._clock()
            if self.stopped and now - self._tried < AGAIN_S:
                return False
            self._tried = now
            return True

    def works(self) -> None:
        """A required check that stood still gave an answer: it is asked as before."""
        with self._lock:
            if self.stopped:
                self.stopped = False
                self._required_faults.clear()

    def answered(self, took: float) -> None:
        """In time. A slow one costs everybody who saves something that much, so it is counted."""
        if took >= SLOW_S:
            with self._lock:
                self._slow.append(self._clock())

    def slow(self) -> int:
        """How often it answered slowly within the hour, once that is often; else 0."""
        with self._lock:
            now = self._clock()
            while self._slow and now - self._slow[0] >= WITHIN_S:
                self._slow.popleft()
            return len(self._slow) if len(self._slow) >= OFTEN_SLOW else 0

    def again(self) -> None:
        """An admin switched the plugin on: it is asked again, and the count starts at zero."""
        with self._lock:
            self.still = self.stopped = False
            self._faults.clear()
            self._required_faults.clear()
            self._slow.clear()


class Asks(Protocol):
    """`plugin_vetoes.Vetoes`."""

    def ask(self, tx: Any, project_id: str, action: str, status: Any) -> None: ...


_asks: "WeakKeyDictionary[Database, Asks]" = WeakKeyDictionary()


def use(db: "Database", asks: Asks | None) -> None:
    """The loader's, once at every start."""
    if asks is None:
        _asks.pop(db, None)
    else:
        _asks[db] = asks


def of(db: "Database") -> Asks | None:
    return _asks.get(db)


def bounded(check: Callable[[], bool], until: float, slots: BoundedSemaphore | None = None) -> bool:
    result: Future[bool] = Future()
    slots = slots or _slots
    if monotonic() >= until or not slots.acquire(blocking=False):
        raise TimeoutError

    def execute() -> None:
        try:
            try:
                if monotonic() >= until:
                    raise TimeoutError
                mark = checking.set(True)
                try:
                    answer = check()
                finally:
                    checking.reset(mark)
            finally:
                # A completed decision must never consume the next guard's last slot.
                slots.release()
        except (Exception, asyncio.CancelledError) as error:
            result.set_exception(error)
        except BaseException:  # noqa: BLE001 - never publish a worker traceback or plugin text
            result.set_exception(RuntimeError("Plugin check stopped"))
        else:
            result.set_result(answer)

    try:
        Thread(target=fault_record.carried(execute), daemon=True).start()
    except Exception as error:
        slots.release()
        raise TimeoutError from error
    try:
        answer = result.result(timeout=max(0.0, until - monotonic()))
    except (Exception, asyncio.CancelledError):
        # A late error must not be interpreted as a timely crash on switch-off.
        if monotonic() >= until:
            raise TimeoutError from None
        raise
    if monotonic() >= until:
        raise TimeoutError
    return answer
