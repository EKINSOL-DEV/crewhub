"""CL-862: how long a built-in plugin takes that only runs along, per day, in the log.

Before a plugin decides, somebody has to see that its answers come well within the second it will
have (`in_time.py`). One line per plugin per day, numbers only: how many questions, the middle
time, the slowest, and how many took more than half a second. The line comes with the first question
of the next day, and at the stop for the day so far (`beside.py`: once an hour too). A start begins
a new count, so a day with a restart in it has a line for each part. A question that
failed counts with the time it took. One that still hangs is not in the numbers: who asks says that
by itself, so read those lines too. Who notes the answers in the database can count here how often
that was busy (`busy`): the line then ends with it."""

import logging
from array import array
from contextlib import suppress

log = logging.getLogger(__name__)
LONG_S = 0.5
KEPT = 20_000  # of one day; the middle is of these, the other numbers are of all


class AskTimes:
    """Of one plugin. One thread adds; the stop may read at any moment and waits for nothing."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._day = ""
        self._none()

    def _none(self) -> None:
        self._kept = array("d")
        self._asked = self._long = self._busy = 0
        self._slowest = 0.0

    def add(self, day: str, seconds: float) -> None:
        if day != self._day:
            self.say(over=True)
            self._none()
            self._day = day
        self._asked += 1
        self._long += seconds > LONG_S
        self._slowest = max(self._slowest, seconds)
        if len(self._kept) < KEPT:
            self._kept.append(seconds)

    def busy(self) -> None:
        self._busy += 1

    def say(self, *, over: bool = False) -> None:
        kept = sorted(self._kept.tolist())
        if not kept:
            return
        with suppress(Exception):  # a log that is full changes nothing for anybody
            log.info(
                "%s: times of running along, %s%s: %d asked, middle %.1f ms, slowest %.1f ms,"
                " %d took more than half a second%s",
                self.name,
                self._day,
                "" if over else " so far",
                self._asked,
                kept[len(kept) // 2] * 1000,
                self._slowest * 1000,
                self._long,
                f", the database was busy when noting: {self._busy}" if self._busy else "",
            )
