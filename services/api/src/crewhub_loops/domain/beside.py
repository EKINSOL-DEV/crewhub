"""CL-862: a built-in plugin that only runs along costs a write nothing.

Core decides and acts. Inside the write the question is only noted (`note`): a fixed copy of the
facts, what core answered and which features are on. So the plugin is asked about that moment and
gets no reader. When the write is over, saved or taken back, `handing_over` puts the notes in the
queue of their package, and the write answers. ONE thread per package asks them (`Beside`).

A difference is logged in fixed words: the kind of question, core's word, the plugin's and the day.

The comparison is worth something only when it is whole. A question that could not be noted, found
the queue full or still waited at the stop has fallen away: it is counted, and the log says that the
day it was asked does not count. The log says that too when the next question finds one that has no
answer after `HANGS_S`. Nobody waits for the thread, the stop
neither: it has no database, no lock of anybody else and nothing of the request."""

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass

from crewhub_loops.domain.ask_times import AskTimes
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)
MOST = 500  # questions that may wait, per package
HANGS_S = 60.0
REPORT_EVERY_S = 3600.0

Notes = list[Callable[[], None]]


class NoAnswerError(Exception):
    """The plugin gave no usable answer. `reason` is a fixed word of core, never the plugin's."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Question:
    """`kind` and `core` (what core answered) are fixed words, or several with a space between.
    `ask` asks the plugin and gives its answer in the same words: whoever makes it passes on only
    a word that core knows (`known`)."""

    kind: str
    core: str
    ask: Callable[[], str]


def known(word: str, words: Collection[str]) -> str:
    """A word of the plugin for the log: never one that core does not have itself."""
    return word if word in words else "unknown_word"


def _apart(core: str, plugin: str) -> tuple[str, str]:
    """Of two answers of several words, what the other does not have. The same words in another
    order: both whole."""
    mine, other = core.split(), plugin.split()
    left = " ".join(w for w in mine if w not in other), " ".join(w for w in other if w not in mine)
    return (left[0] or "nothing_more", left[1] or "nothing_more") if any(left) else (core, plugin)


def _say(level: int, text: str, *args: object) -> None:
    with suppress(Exception):  # a log that is full or gone changes nothing for anybody
        log.log(level, text, *args)


class Beside:
    """The queue and the thread of one package. The thread is there while something waits."""

    def __init__(
        self, name: str, *, most: int = MOST, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.name = name
        self.asked = self.differed = self.lost = 0
        self._most = most
        self._clock = clock
        self._cond = threading.Condition()
        self._waiting: deque[tuple[str, Question, float]] = deque()  # (day, question, when)
        self._since: float | None = None  # when the question in hand was asked
        self._in_hand = ""  # and its day
        self._running = self._closed = False
        self._spoiled: set[str] = set()  # the days that were said not to count
        self._reported = self._free = clock()  # `_free`: when the last question was over
        self.times = AskTimes(name)

    @property
    def used(self) -> bool:
        return self._running or self.asked + self.lost > 0

    def note(self, notes: Notes, make: Callable[[], Question]) -> None:
        """Inside the write. `make` copies what the question needs. Never raises: core has already
        decided."""
        try:
            question = make()
        except Exception:  # noqa: BLE001
            notes.append(self._could_not)
        else:
            notes.append(lambda: self._hand_over(question))

    def _hand_over(self, question: Question) -> None:
        try:
            self.put(question)
        except Exception:  # noqa: BLE001 - the write has its own end by now
            self._could_not()

    def _could_not(self) -> None:
        with self._cond:
            self.lost += 1
        self._spoil(now_iso()[:10], "a question could not be noted")

    def put(self, question: Question) -> None:
        """After the write. A moment under a lock that is never held while the plugin is asked."""
        day, trouble = now_iso()[:10], {}
        with self._cond:
            if self._closed or len(self._waiting) >= self._most or not self._started():
                self.lost += 1
                trouble[day] = "a question fell away"
            else:
                self._waiting.append((day, question, self._clock()))
            if self._since is not None and self._clock() - self._since >= HANGS_S:
                trouble.setdefault(self._in_hand, "a question got no answer")
        for which, why in trouble.items():
            self._spoil(which, why)

    def _started(self) -> bool:
        if not self._running:
            try:
                threading.Thread(target=self._run, name=f"beside-{self.name}", daemon=True).start()
            except RuntimeError:  # no thread to be had now
                return False
            self._running = True
        return True

    def _spoil(self, day: str, why: str) -> None:
        with self._cond:
            if day in self._spoiled:
                return
            self._spoiled.add(day)
        self._say_spoiled(day, why)

    def _say_spoiled(self, day: str, why: str) -> None:
        _say(
            logging.WARNING,
            "%s: %s does not count as a day of running along: %s",
            self.name,
            day,
            why,
        )

    def _run(self) -> None:
        while True:
            with self._cond:
                if not self._waiting:
                    self._running = False
                    self._cond.notify_all()
                    return
                day, question, put = self._waiting.popleft()
                self._in_hand = day
                self._since = self._clock()
            kind, core = question.kind, question.core
            try:  # the comparison too: whatever an answer is, it does not end this thread
                word = question.ask()
                same, said = word == core, _apart(core, word)
            except NoAnswerError as exc:  # no answer is a difference, never an agreement
                same, said = False, (core, f"no_answer:{exc.reason}")
            except BaseException:  # noqa: BLE001 - nor is one that fails, however it fails
                same, said = False, (core, "no_answer:failed")
            del question
            # from the hand-over, so with the way to this thread: a write that waits has that too
            now = self._clock()
            took, self._free = now - max(put, self._free), now
            with self._cond:
                self._since = None
                if self._closed:  # it was counted as fallen away, and the last line is written
                    self._running = False
                    self._cond.notify_all()
                    return
                self.asked += 1
                self.differed += not same
                asked, differed = self.asked, self.differed
            self.times.add(day, took)  # outside the lock: it can write to the log
            if not same:
                _say(
                    logging.WARNING,
                    "%s: the plugin differs from core, %s of %s: core %s, plugin %s (%d of %d)",
                    self.name,
                    kind,
                    day,
                    *said,
                    differed,
                    asked,
                )
            if self._clock() - self._reported >= REPORT_EVERY_S:
                self.report()

    def report(self) -> None:
        """The numbers since the start. The log has a line of each difference; this one tells "no
        difference" from "never asked"."""
        self._reported = self._clock()
        _say(
            logging.INFO,
            "%s: runs along, since the start %d asked, %d different, %d fallen away",
            self.name,
            self.asked,
            self.differed,
            self.lost,
        )
        self.times.say()

    def close(self) -> None:
        """At the stop: the last line, with what still waited as fallen away. It waits for nothing.
        The lock is only ever held for a moment, so it looks a few times and lets the other go on
        in between; still taken: no last line, and the days since the start do not count."""
        for _ in range(20):
            if self._cond.acquire(blocking=False):
                break
            time.sleep(0)
        else:
            return
        try:
            self._closed = True
            days = {day for day, _, _ in self._waiting}
            self.lost += len(self._waiting)
            self._waiting.clear()
            if self._since is not None:
                days.add(self._in_hand)
                self.lost += 1
            days -= self._spoiled
            self._spoiled |= days
        finally:
            self._cond.release()
        self.times.say()
        for day in sorted(days):
            self._say_spoiled(day, "a question still waited at the stop")
        _say(
            logging.INFO,
            "%s: the last line of this run: %d asked, %d different, %d fallen away",
            self.name,
            self.asked,
            self.differed,
            self.lost,
        )

    def settle(self, seconds: float) -> bool:
        """For a test: every question was asked. The server never waits for that."""
        with self._cond:
            return self._cond.wait_for(lambda: not self._running, timeout=seconds)


@contextmanager
def handing_over() -> Iterator[Notes]:
    """Around the whole write, so that a write that was refused hands over its questions too: the
    refusal is what core answered."""
    notes: Notes = []
    try:
        yield notes
    finally:
        for hand_over in notes:
            with suppress(Exception):
                hand_over()
