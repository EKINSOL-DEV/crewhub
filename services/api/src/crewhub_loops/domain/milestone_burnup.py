"""Milestone burn-up (CL-37 M3, PLAN-crewhub-loops-milestones §3.2 and §3.3): scope, started and
completed at the end of every calendar day of the install's zone, replayed from `ticket_history`.

**Replay.** The members `T` of a milestone are every ticket that ever had a `milestone_members_log`
row for it. Their `status` and `milestone` history rows are read per ticket (`idx_history_ticket`)
and ordered by `(ts, id)`. A field's value at an instant `x` is the `old` of the first row with
`ts >= x` (that row is still in the future), else the ticket's current value: creation writes no
status history, so the current value is the right fallback and nothing has to be reconstructed
forwards. A ticket created at or after `x` does not exist yet. Membership at `x` is the replayed
`milestone` field being this milestone.

**Days.** A day `d` ends at the next local midnight (`datetime.combine(d + 1 day, 00:00, the
install's zone)` converted to UTC, never "+ 24 h": in Brussels 2026-10-25 has 25 hours
and 2026-03-29 has 23). A row stamped exactly at that midnight belongs to the next day. The
window runs from `start` through today, also for a milestone that is done; state before `start`
is carried by the replay, and today's point equals the live counts.

**Cache.** `milestone_progress_days` holds the days strictly before yesterday, written on the read
that first computes them; yesterday and today are computed on every read. A row counts only when its
`algo` is `BURNUP_ALGO` (bump it and every row is recomputed and overwritten). The cache is
rebuildable at any time: `DELETE FROM milestone_progress_days WHERE milestone_id = ?` is safe, and a
cold computation gives the same numbers as a warm read. It is sound because history is append-only
and every write lands "now": no path back-dates a `ts`."""

import json
import sqlite3
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from itertools import groupby
from operator import itemgetter
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.milestones import BurnupDay, BurnupMarker, BurnupResponse
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.milestones import get_active_milestone, zone
from crewhub_loops.timeutil import now_iso, parse_iso, to_iso, utcnow

BURNUP_ALGO = (
    2  # 2: CL-89, a rejected ticket is not scope from the day it was rejected until it was reopened
)
CACHE_ZONE_KEY = "milestone_burnup_zone"  # `meta`: the zone the cached days were counted in
# before CL-717 the days were counted in Brussels and no `meta` row was written
LEGACY_ZONE = "Europe/Brussels"
DEFAULT_DAYS = 90
MAX_DAYS = 366  # the longest window one read may ask for
_CHUNK = 400  # tickets per history query (SQLite's variable limit is far above, this stays cheap)
_STATUSES = ("backlog", "planned", "in_progress", "review", "done")
_STARTED = frozenset({"in_progress", "review", "done"})


def local_day(instant: datetime) -> date:
    """The calendar day an instant falls on, in the install's zone."""
    return instant.astimezone(zone()).date()


def day_end(day: date) -> str:
    """The end of a day of the install's zone: the next local midnight, as the UTC timestamp
    `to_iso` writes (so it compares with `ticket_history.ts` as text)."""
    midnight = datetime.combine(day + timedelta(days=1), time(0), tzinfo=zone())
    return to_iso(midnight.astimezone(UTC))


def parse_day(text: str) -> date:
    try:
        if len(text) != 10:
            raise ValueError
        return date.fromisoformat(text)
    except ValueError:
        raise ApiError(
            "validation_error", "from must be a date, YYYY-MM-DD", {"field": "from"}
        ) from None


def _decode(value: str | None) -> Any:
    """A history `old`: JSON, but for the two fields read here always a plain string or NULL, so
    the common case is a slice (20 000 rows of `json.loads` are a third of the budget)."""
    if value is None:
        return None
    if value.startswith('"') and "\\" not in value:
        return value[1:-1]
    return json.loads(value)


@dataclass
class _Field:
    """One field of one ticket: its history rows by `(ts, id)` and its current value. The value at
    an instant is the `old` of the first row that is still to come, else the current one."""

    stamps: list[str]
    olds: list[Any]
    current: Any


