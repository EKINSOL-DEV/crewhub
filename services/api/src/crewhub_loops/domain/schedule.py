"""CL-497 S1: the closed schedule of a scheduled task. PURE: plain values in, plain values out, no
database, no clock (the caller passes `after`), no randomness.

A schedule is one JSON object of a closed form, never a string a person types:

    {"kind": "every_minutes", "n": 1..59}            counted from the anchor (the save)
    {"kind": "every_hours",   "n": 1..24}            counted from the anchor
    {"kind": "daily",    "at": "HH:MM"}
    {"kind": "weekdays", "at": "HH:MM"}              Monday to Friday
    {"kind": "weekly",   "day": "mon".."sun", "at": "HH:MM"}

`at` is in the install's ONE zone and has a quarter-hour resolution (00, 15, 30, 45). The smallest
interval is one minute (the owner, Q5); the caps that keep that safe are the validator's and the
sweep's (`docs/notes/cl497-scheduled-tasks.md` section 0b), not this module's.

Daylight saving (the note's section 3.1), for the day-based forms only. An interval form runs on
the real clock (UTC) and is not touched.
  * a time that does not exist (the hour skipped in spring) runs ONCE, at the first valid minute
    after the gap;
  * a time that happens twice (the hour repeated in autumn) runs ONCE, at its FIRST occurrence;
    the second one is not a slot.
Every instant in and out is an aware UTC datetime.
"""

import os
from datetime import UTC, datetime, time, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

KINDS = ("every_minutes", "every_hours", "daily", "weekdays", "weekly")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")  # datetime.weekday() order
MINUTES_MAX = 59
HOURS_MAX = 24
QUARTERS = (0, 15, 30, 45)
FAST_BELOW_SECONDS = 120  # an interval under this needs the fast tick (note 0b)
LONGEST_DAY_SECONDS = 25 * 3600  # a local day of the autumn change
_GAP_SEARCH_MINUTES = 24 * 60  # the longest gap looked across (a real one is an hour or less)

# (path, code, sentence): the validator of the store turns these into its own problems
Problem = tuple[str, str, str]


def install_zone() -> ZoneInfo:
    """The install's ONE zone: the server's own. `TZ` when it names a zone, else the zone
    `/etc/localtime` points at, else UTC. Read at start by the caller, not on every judgement."""
    return install_zone_and_source()[0]


def install_zone_and_source() -> tuple[ZoneInfo, str]:
    """CL-716: `install_zone()` and where it came from, in words for the server's start line:
    `TZ`, the system's clock file (`/etc/localtime`), or the fallback UTC (a `TZ` or a clock file
    that names no known zone falls back too, and the words say so). The SAME rule, one place."""
    name = os.environ.get("TZ", "").strip().lstrip(":")
    source = "from TZ"
    if not name:
        source = "from the system's clock file /etc/localtime"
        try:
            target = os.path.realpath("/etc/localtime")
            marker = "zoneinfo/"
            name = target.split(marker, 1)[1] if marker in target else ""
        except OSError:
            name = ""
    if not name:
        return ZoneInfo("UTC"), "the fallback UTC: neither TZ nor /etc/localtime names a zone"
    try:
        return ZoneInfo(name), source
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo(
            "UTC"
        ), f"the fallback UTC: {source.removeprefix('from ')} names no known zone"


def _at(value: Any) -> time | None:
    """`HH:MM` with a quarter-hour minute, else None."""
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        return None
    hh, mm = value[:2], value[3:]
    if not (hh.isdigit() and mm.isdigit() and hh.isascii() and mm.isascii()):
        return None
    hour, minute = int(hh), int(mm)
    if hour > 23 or minute not in QUARTERS:
        return None
    return time(hour, minute)


