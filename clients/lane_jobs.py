#!/usr/bin/env python3
"""The jobs parser of the lane watch (CL-107 K3b; PLAN-crewhub-loops-wake 2.3, 3e): how many background jobs a Claude
lane still has, from its CURRENT mode line. Pure: a string in, `(state, count)` out, no I/O.

    ⏵⏵ bypass permissions on · 1 shell · esc to interrupt · ← for agents · ↓ to manage        a job
    ⏵⏵ bypass permissions on (shift+tab to cycle) · ⧉ design-system · esc to interrupt · ← for agents   no job
    ⏸ manual mode on · ? for shortcuts · ← for agents                                           no job

The mode line is a row of segments joined by ` · `. The first names the mode (`⏵⏵ bypass permissions on`, `⏸ manual mode on`,
optionally with `(shift+tab to cycle)`); `← for agents` is its stable tail. A segment `N shell(s)` or `N monitor(s)` is a
running job. Any other segment (a `⧉ design-system` badge, `esc to interrupt`, `? for shortcuts`) is IGNORED, never read as
a count.

    positive    a recognised mode line with at least one `N shell(s)` / `N monitor(s)` segment: count = their sum
    known_zero  a recognised mode line without one
    unknown     everything else: no mode line, a truncated or unrecognised one, anything that is not a Claude layout
                (a Codex screen has no such line). NEVER 0 for what could not be read.

The turn footer (`Churned for 13s · 1 shell still running`) is history that scrolls away: it is not the mode line and is
never given to this module. Parser version and the time of the read travel with the value (`VERSION`).
"""

import re
from typing import NamedTuple

VERSION = "jobs-1"
MAX_LINE = 400
SEPARATOR = " · "  # ` · `
TAIL = "← for agents"  # `← for agents`: the stable end of the line; a truncated line lacks it
MODE = re.compile(r"^(?:⏵⏵|⏸)\s+[a-z][a-z -]{1,40} on(?: \([^()]{1,40}\))?$")  # `⏵⏵ bypass permissions on (…)`, `⏸ manual mode on`
JOBS = re.compile(r"^([1-9][0-9]{0,2}) (?:shells?|monitors?)$")
MAX_COUNT = 999
_BAD = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")  # controls, bidi: not a screen line


class Jobs(NamedTuple):
    state: str  # known_zero | positive | unknown
    count: int | None  # the number of jobs when positive, 0 when known_zero, None when unknown


UNKNOWN = Jobs("unknown", None)


def parse(mode_line: str | None) -> Jobs:
    """The jobs the mode line shows. `None`, an empty or an over-long line, one with control characters, one that is not a
    recognised Claude mode line, or one cut short (no `← for agents`): `unknown`."""
    if not isinstance(mode_line, str) or not mode_line.strip() or len(mode_line) > MAX_LINE or _BAD.search(mode_line):
        return UNKNOWN
    segments = [s.strip() for s in mode_line.strip().split(SEPARATOR)]
    if len(segments) < 2 or not MODE.fullmatch(segments[0]) or TAIL not in segments[1:]:
        return UNKNOWN
    total = 0
    for segment in segments[1:]:
        found = JOBS.fullmatch(segment)
        if found:
            total += int(found.group(1))
    if total > MAX_COUNT:
        total = MAX_COUNT
    return Jobs("positive", total) if total else Jobs("known_zero", 0)
