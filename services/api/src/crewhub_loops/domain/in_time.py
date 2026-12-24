"""CL-862: a built-in plugin that decides has one second per write.

It is asked inside the write, so everybody who writes waits for it. A thread cannot be ended from
outside; so the plugin gets one of its own and the write waits `LIMIT_S` at most, for all its
questions together. That works because the plugin has its facts and nothing else: its thread needs
no database, no lock of anybody and nothing of the request.

Too late is no answer: new work is refused, a way back goes on with core's own rules. A late answer
is dropped: under one lock a question is either answered or given up. The thread that hangs keeps
the one place of its plugin, so there is never a second one; the stop does not wait for it.
Ask inside a write where you can: there is one write at a time, so nobody finds the place taken.
Outside a write a question waits for one that is running and not late, within its own second.

A plugin that was too late is closed for `CLOSED_S`: refused at once, nobody waits. After
`MOST_LATE` times within `WITHIN_S` it stays closed (`shut`) until the next start or `reopen`; one
that never comes back counts again every `CLOSED_S`. Only its own running time counts: a hop to
another thread takes tens of milliseconds in a server that is computing, and that is not the
plugin's fault. For the same reason a caller with many questions asks them together.

What this cannot do: a plugin inside one long call of C code holds the whole process."""

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from crewhub_loops.domain.beside import NoAnswerError

log = logging.getLogger(__name__)
LIMIT_S = 1.0
CLOSED_S = 60.0
MOST_LATE = 3
WITHIN_S = 3600.0


@dataclass
class Waited:
    """Of one write: how long it waited for plugins, and how long each of them ran."""

    seconds: float = 0.0
    ran: "dict[InTime, float]" = field(default_factory=dict)
    page: bool = False  # many small questions: then only the longest one counts, not their sum


class Write(Protocol):
    """`domain.tx.Tx`."""

    plugins_waited: Waited


class _Box:
    """One question and its answer. Whoever holds the lock first decides which it is."""

    def __init__(self, ask: Callable[[], Any]) -> None:
        self.ask = ask
        self.value: Any = None
        self.fault: BaseException | None = None
        self.began: float | None = None  # when the plugin really ran
        self.ran = 0.0
        self.done = self.given_up = False


class InTime:
    """The one place of one plugin."""

    def __init__(
        self,
        name: str,
        *,
        limit: float = LIMIT_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.shut = False
        self._limit = limit
        self._clock = clock
        self._cond = threading.Condition()
        self._box: _Box | None = None  # what is being asked now, also when it was given up
        self._closed_until = float("-inf")
        self._late: deque[float] = deque()

    @property
    def closed(self) -> bool:
        """A question now would be refused at once."""
        with self._cond:
            return self._is_closed()

    def reopen(self) -> bool:
        """Undo that it stays closed; False when it was not. Asks the plugin nothing. Three times
        too late from now on, and it stays closed again."""
        with self._cond:
            if not self.shut:
                return False
            self.shut = False
            self._late.clear()
            self._closed_until = float("-inf")
            return True

    @property
    def busy(self) -> bool:
        """A question is running."""
        return self._box is not None

    def _is_closed(self) -> bool:
        if self.shut or self._clock() < self._closed_until:
            return True
        box = self._box
        if box is None or not box.given_up:  # free, or taken by a question that is not late
            return False
        if box.began is not None and self._clock() - box.began >= self._limit:
            self._was_late()  # it still has not come back
        return True

    def ask[T](self, tx: Write, question: Callable[[], T]) -> T:
        """The answer, or `NoAnswerError`. `question` holds its own facts and no reader."""
        waited = tx.plugins_waited
        with self._cond:
            came = self._clock()
            free = self._cond.wait_for(
                lambda: self._is_closed() or self._box is None,
                timeout=max(0.0, self._limit - waited.seconds),
            )
            waited.seconds += self._clock() - came  # for another question: no plugin's fault
            if self._is_closed():
                raise NoAnswerError("closed")
            left = self._limit - waited.seconds
            if not free or left <= 0:
                raise NoAnswerError("too_late")
            box = _Box(question)
            began = self._clock()
            try:
                threading.Thread(
                    target=self._run, args=(box,), name=f"asks-{self.name}", daemon=True
                ).start()
            except RuntimeError as exc:
                raise NoAnswerError("no_thread") from exc
            self._box = box
            self._cond.wait_for(lambda: box.done, timeout=left)
            took = self._clock() - began
            in_time = box.done and took <= left
            box.given_up = not in_time
            if box.given_up and box.began is None:
                self._box = None  # its thread got no turn: `_run` will ask nothing
            ran = box.ran if box.done or box.began is None else self._clock() - box.began
            waited.seconds += took
            before = waited.ran.get(self, 0.0)
            waited.ran[self] = max(before, ran) if waited.page else before + ran
        if not in_time:
            slowest = max(waited.ran, key=lambda plugin: waited.ran[plugin])
            if waited.ran[slowest] >= self._limit / 2:
                slowest._was_late()
            with self._cond:
                self._cond.notify_all()  # who waits for the place need not wait on
            raise NoAnswerError("too_late")
        if isinstance(box.fault, Exception):
            raise box.fault
        if box.fault is not None:  # `sys.exit()` in a plugin ends nothing here
            raise NoAnswerError("failed") from box.fault
        value: T = box.value
        return value

    def _run(self, box: _Box) -> None:
        value, fault = None, None
        with self._cond:
            if box.given_up:
                return
            box.began = self._clock()
        try:
            value = box.ask()
        except BaseException as exc:  # noqa: BLE001 - whatever it is, the place comes free
            fault = exc
        ran = self._clock() - box.began
        with self._cond:  # the answer and the free place in one: the next question finds it free
            self._box = None
            late = box.given_up
            if not late:
                box.value, box.fault, box.ran, box.done = value, fault, ran, True
            self._cond.notify_all()
        if late:
            log.warning("%s: the plugin came back too late, its answer is not used", self.name)

    def _was_late(self) -> None:
        with self._cond:
            now = self._clock()
            self._closed_until = now + CLOSED_S
            self._late.append(now)
            while now - self._late[0] >= WITHIN_S:
                self._late.popleft()
            times = len(self._late)
            self.shut = self.shut or times >= MOST_LATE  # only `reopen` opens
        if self.shut:
            log.error("%s: the plugin was too late %d times and stays closed", self.name, times)
        else:
            log.error("%s: the plugin was too late, not asked for %d s", self.name, CLOSED_S)