def _int_n(value: Any, high: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= high:
        return None
    return value


def check(raw: Any) -> tuple[dict[str, Any], list[Problem]]:
    """The schedule in canonical form (key order fixed) and every problem found. Anything the
    closed form does not name is refused, so a form can never be added by accident."""
    if not isinstance(raw, dict):
        return {}, [("schedule", "schedule_invalid", "The schedule is an object like {kind, ...}")]
    kind = raw.get("kind")
    if kind not in KINDS:
        return {}, [
            ("schedule.kind", "schedule_kind", f"The schedule kind is one of {', '.join(KINDS)}")
        ]
    allowed = {
        "every_minutes": {"kind", "n"},
        "every_hours": {"kind", "n"},
        "daily": {"kind", "at"},
        "weekdays": {"kind", "at"},
        "weekly": {"kind", "day", "at"},
    }[kind]
    problems: list[Problem] = [
        (f"schedule.{key}", "schedule_unknown_field", f"'{key}' is not part of a {kind} schedule")
        for key in sorted(set(raw) - allowed, key=str)
    ]
    out: dict[str, Any] = {"kind": kind}
    if kind in ("every_minutes", "every_hours"):
        high = MINUTES_MAX if kind == "every_minutes" else HOURS_MAX
        n = _int_n(raw.get("n"), high)
        if n is None:
            unit = "minutes" if kind == "every_minutes" else "hours"
            problems.append(
                ("schedule.n", "schedule_n", f"n is a whole number of {unit}, 1 to {high}")
            )
        else:
            out["n"] = n
    else:
        if kind == "weekly":
            day = raw.get("day")
            if day not in DAYS:
                problems.append(
                    (
                        "schedule.day",
                        "schedule_day",
                        "day is one of mon, tue, wed, thu, fri, sat, sun",
                    )
                )
            else:
                out["day"] = day
        if _at(raw.get("at")) is None:
            problems.append(
                ("schedule.at", "schedule_at", "at is HH:MM on a quarter hour (00, 15, 30 or 45)")
            )
        else:
            out["at"] = raw["at"]
    return (out if not problems else {}), problems


def interval_seconds(schedule: dict[str, Any]) -> int:
    """The gap between two runs, or for a day-based form the shortest one (a day; a week)."""
    kind = schedule["kind"]
    if kind == "every_minutes":
        return int(schedule["n"]) * 60
    if kind == "every_hours":
        return int(schedule["n"]) * 3600
    return 7 * 86400 if kind == "weekly" else 86400


def is_fast(schedule: dict[str, Any]) -> bool:
    """True when the fast tick is needed: an interval below two minutes."""
    return interval_seconds(schedule) < FAST_BELOW_SECONDS


def runs_per_day(schedule: dict[str, Any]) -> int:
    """The most runs ANY calendar day can hold (what the project's daily cap is judged against):
    an interval form counts on the real clock, and the longest local day is 25 hours (the autumn
    change), so the count is rounded UP over that day. A day-based form runs once a day, also on
    the days of the two changes."""
    if schedule["kind"] in ("daily", "weekdays", "weekly"):
        return 1
    return -(-LONGEST_DAY_SECONDS // interval_seconds(schedule))


def describe(schedule: dict[str, Any]) -> str:
    """The schedule in plain words, for the page and the audit row."""
    kind = schedule["kind"]
    if kind == "every_minutes":
        n = schedule["n"]
        return "Every minute" if n == 1 else f"Every {n} minutes"
    if kind == "every_hours":
        n = schedule["n"]
        return "Every hour" if n == 1 else f"Every {n} hours"
    if kind == "daily":
        return f"Every day at {schedule['at']}"
    if kind == "weekdays":
        return f"Weekdays at {schedule['at']}"
    names = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    return f"Every {names[DAYS.index(schedule['day'])]} at {schedule['at']}"


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("an aware datetime is required")
    return moment.astimezone(UTC)


def _local_to_utc(day: datetime, at: time, zone: tzinfo) -> datetime:
    """A wall-clock time on a date in `zone` as an instant, by the DST rules above."""
    naive = datetime(day.year, day.month, day.day, at.hour, at.minute)
    for step in range(_GAP_SEARCH_MINUTES):
        wall = naive + timedelta(minutes=step)
        moment = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)  # fold=0: the first occurrence
        if moment.astimezone(zone).replace(tzinfo=None) == wall:
            return moment  # a real wall time; in a gap the first one after it
    raise ValueError("no valid local time found after the gap")  # unreachable for a real zone


def next_run(
    schedule: dict[str, Any], *, after: datetime, anchor: datetime, zone: tzinfo
) -> datetime:
    """The first slot STRICTLY after `after`. `anchor` is the instant an interval form counts from
    (the task's save, cut to the minute); the day-based forms ignore it."""
    after_utc = _utc(after)
    kind = schedule["kind"]
    if kind in ("every_minutes", "every_hours"):
        step = interval_seconds(schedule)
        base = _utc(anchor).replace(second=0, microsecond=0)
        gap = (after_utc - base).total_seconds()
        return base + timedelta(seconds=max(1, int(gap // step) + 1) * step)
    at = _at(schedule["at"])
    assert at is not None
    local_day = after_utc.astimezone(zone)
    for offset in range(-1, 9):  # a day back covers a gap slot that lands after midnight
        day = local_day + timedelta(days=offset)
        weekday = day.weekday()
        if kind == "weekdays" and weekday > 4:
            continue
        if kind == "weekly" and weekday != DAYS.index(schedule["day"]):
            continue
        moment = _local_to_utc(day, at, zone)
        if moment > after_utc:
            return moment
    raise ValueError("no next run within eight days")  # unreachable for a valid schedule