@dataclass
class _Ticket:
    created_at: str
    status: _Field
    milestone: _Field
    rejected: _Field  # CL-89: was it closed as rejected (a `resolution` row's old value says)


def _members(db: Database, milestone_id: str) -> list[sqlite3.Row]:
    """Every ticket that was ever attached (a carrier never is), with what the replay falls back
    on: the current status and milestone."""
    return db.query(
        "SELECT t.id, t.status, t.milestone_id, t.created_at, t.resolution"
        " FROM tickets t WHERE t.id IN"
        " (SELECT DISTINCT ticket_id FROM milestone_members_log WHERE milestone_id = ?)"
        " AND NOT EXISTS (SELECT 1 FROM releases r WHERE r.ticket_id = t.id)"
        " ORDER BY t.id",
        (milestone_id,),
    )


def _history(db: Database, ids: Sequence[str]) -> Iterator[tuple[str, str, str, str | None]]:
    """`(ticket, field, ts, old)` of the status and milestone rows, by `(ticket, id)` (the index
    order: no sort in SQLite), as plain tuples (a `Row` per history row is measurable here). The
    caller puts each ticket's rows in `(ts, id)` order with a stable sort."""
    for start in range(0, len(ids), _CHUNK):
        chunk = ids[start : start + _CHUNK]
        marks = ", ".join("?" for _ in chunk)
        with db.lock:
            cur = db.conn.cursor()
            cur.row_factory = None
            rows = cur.execute(
                "SELECT ticket_id, field, ts, old FROM ticket_history"  # noqa: S608
                f" WHERE ticket_id IN ({marks}) AND field IN ('status', 'milestone', 'resolution')"
                " ORDER BY ticket_id, id",
                tuple(chunk),
            ).fetchall()
        yield from rows


def load_tickets(db: Database, milestone_id: str) -> dict[str, _Ticket]:
    members = _members(db, milestone_id)
    tickets = {
        str(m["id"]): _Ticket(
            str(m["created_at"]),
            _Field([], [], m["status"]),
            _Field([], [], m["milestone_id"]),
            _Field([], [], m["resolution"] is not None),
        )
        for m in members
    }
    memo: dict[str | None, Any] = {}  # a handful of distinct values in tens of thousands of rows

    def decode(raw: str | None) -> Any:
        if raw not in memo:
            memo[raw] = _decode(raw)
        return memo[raw]

    for ticket_id, rows in groupby(_history(db, list(tickets)), key=itemgetter(0)):
        ticket = tickets[ticket_id]
        mine = list(rows)
        mine.sort(key=itemgetter(2))  # stable over the id order: `(ts, id)`; linear when in order
        for field, target in (
            ("status", ticket.status),
            ("milestone", ticket.milestone),
            ("resolution", ticket.rejected),
        ):
            picked = [r for r in mine if r[1] == field]
            target.stamps = [r[2] for r in picked]
            target.olds = [decode(r[3]) for r in picked]
            if (
                field == "resolution"
            ):  # the old value is {resolution, reason} or NULL: rejected or not
                target.olds = [old is not None for old in target.olds]
    return tickets


def _segments(ticket: _Ticket, ends: list[str]) -> list[int]:
    """The day indexes where anything about this ticket can change: it starts to exist, or a
    status or milestone row falls into an earlier day. Between two of them the replayed state is
    constant, so a ticket costs one step per row, not one per day."""
    points = {0, bisect_right(ends, ticket.created_at)}
    for field in (ticket.status, ticket.milestone, ticket.rejected):
        points.update(bisect_right(ends, stamp) for stamp in field.stamps)
    return sorted(p for p in points if p < len(ends))


