"""CL-859: the one place where core asks a built-in plugin to DECIDE, instead of deciding itself.

Off by default: nobody arms it, `decides` is False and every caller keeps core's own rules. When a
setting hands a feature over, the lifespan arms it (`watchdog/shadow_setup.py`, the only module that
knows the hooks) and the callers below use the answer and nothing else:

* the watchdog's step for an open or a new stall, the Planned pass, the check before a queued
  nudge goes, and the words of a nudge or notice (`watchdog-nudge`);
* the title, summary and lines of a release report (`release-report`).

The answer comes in time or not at all (`in_time.py`): the callers stand inside a write.

FAIL CLOSED: a plugin that is missing, removed, broken, or that answers something core cannot use
gives None. Core never falls back to its own copy of the rules then: no nudge goes, and what is
queued or due stays so, until there is an answer. Core keeps observing, queueing, sending, storing
and counting; no answer writes anything by itself.

It is one switch per process, as `shadow_tap` is: `disarm(owner)` clears only its own."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from crewhub_loops.domain.beside import NoAnswerError
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.in_time import InTime, Waited
from crewhub_loops.domain.tx import Tx

NUDGES = "watchdog-nudge"
REPORTS = "release-report"
FEATURES = frozenset({NUDGES, REPORTS})

log = logging.getLogger(__name__)


class InItsTime(Protocol):
    """Runs a question that holds its own facts and no reader."""

    def __call__(self, question: Callable[[], Any], /) -> Any: ...


type Ask = Callable[[object, InItsTime], object | None]
# per feature the place of the writes and the place of the pages
_armed: tuple[dict[str, tuple[InTime, InTime]], Ask, object] | None = None


@dataclass(frozen=True, slots=True)
class ReportText:
    """The words of one release report. `keys_only` stands in for `bullets` when a title may not
    be stored."""

    title: str
    summary: str
    lines: tuple[str, ...]
    bullets: tuple[str, ...]
    keys_only: tuple[str, ...]


def arm(features: frozenset[str], ask: Ask, owner: object) -> None:
    global _armed  # noqa: PLW0603 - the one switch, set at start and cleared at stop
    _armed = ({f: (InTime(f), InTime(f"{f} (page)")) for f in features}, ask, owner)


def disarm(owner: object) -> None:
    global _armed  # noqa: PLW0603
    if _armed is not None and _armed[2] is owner:
        _armed = None


def decides(feature: str) -> bool:
    """This feature's plugin decides now; core's own copy of its rules is not used."""
    return _armed is not None and feature in _armed[0]


class NotYetError(Exception):
    """The plugin that decides gave no words for a notice: leave it out, it is still due."""


class Page:
    """A reader for one page of questions: one second for the whole page. It has a place of its own
    beside the writes, so no write waits for a page or is refused because of one."""

    def __init__(self, reader: Reader) -> None:
        self._reader = reader
        self.plugins_waited = Waited(page=True)

    def query(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> list[sqlite3.Row]:
        return self._reader.query(sql, params)

    def query_one(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> sqlite3.Row | None:
        return self._reader.query_one(sql, params)


def places(feature: str) -> tuple[InTime, ...]:
    """Where its plugin is asked when it decides: by the writes, and by the pages."""
    return _armed[0].get(feature, ()) if _armed is not None else ()


def shut(feature: str) -> bool:
    """This feature's plugin was too late too often: it gives no answer until the next start."""
    return _armed is not None and feature in _armed[0] and _armed[0][feature][0].shut


def slow(feature: str) -> bool:
    """Only the pages get no answer any more; every write still does."""
    return (
        _armed is not None
        and feature in _armed[0]
        and _armed[0][feature][1].shut
        and not shut(feature)
    )


def ask(feature: str, make: Callable[[], object], unit: Reader) -> object | None:
    """The plugin's answer to the question `make` builds, in core's own words. None: no usable
    answer. `unit`: the write this belongs to, or a `Page`. Never raises, and never logs what was
    asked."""
    taken = _armed
    if taken is None or feature not in taken[0]:
        return None
    writes, pages = taken[0][feature]
    page = not isinstance(unit, Tx)
    if page and writes.busy:
        return None
    place = pages if page else writes
    write = unit if isinstance(unit, Tx | Page) else Page(unit)
    try:
        return taken[1](make(), lambda question: place.ask(write, question))
    except NoAnswerError as exc:
        if exc.reason != "closed":  # that it is closed was said once, by `in_time.py`
            log.warning("built-in plugin %s: no answer in time (%s)", feature, exc.reason)
        return None
    except Exception as exc:  # noqa: BLE001 - no answer: the caller does nothing
        log.warning("built-in plugin %s: no answer (%s)", feature, type(exc).__name__)
        return None
