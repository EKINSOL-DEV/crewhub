"""CL-497 S1: the two daylight-saving nights of the closed schedule, in memory (no database, no clock).
Spring forward 2026-03-29 (02:00 to 03:00) and fall back 2026-10-25 (03:00 to 02:00) in Europe/Brussels."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from crewhub_loops.domain import schedule

BRUSSELS = ZoneInfo("Europe/Brussels")
ANCHOR = datetime(2026, 1, 1, tzinfo=UTC)


def _next(spec: dict, after: datetime) -> datetime:
    return schedule.next_run(spec, after=after, anchor=ANCHOR, zone=BRUSSELS)


def test_the_skipped_hour_runs_once_after_the_gap() -> None:
    daily = {"kind": "daily", "at": "02:30"}
    before = datetime(2026, 3, 28, 12, 0, tzinfo=UTC)
    first = _next(daily, before)  # 02:30 local on the 29th does not exist
    assert first == datetime(2026, 3, 29, 1, 0, tzinfo=UTC)  # 03:00 local, the first valid minute
    assert _next(daily, first) == datetime(2026, 3, 30, 0, 30, tzinfo=UTC)  # 02:30 local again


def test_the_doubled_hour_runs_once_at_its_first_occurrence() -> None:
    daily = {"kind": "daily", "at": "02:30"}
    first = _next(daily, datetime(2026, 10, 24, 12, 0, tzinfo=UTC))
    assert first == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # the first 02:30 (still summer time)
    assert _next(daily, first) == datetime(2026, 10, 26, 1, 30, tzinfo=UTC)  # not the second 02:30