def counts_per_day(
    tickets: dict[str, _Ticket], milestone_id: str, ends: list[str]
) -> list[tuple[int, int, int]]:
    """`(scope, started, completed)` at the end of every day in `ends` (ascending UTC stamps; a day
    ends just before its stamp). A row stamped exactly at a day's end belongs to the next day; a
    ticket created at or after it does not exist yet."""
    n = len(ends)
    scope, started, completed = [0] * (n + 1), [0] * (n + 1), [0] * (n + 1)
    for ticket in tickets.values():
        points = _segments(ticket, ends)
        exists_from = bisect_right(ends, ticket.created_at)
        for k, first in enumerate(points):
            if first < exists_from:
                continue
            instant = ends[first]
            i = bisect_left(ticket.milestone.stamps, instant)
            member = (
                ticket.milestone.olds[i]
                if i < len(ticket.milestone.olds)
                else ticket.milestone.current
            )
            if member != milestone_id:
                continue
            i = bisect_left(ticket.status.stamps, instant)
            status = ticket.status.olds[i] if i < len(ticket.status.olds) else ticket.status.current
            i = bisect_left(ticket.rejected.stamps, instant)
            rejected = (
                ticket.rejected.olds[i]
                if i < len(ticket.rejected.olds)
                else ticket.rejected.current
            )
            if rejected:
                continue  # CL-89: rejected: not scope, started or completed while it is
            last = points[k + 1] if k + 1 < len(points) else n
            scope[first] += 1
            scope[last] -= 1
            if status in _STARTED:
                started[first] += 1
                started[last] -= 1
                if status == "done":
                    completed[first] += 1
                    completed[last] -= 1
    out: list[tuple[int, int, int]] = []
    a = b = c = 0
    for j in range(n):
        a, b, c = a + scope[j], b + started[j], c + completed[j]
        out.append((a, b, c))
    return out


def _first_attach_day(db: Database, milestone_id: str) -> date | None:
    row = db.query_one(
        "SELECT min(h.ts) AS ts FROM milestone_members_log l"
        " JOIN ticket_history h ON h.id = l.history_id"
        " WHERE l.milestone_id = ? AND l.op = 'attach'",
        (milestone_id,),
    )
    return None if row is None or row["ts"] is None else local_day(parse_iso(str(row["ts"])))


def window(db: Database, milestone_id: str, start: date | None, today: date) -> list[date]:
    """The days to show: from `start` (default: 89 days back, or the first attach if later; today
    alone when nothing was ever attached) through today. A window that starts after today or is
    longer than `MAX_DAYS` is refused."""
    if start is None:
        first = _first_attach_day(db, milestone_id)
        start = today if first is None else max(first, today - timedelta(days=DEFAULT_DAYS - 1))
        start = min(start, today)
    if start > today:
        raise ApiError("validation_error", "from is in the future", {"field": "from"})
    if (today - start).days + 1 > MAX_DAYS:
        raise ApiError(
            "validation_error", f"the window is at most {MAX_DAYS} days", {"field": "from"}
        )
    return [start + timedelta(days=i) for i in range((today - start).days + 1)]


def _keep_cache_for_zone(db: Database) -> bool:
    """The stored days are final and carry no zone, so they are trusted only in the zone they were
    counted in (CL-717). `meta` remembers it; another zone than the remembered one: the cache rows
    are deleted and the new zone written in ONE write (the next reads count again, the history
    does not depend on the zone). No row yet means the days were counted before this change, in
    `LEGACY_ZONE`: an install in that zone keeps its cache (the row is only written); another zone
    throws it away. True when the cache is for this zone; False when the write did not commit (a
    busy database, or the silent drop of a read request's write for a frozen identity): this read
    then counts without the cache and stores nothing. Any other failure of the write raises and
    fails the read: stale rows are never used."""
    now = str(zone())
    row = db.query_one("SELECT value FROM meta WHERE key = ?", (CACHE_ZONE_KEY,))
    if row is not None and row["value"] == now:
        return True
    outcome: dict[str, bool] = {}
    try:
        with db.write(outcome) as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (CACHE_ZONE_KEY,)).fetchone()
            was = LEGACY_ZONE if row is None else str(row["value"])
            if was != now:
                conn.execute("DELETE FROM milestone_progress_days")
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES (?, ?, ?)",
                (CACHE_ZONE_KEY, now, now_iso()),
            )
    except sqlite3.OperationalError:  # busy: this read goes without the cache
        return False
    # a write of a read request for a frozen identity is rolled back in silence (`dropped`): nothing
    # was deleted and nothing written, so the old rows must not be read under this zone
    return not outcome.get("dropped", False)


