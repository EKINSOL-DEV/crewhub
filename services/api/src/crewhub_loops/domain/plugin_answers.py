"""CL-859: the one place where core asks a built-in plugin to DECIDE, instead of deciding itself.

Off by default: nobody arms it, `decides` is False and every caller keeps core's own rules. When a
setting hands a feature over, the lifespan arms it (`watchdog/shadow_setup.py`, the only module that
knows the hooks) and the callers below use the answer and nothing else:

* the watchdog's step for an open or a new stall, the Planned pass, the check before a queued
  nudge goes, and the words of a nudge or notice (`watchdog-nudge`);
* the title, summary and lines of a release report (`release-report`).

FAIL CLOSED: a plugin that is missing, removed, broken, or that answers something core cannot use
gives None. Core never falls back to its own copy of the rules then: no nudge goes, and a report
stays due. Core keeps observing, queueing, sending, storing and counting; no answer writes
anything by itself.

It is one switch per process, as `shadow_tap` is: `disarm(owner)` clears only its own."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

NUDGES = "watchdog-nudge"
REPORTS = "release-report"
FEATURES = frozenset({NUDGES, REPORTS})

log = logging.getLogger(__name__)
type Ask = Callable[[object], object | None]
_armed: tuple[frozenset[str], Ask, object] | None = None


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
    _armed = (features, ask, owner)


def disarm(owner: object) -> None:
    global _armed  # noqa: PLW0603
    if _armed is not None and _armed[2] is owner:
        _armed = None


def decides(feature: str) -> bool:
    """This feature's plugin decides now; core's own copy of its rules is not used."""
    return _armed is not None and feature in _armed[0]


def ask(feature: str, make: Callable[[], object]) -> object | None:
    """The plugin's answer to the question `make` builds, in core's own words. None: no usable
    answer. Never raises, and never logs what was asked."""
    taken = _armed
    if taken is None or feature not in taken[0]:
        return None
    try:
        return taken[1](make())
    except Exception as exc:  # noqa: BLE001 - no answer: the caller does nothing
        log.warning("built-in plugin %s: no answer (%s)", feature, type(exc).__name__)
        return None