def _cached(
    db: Database, milestone_id: str, days: list[date], fixed_until: date
) -> dict[str, tuple[int, int, int]]:
    """The cached days of the window up to `fixed_until`: a row of a later day (a clock that
    moved back) is never trusted; a store from another zone is thrown away first
    (`_keep_cache_for_zone`); yesterday and today are always recomputed."""
    rows = db.query(
        "SELECT day, scope, started, completed FROM milestone_progress_days"
        " WHERE milestone_id = ? AND algo = ? AND day BETWEEN ? AND ?",
        (milestone_id, BURNUP_ALGO, days[0].isoformat(), min(days[-1], fixed_until).isoformat()),
    )
    return {str(r["day"]): (int(r["scope"]), int(r["started"]), int(r["completed"])) for r in rows}


def _store(db: Database, milestone_id: str, rows: dict[str, tuple[int, int, int]]) -> None:
    """Fill the cache; a row of another `algo` is overwritten. A failure to write never fails the
    read (the numbers are already computed)."""
    if not rows:
        return
    try:
        with db.write() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO milestone_progress_days"
                " (milestone_id, day, algo, scope, started, completed) VALUES (?, ?, ?, ?, ?, ?)",
                [(milestone_id, day, BURNUP_ALGO, *c) for day, c in rows.items()],
            )
    except sqlite3.OperationalError:  # busy: the next read fills it
        return


def _markers(db: Database, milestone: sqlite3.Row, first: date, last: date) -> list[BurnupMarker]:
    """The markers inside the window `first..last`: a hand-off or target outside it has no day
    to sit on."""
    found: list[BurnupMarker] = []
    for row in db.query(
        "SELECT created_at FROM milestone_handoffs WHERE milestone_id = ? ORDER BY created_at, id",
        (milestone["id"],),
    ):
        day = local_day(parse_iso(str(row["created_at"])))
        if first <= day <= last:
            found.append(BurnupMarker(day=day.isoformat(), kind="handoff"))
    target = milestone["target_date"]
    if target and first <= date.fromisoformat(str(target)) <= last:
        found.append(BurnupMarker(day=str(target), kind="target"))
    return sorted(found, key=lambda m: (m.day, m.kind))


def burnup(
    db: Database,
    ref: str,
    *,
    start: date | None = None,
    now: datetime | None = None,
    use_cache: bool = True,
) -> BurnupResponse:
    """The burn-up of a milestone (404, 409 `feature_off`, 400 for a bad window)."""
    milestone = get_active_milestone(db, ref)
    mid = str(milestone["id"])
    moment = now or utcnow()
    today = local_day(moment)
    days = window(db, mid, start, today)
    fixed_until = today - timedelta(days=2)  # strictly before yesterday: final
    use_cache = use_cache and _keep_cache_for_zone(db)
    have = _cached(db, mid, days, fixed_until) if use_cache else {}
    missing = [d for d in days if d.isoformat() not in have]
    fresh: dict[str, tuple[int, int, int]] = {}
    if missing:
        counted = counts_per_day(load_tickets(db, mid), mid, [day_end(d) for d in days])
        wanted = set(missing)
        fresh = {d.isoformat(): c for d, c in zip(days, counted, strict=True) if d in wanted}
    if use_cache:
        _store(db, mid, {d: c for d, c in fresh.items() if date.fromisoformat(d) <= fixed_until})
    both = {**have, **fresh}
    return BurnupResponse(
        days=[
            BurnupDay(
                day=d.isoformat(),
                scope=both[d.isoformat()][0],
                started=both[d.isoformat()][1],
                completed=both[d.isoformat()][2],
            )
            for d in days
        ],
        markers=_markers(db, milestone, days[0], days[-1]),
        tz=str(zone()),
    )
