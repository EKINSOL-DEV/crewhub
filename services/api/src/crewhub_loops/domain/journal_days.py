"""Which days (UTC) the write journal watched from midnight to midnight, for the people who decide
about the switch of the roles. It shows; it never touches the switch.

A stretch is written only when it ENDS well: just after midnight and at a clean stop. A server that
stopped hard leaves none, so its day can never count: a day needs proof, not the lack of a mark.
At a clean stop a sum of the watched tables is kept, and the next start compares it before anything
is written. Equal: the stretches join up. The sum stands only in the database.

What it finds are mistakes and forgotten roads. It does not prove that nobody changed something on
purpose: whoever can write in the database can write the sum too."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from crewhub_loops.auth.write_catalogue import GOVERNED, GOVERNED_PLUGINS
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import write_journal
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx, write_tx

log = logging.getLogger(__name__)

DAY, COMMAND, STOP = "write_journal_day:", "write_journal_command:", "write_journal_stop"
SEEDED = "seed_adopted_at"  # `seed.config_loader.ADOPTED_KEY`: the first start is done
KEPT = 60  # days
MARKS = 20  # so many are kept of one day
HOLE = timedelta(minutes=10)  # longer away is an interruption, whatever was written
START_S = 2.0  # what the sum may take at a start; at a stop: what is left
RESERVE_S = 0.3  # what a stop keeps for writing the result and closing the database
JUMP_S = 60.0  # how far the clock may drift from the running time between two looks
TICK_S = 60.0
NEEDED, WITHIN = 1, 21  # so many measured days, within so many days
STANDS = 7  # so many good days in a row, and `differs` leaves the dashboard
# `scripts/write-scoped-writers.txt` in one sum: another writer starts the count again. A test says
# what to put here when that list changes.
HOW = 2  # one more when `_add_up` makes another sum of the same rows
WRITERS = "8de97d55110b1ac3ebc8f6cfa73680381d7df70e35f99caa8f8395739ee47241"
# Never read for the sum. A key or a password, its hash, or a piece of that hash (a fingerprint is
# one); and the moment of ordinary use, which is no change.
_KEYS = frozenset({"digest", "fingerprint", "last_used_at"})
LEFT_OUT: dict[str, frozenset[str]] = {
    "agent_keys": _KEYS,
    "host_keys": _KEYS,
    "users": frozenset({"password_hash"}),
    "agents": frozenset({"last_seen_at"}),
}
# Why a day does not count. Never free text.
WHY = frozenset(
    "off failed unwatched hole too_slow broken_off differs clock lists went_on command".split()
)
KINDS = ("covered", "setup", "uncovered")


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _when(text: object) -> datetime:
    return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _wall() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def lists() -> str:
    """The watched tables, how their rows are named, and who writes them, in one sum."""
    left_out = {name: sorted(columns) for name, columns in sorted(LEFT_OUT.items())}
    tables = sorted((name, repr(g)) for name, g in {**GOVERNED, **GOVERNED_PLUGINS}.items())
    return hashlib.sha256(json.dumps([HOW, left_out, tables, WRITERS]).encode()).hexdigest()


# -- the rows in `meta` -------------------------------------------------------------------------


def _text(value: object) -> str:
    """Read as bytes: SQLite refuses the whole query for one row that is no text."""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else ""


def _read(reader: Reader, key: str) -> str | None:
    row = reader.query_one("SELECT CAST(value AS BLOB) AS value FROM meta WHERE key = ?", (key,))
    return None if row is None else _text(row["value"])


def _rows(reader: Reader, prefix: str) -> dict[str, str]:
    found = reader.query(
        "SELECT CAST(key AS BLOB) AS key, CAST(value AS BLOB) AS value FROM meta"
        " WHERE key >= ? AND key < ?",
        (prefix, prefix + "~"),
    )
    return {_text(r["key"]).removeprefix(prefix): _text(r["value"]) for r in found}


def _store(tx: Tx, key: str, value: dict[str, Any], at: datetime) -> None:
    tx.execute(
        "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, json.dumps(value, separators=(",", ":")), _iso(at)),
    )


def _forget_stop(tx: Tx) -> None:
    tx.execute("DELETE FROM meta WHERE key = 'write_journal_stop'")


def _clean_up(tx: Tx, day: date) -> None:
    """Sixty days stay. Counted in rows too: a clock that is a year ahead takes one, not all."""
    kept = sorted(_rows(tx, DAY), reverse=True)[:KEPT]
    if len(kept) < KEPT:
        return
    oldest = min(kept[-1], (day - timedelta(days=KEPT)).isoformat())
    tx.execute("DELETE FROM meta WHERE key >= 'write_journal_day:' AND key < ?", (DAY + oldest,))
    tx.execute(
        "DELETE FROM meta WHERE key >= 'write_journal_command:' AND key < ?", (COMMAND + oldest,)
    )


@dataclass
class Day:
    """One day as it is kept. Reading refuses whatever this version does not know."""

    lists: str
    stretches: list[dict[str, Any]] = field(default_factory=list)
    broken: list[dict[str, str]] = field(default_factory=list)
    # starts after a clean stop of another version whose sum was still right (`Found.same`)
    restarts: list[dict[str, str]] = field(default_factory=list)

    @classmethod
    def read(cls, text: str) -> Day | None:
        try:
            raw = json.loads(text)
            day = cls(str(raw["lists"]), list(raw["stretches"]), list(raw["broken"]))
            day.restarts = list(raw.get("restarts", []))
            good = all(_when(r["stop"]) <= _when(r["start"]) for r in day.restarts)
            good = good and raw["v"] == 1
            for s in day.stretches:
                good = good and _when(s["from"]) <= _when(s["to"])
                good = good and all(type(s[k]) is int and s[k] >= 0 for k in KINDS)
            for b in day.broken:
                _when(b["at"])
                good = good and b["why"] in WHY
        except (KeyError, TypeError, ValueError, RecursionError):
            return None
        return day if good else None

    def add(self, since: datetime, until: datetime, numbers: dict[str, int]) -> None:
        last = self.stretches[-1] if self.stretches else None
        if last is not None and last["to"] == _iso(since):  # they join up
            last["to"] = _iso(until)
            for kind in KINDS:
                last[kind] += numbers[kind]
        else:
            self.stretches.append({"from": _iso(since), "to": _iso(until), **numbers})

    def until(self, day: date) -> str | None:
        """Watched without a gap from midnight until this moment; None when there is one."""
        at = _iso(_midnight(day))
        for s in self.stretches:
            if s["from"] != at:
                return None
            at = s["to"]
        return at

    def whole(self, day: date) -> bool:
        return self.until(day) == _iso(_midnight(day + timedelta(days=1)))

    def value(self) -> dict[str, Any]:
        kept = {"v": 1, "lists": self.lists, "stretches": self.stretches, "broken": self.broken}
        return {**kept, "restarts": self.restarts} if self.restarts else kept


def _change(tx: Tx, day: date, at: datetime, change: Callable[[Day], None]) -> None:
    """Read, change and write one day in the caller's transaction. An unreadable day stays as it
    is: it does not count, and nothing makes it count."""
    now, text = lists(), _read(tx, DAY + day.isoformat())
    kept = Day(now) if text is None else Day.read(text)
    if kept is None:
        return
    if kept.lists != now:
        kept.lists = now
        kept.broken.append({"at": _iso(at), "why": "lists"})
    change(kept)
    if len(kept.broken) > MARKS:  # what an admin must be told is not cut off
        kept.broken = sorted(kept.broken, key=lambda b: b["why"] != "differs")[:MARKS]
    _store(tx, DAY + day.isoformat(), kept.value(), at)


def _breaks(tx: Tx, at: datetime, why: str) -> None:
    _change(tx, at.date(), at, lambda day: day.broken.append({"at": _iso(at), "why": why}))


# -- the sum of the watched tables --------------------------------------------------------------


def _watched(conn: sqlite3.Connection) -> Iterator[tuple[str, str, str]]:
    """Per watched table that exists: its columns without `LEFT_OUT`, its name, and what to order
    by: its key, or every column that is read when the key is left out (rows that are the same in
    all of those are the same for the sum)."""
    for table in sorted({**GOVERNED, **GOVERNED_PLUGINS}):
        info = conn.execute(f"PRAGMA main.table_info({table})").fetchall()
        if info:
            out = LEFT_OUT.get(table, frozenset())
            columns = ", ".join(f'"{r[1]}"' for r in info if r[1] not in out)
            key = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
            yield columns, table, columns if not key or out & set(key) else ", ".join(key)


@dataclass(frozen=True)
class Sum:
    value: str | None
    event: int
    why: str | None = None


def _add_up(conn: sqlite3.Connection, seconds: float) -> Sum:
    until, event = time.monotonic() + seconds, 0

    def late() -> bool:
        return time.monotonic() > until

    try:
        conn.execute("BEGIN")  # one snapshot for all of it
        try:
            event = _last_event(conn)
            # SQLite asks this in the middle of a statement too, and interrupts it on True
            conn.set_progress_handler(late, 2000)
            total = hashlib.sha256()
            for columns, table, key in _watched(conn):
                total.update(f"{table}: {columns}".encode())
                rows = conn.execute(
                    f"SELECT {columns} FROM main.{table} ORDER BY {key}"  # noqa: S608 - our names
                )
                for n, row in enumerate(rows):
                    if n % 100 == 0 and late():
                        return Sum(None, event, "too_slow")
                    total.update(repr(tuple(row)).encode())
            return Sum(None, event, "too_slow") if late() else Sum(total.hexdigest(), event)
        finally:
            conn.set_progress_handler(None, 0)
            if conn.in_transaction:
                conn.execute("ROLLBACK")
    except sqlite3.Error:
        return Sum(None, event, "too_slow" if late() else "broken_off")


def _last_event(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT max(seq) FROM events").fetchone()
    return int(row[0] or 0)


def _sum(path: str, shared: sqlite3.Connection, seconds: float) -> Sum:
    """On a read connection of its own, so that breaking it off touches nobody else's work."""
    if path == ":memory:":
        return _add_up(shared, seconds)
    try:
        own = sqlite3.connect(
            f"{Path(path).resolve().as_uri()}?mode=ro",
            uri=True,
            isolation_level=None,
            check_same_thread=False,
            timeout=0.1,
        )
    except sqlite3.Error:
        return Sum(None, 0, "broken_off")
    try:
        return _add_up(own, seconds)
    finally:
        own.close()


# -- the start ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Found:
    """What a start reads about the last clean stop: when it was, and why it does not join up."""

    at: datetime | None = None
    why: str | None = None
    same: bool = False  # another version stopped, and its sum is still right


def look_back(path: str, conn: sqlite3.Connection, now: datetime | None = None) -> Found:
    """Before the migration and the config file, so that only what others wrote can differ. It
    writes nothing and never stops a start."""
    try:
        return _look_back(path, conn, now or _wall())
    except Exception as exc:  # noqa: BLE001 - no proof, so the day does not count
        log.warning("the last stop of the write journal is unreadable (%s)", type(exc).__name__)
        return Found()


def look_again(conn: sqlite3.Connection, found: Found) -> Found:
    """After the migration, right before the watch begins: a copy can have taken minutes, and a
    command can have written meanwhile. The sum is not made again: after a migration it never fits.
    As the first look, it never stops a start."""
    if found.at is None or not (found.why is None or found.same):
        return found  # it proves nothing already
    try:
        stop, why = _nothing_since(conn, _wall())
        if stop is None or _when(stop["at"]) != found.at:
            return Found()
        return Found(found.at, why) if why else found
    except Exception as exc:  # noqa: BLE001
        log.warning("the last stop of the write journal is unreadable (%s)", type(exc).__name__)
        return Found()


def _worked_since(conn: sqlite3.Connection, at: datetime) -> bool:
    """An older version ran in between: it knows nothing of the stop, and an account it changed or a
    key it let in makes no event. Only moments are read, never a key. The second of the stop itself
    says nothing."""
    after = (at + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S")
    # only its last row: the table grows for ever and has no index on the moment
    row = conn.execute("SELECT ts FROM audit_entries ORDER BY id DESC LIMIT 1").fetchone()
    if row is not None and str(row[0]) >= after:
        return True
    return any(
        conn.execute(question, (after,)).fetchone() is not None
        for question in (
            "SELECT 1 FROM agent_keys WHERE last_used_at >= ? LIMIT 1",
            "SELECT 1 FROM host_keys WHERE last_used_at >= ? LIMIT 1",
        )
    )


def _look_back(path: str, conn: sqlite3.Connection, now: datetime) -> Found:
    if conn.execute("PRAGMA main.table_info(meta)").fetchone() is None:
        return Found()
    stop, why = _nothing_since(conn, now)
    if stop is None:
        return Found()
    at = _when(stop["at"])
    if why is not None:
        return Found(at, why)
    other = stop["lists"] != lists()
    if stop["sum"] is None:
        why = stop["why"] if stop["why"] in WHY else "broken_off"
        return Found(at, "lists" if other else why)
    found = _sum(path, conn, START_S)
    if other:
        # The day does not count, but the sum can still be the same: a table that this version adds
        # is not there yet, before its migration. Then nothing was written since the stop.
        return Found(at, "lists", same=found.value == stop["sum"])
    if found.value is None:
        return Found(at, found.why)
    if found.value != stop["sum"]:
        return Found(at, "command" if _by_command(conn, at, now) else "differs")
    return Found(at)


def _nothing_since(
    conn: sqlite3.Connection, now: datetime
) -> tuple[dict[str, Any] | None, str | None]:
    """The row of the last clean stop, and why it is no good any more: the time, or that somebody
    worked since. No row: nothing to join up with."""
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (STOP,)).fetchone()
    stop = None if row is None else json.loads(row[0])
    if stop is None or stop["v"] != 1:
        return None, None
    at = _when(stop["at"])
    if now < at:
        return stop, "clock"
    if now - at > HOLE:
        return stop, "hole"
    if _last_event(conn) > int(stop["event"]) or _worked_since(conn, at):
        return stop, "command" if _by_command(conn, at, now) else "went_on"
    return stop, None


def _by_command(conn: sqlite3.Connection, at: datetime, now: datetime) -> bool:
    def rows(prefix: str) -> list[str]:
        sql = "SELECT value FROM meta WHERE key >= ? AND key < ?"
        return [str(r[0]) for r in conn.execute(sql, (prefix, prefix + "~"))]

    ran = [_when(json.loads(v)["last"]) for v in rows(COMMAND)]
    days = [d for d in map(Day.read, rows(DAY)) if d is not None]
    ran += [_when(b["at"]) for d in days for b in d.broken if b["why"] == "command"]
    return any(at <= t <= now for t in ran)


# -- while it runs ------------------------------------------------------------------------------


def _numbers() -> dict[str, int]:
    out = dict.fromkeys(KINDS, 0)
    for (_, _, kind), n in write_journal.counts().items():
        out[kind] += n
    return out


_watching: list[weakref.ref[Watch]] = []  # a server is a process with one of them


def _in_memory() -> int:
    """The uncovered writes that no kept day holds yet. A command has no watch: all of its own."""
    watch = _watching[0]() if _watching else None
    return _numbers()["uncovered"] - (0 if watch is None else watch._base["uncovered"])


def _gap(kept: str | None, today: date, now: str) -> bool:
    """Was today not watched from midnight until now: what is kept of it and the stretch that is
    going on have to join up, as in a whole day. After a hard stop they do not, and what was
    counted before it is gone. A mark that could not be kept yet is a gap too."""
    watch = _watching[0]() if _watching else None
    if watch is None or watch._since is None or watch._pending:
        return True
    if kept is None:
        return watch._since > _midnight(today)
    day = Day.read(kept)
    if day is None or day.broken or day.lists != now:
        return True
    return day.until(today) != _iso(watch._since)


class Watch:
    """The stretch that is going on in this process."""

    def __init__(
        self,
        db: Database,
        found: Found,
        *,
        wall: Callable[[], datetime] = _wall,
        running: Callable[[], float] = time.monotonic,
    ) -> None:
        self._db, self._wall, self._running = db, wall, running
        now = wall()
        self._seen = (now, running())
        self._since: datetime | None = now if found.why or found.at is None else found.at
        self._base = _numbers()
        # what only this start can see: the first look throws the row of the stop away
        self._restart = (
            {"stop": _iso(found.at), "start": _iso(now)} if found.at and found.same else None
        )
        self._jumped = False
        self._dead: str | None = None
        self._pending: list[tuple[datetime, str]] = []
        if found.why is not None:
            self._pending.append((now, found.why))
            if found.at is not None and found.at.date() < now.date():
                self._pending.append((found.at, found.why))
        self._click: Callable[[], datetime | None] = lambda: None
        self._first = True
        self._ended = False
        _watching[:] = [weakref.ref(self)]

    def _clock_went_back(self, now: datetime) -> None:
        """Something kept is later than now: the click on Log, or the end of a stretch. Then the
        clock was set back, and what goes on from now would seem to join up with what is gone. After
        a hard stop nothing else says so. The mark comes at that later moment, so that no click
        before it is proven. The click counts in its own second too; a stretch that ends now is only
        a quick restart."""
        try:
            click, later = self._click(), []
            if click is not None and click.replace(microsecond=0) >= now:
                later.append(click.replace(microsecond=0))
            for name, text in _rows(self._db, DAY).items():
                day = Day.read(text) if _is_day(name) and name >= now.date().isoformat() else None
                ends = [_when(s["to"]) for s in day.stretches] if day else []
                later += [end for end in ends if end > now]
            if later:
                self._pending.append((max(later), "clock"))
        except Exception as exc:  # noqa: BLE001 - it costs the day, never the start
            log.warning("the write journal cannot check the clock (%s)", type(exc).__name__)
            self._dead, self._since = "broken_off", None
            self._pending.append((now, "broken_off"))

    def begin(self, click: Callable[[], datetime | None] = lambda: None) -> None:
        """The first look, inside the start. It waits for no other writer: the start goes first, and
        then this day does not count. `click`: when the roles went on Log."""
        with self._db.exclusive("the first look of the write journal"):
            self._click = click
            self._clock_went_back(self._seen[0])
            wait = self._db.pragma("busy_timeout")
            try:
                self._db.pragma("busy_timeout = 0")
                self.look()
            finally:
                self._db.pragma(f"busy_timeout = {wait}")
            # not written: the next look tries again. A journal that is off began no stretch.
            if self._first and self._dead is None:
                now = self._seen[0]
                self._since, self._base = now, _numbers()
                self._pending.append((now, "broken_off"))

    def tick(self) -> None:
        """Every few seconds. It looks once a minute, and at once when a day is over."""
        (seen, ran), now = self._seen, self._wall()
        if self._running() - ran >= TICK_S or now.date() != seen.date():
            self.look()

    def look(self) -> None:
        """Is it still on, is the clock right, is a day over. A fault here costs the
        day, never a write: what could not be written is tried again at the next look."""
        try:
            with self._db.exclusive("a look at the day of the write journal"):
                if not self._ended:  # the stop writes the last stretch itself
                    self._look(self._wall(), closing=False)
        except Exception as exc:  # noqa: BLE001
            log.warning("a day of the write journal could not be kept (%s)", type(exc).__name__)

    def _look(self, now: datetime, *, closing: bool) -> None:
        running = self._running()
        seen, ran = self._seen
        self._seen = (now, running)
        if abs((now - seen).total_seconds() - (running - ran)) > JUMP_S:
            self._jumped = True
            # also at the time it would have been: set back, `now` can lie before a click on Log
            old = (seen + timedelta(seconds=running - ran)).replace(microsecond=0)
            self._pending += [(now, "clock"), (old, "clock")]
            if seen.date() not in (now.date(), old.date()):  # set back, that day runs again
                self._pending.append((seen, "clock"))
            if self._since is not None:
                self._since, self._base = now, _numbers()
            self._clock_went_back(now)  # a click can lie later than both
        state = write_journal.whole()
        if state != "on" and self._dead is None:
            self._dead = state
            self._pending.append((now, self._dead))
            self._since = None
        crossed = self._since is not None and self._since.date() < now.date()
        if self._dead and seen.date() < now.date():
            self._pending.append((now, self._dead))
        if not (self._first or self._pending or crossed or closing):
            return
        since, numbers = self._since, _numbers()
        part = {k: numbers[k] - self._base[k] for k in KINDS}
        with write_tx(self._db) as tx:
            if self._first:
                _forget_stop(tx)
                if (one := self._restart) is not None:
                    started = _when(one["start"])
                    _change(tx, started.date(), started, lambda day: day.restarts.append(one))
            for at, why in self._pending:
                _breaks(tx, at, why)
            while since is not None and since.date() < now.date():
                day, end = since.date(), _midnight(since.date() + timedelta(days=1))
                self._keep(tx, day, since, end, part, now)
                since, part = end, dict.fromkeys(KINDS, 0)
                if not self._jumped:
                    _clean_up(tx, day)
            if closing and since is not None:
                self._keep(tx, now.date(), since, now, part, now)
                since = now
                part = dict.fromkeys(KINDS, 0)
        if since != self._since:
            self._since, self._base = since, numbers
        self._first, self._pending = False, []

    @staticmethod
    def _keep(
        tx: Tx, day: date, since: datetime, until: datetime, part: dict[str, int], now: datetime
    ) -> None:
        _change(tx, day, now, lambda kept: kept.add(since, until, part))

    def stop(self, left: Callable[[], float]) -> None:
        """At a clean stop, after the last write and with nobody writing any more: the stretch, then
        the sum in the time that is `left`, then the row the next start reads. A fault costs the
        day, never the stop."""
        self._ended = True
        try:
            self._stop(left)
        except Exception as exc:  # noqa: BLE001
            log.warning("the last stretch of the write journal is lost (%s)", type(exc).__name__)

    def _stop(self, left: Callable[[], float]) -> None:
        with self._db.exclusive("the stop: a sum of the watched tables") as conn:
            now = self._wall()
            self._look(now, closing=True)
            if self._since is None:
                return  # it did not watch: nothing to join up with
            seconds = left() - RESERVE_S
            found = (
                _sum(self._db.path, conn, seconds)
                if seconds > 0
                else Sum(None, _last_event(conn), "too_slow")
            )
            value: dict[str, Any] = {
                "v": 1,
                "at": _iso(now),
                "lists": lists(),
                "event": found.event,
                "sum": found.value,
            }
            if found.value is None:
                value["why"] = found.why
            with write_tx(self._db) as tx:
                _store(tx, STOP, value, now)


# -- the operator's command, a process of its own -------------------------------------------------


@dataclass
class Command:
    db: Database
    at: datetime
    base: dict[str, int]


_running: list[Command] = []  # a command is a process with one database


def command_begins(db: Database) -> None:
    """Before a command writes: today does not count until it says how that went. A command that is
    cut off leaves the mark."""
    now = _wall()
    try:
        if not _rows(db, DAY) and _read(db, SEEDED) is None:
            return  # no day to protect; a new install must stay empty until its seed (`seed_all`)
        with write_tx(db) as tx:
            _breaks(tx, now, "command")
        _running[:] = [Command(db, now, _numbers())]
    except Exception as exc:  # noqa: BLE001 - never in the way of the command
        log.warning("the write journal could not mark a command (%s)", type(exc).__name__)


def command_ends(db: Database) -> None:
    """Takes the mark away and adds the numbers up, in one transaction: two at once lose nothing."""
    command = next((c for c in _running if c.db is db), None)
    if command is None:
        return
    _running.clear()
    mark, now = {"at": _iso(command.at), "why": "command"}, _wall()
    state = write_journal.whole()

    def tidy(day: Day) -> None:
        if state != "on":
            day.broken.append({"at": _iso(now), "why": state})
        elif mark in day.broken:
            day.broken.remove(mark)

    try:
        with write_tx(command.db) as tx:
            _change(tx, command.at.date(), now, tidy)
            key = COMMAND + command.at.date().isoformat()
            text, numbers = _read(tx, key), _numbers()
            total = {k: numbers[k] - command.base[k] for k in KINDS}
            if text is not None:
                before = _command(text)
                if before is None:
                    return
                total = {k: total[k] + before[k] for k in KINDS}
            _store(tx, key, {"v": 1, "last": _iso(now), **total}, now)
    except Exception as exc:  # noqa: BLE001
        log.warning("the write journal could not count a command (%s)", type(exc).__name__)


def _command(text: str) -> dict[str, int] | None:
    try:
        raw = json.loads(text)
        _when(raw["last"])
        good = raw["v"] == 1 and all(type(raw[k]) is int and raw[k] >= 0 for k in KINDS)
    except (KeyError, TypeError, ValueError, RecursionError):
        return None
    return {k: raw[k] for k in KINDS} if good else None


# -- what the page says ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Judged:
    """`good` measured days in a row, the last of them `last`. `stopped`: the first day before them
    that does not count, and why (`WHY`, `no_proof`, `unreadable`)."""

    good: int
    uncovered: int
    setup: int
    last: str | None
    stopped: str | None
    why: str | None
    differs: str | None  # something outside crewhub wrote on this day, and no `STANDS` good since
    too_slow: bool  # three restarts in a row, and no good day since
    # what the switch asks: the days, nothing uncovered on them or today, no word nobody knows any
    # more, and a journal that watches now and did so since midnight
    enough: bool
    today: int = 0  # uncovered writes of today, kept or still in memory
    gap: bool = False  # `today` can be too low: not watched since midnight, or unreadable


def judge(
    days: dict[str, str],
    commands: dict[str, str],
    today: date,
    now: str,
    *,
    unknown: int = 0,
    on: bool = True,
    memory: int = 0,
    gap: bool = False,
) -> Judged:
    """Backwards from yesterday, or from today when that is broken already. A day without a measured
    write is skipped. `now`: the sum of the lists of this version. `unknown`: how many actions
    somebody names that crewhub does not know; their writes are among the uncovered ones. `on`: does
    the journal watch now. `memory`: the uncovered writes that no day holds yet.
    `gap`: today was not watched from midnight until now."""
    days = {name: text for name, text in days.items() if _is_day(name)}
    read = {name: Day.read(text) for name, text in days.items()}
    marks = sorted(
        ((b["at"], b["why"], name) for name, d in read.items() if d for b in d.broken), reverse=True
    )
    good = uncovered = setup = in_a_row = 0
    last = stopped = why = None
    current = days.get(today.isoformat())
    broken_now = current is not None and (
        read[today.isoformat()] is None or bool(read[today.isoformat()].broken)  # type: ignore[union-attr]
    )
    begin = today if broken_now else today - timedelta(days=1)
    oldest = min(days, default=None)
    for back in range(WITHIN):
        name = (begin - timedelta(days=back)).isoformat()
        if oldest is None or name < oldest or in_a_row == STANDS:
            break  # the count began here, or nothing asks for more
        day = read.get(name)
        ran = _ran(commands, name)
        reason = _why_not(name, name in days, day, ran, now)
        if reason is not None or day is None or ran is None:
            if good < NEEDED:
                stopped, why = name, reason
            break
        total = {k: ran[k] + sum(s[k] for s in day.stretches) for k in KINDS}
        if not sum(total.values()):
            continue
        in_a_row += 1
        if good == NEEDED:
            continue  # only `differs` asks for older ones
        good, last = good + 1, last or name
        uncovered, setup = uncovered + total["uncovered"], setup + total["setup"]
    differs = next((name for _, w, name in marks if w == "differs"), None)
    # a write under an action that nobody knows is among them, also when a clean restart forgot
    # its name; after a hard stop nothing of today is sure, and that is the gap
    now_kept, text = read.get(today.isoformat()), commands.get(today.isoformat())
    ran = dict.fromkeys(KINDS, 0) if text is None else _command(text)
    leaked = memory + sum(s["uncovered"] for s in (now_kept.stretches if now_kept else ()))
    leaked += ran["uncovered"] if ran is not None else 0
    gap = gap or ran is None
    return Judged(
        good,
        uncovered,
        setup,
        last,
        stopped,
        why,
        differs if in_a_row < STANDS else None,
        _too_slow(marks, read, commands),
        good >= NEEDED and not (uncovered or leaked or unknown or gap) and on,
        leaked,
        gap,
    )


def _ran(commands: dict[str, str], name: str) -> dict[str, int] | None:
    return _command(commands[name]) if name in commands else dict.fromkeys(KINDS, 0)


def _why_not(
    name: str, kept: bool, day: Day | None, ran: dict[str, int] | None, now: str
) -> str | None:
    """Why this one day was not watched whole; None when it was."""
    if not kept:
        return "no_proof"
    if day is None or ran is None:
        return "unreadable"
    if day.broken:
        return next((b["why"] for b in day.broken if b["why"] == "differs"), day.broken[0]["why"])
    if day.lists != now:
        return "lists"
    return None if day.whole(date.fromisoformat(name)) else "no_proof"


def why_not(reader: Reader, names: list[str]) -> dict[str, str | None]:
    """The same answer per day, for the counts of the roles: they count on no day that this journal
    did not watch whole."""
    days, commands, now = _rows(reader, DAY), _rows(reader, COMMAND), lists()
    return {
        name: _why_not(
            name,
            name in days,
            Day.read(days[name]) if name in days else None,
            _ran(commands, name),
            now,
        )
        for name in names
    }


def uncovered_since(reader: Reader, first: str) -> int:
    """The kept uncovered writes of the day `first` and of every day after it. A day that cannot be
    read is a fault: nobody can say that it had none."""
    days, commands = _rows(reader, DAY), _rows(reader, COMMAND)
    total = 0
    for name in days.keys() | commands.keys():
        if not _is_day(name) or name < first:
            continue
        day, ran = Day.read(days[name]) if name in days else Day(""), _ran(commands, name)
        if day is None or ran is None:
            raise ValueError("a kept day of the write journal cannot be read")
        total += ran["uncovered"] + sum(s["uncovered"] for s in day.stretches)
    return total


@dataclass(frozen=True)
class SinceLog:
    """What the journal can say about the time since the click on Log, without a whole day."""

    uncovered: int  # kept and still in memory; of the whole day of the click, also before it
    unknown: int  # actions that somebody names and crewhub does not know
    watching: bool  # now
    lost: str | None  # why a part of that time is not proven (`WHY`, or `gap`)
    alone: datetime | None  # watched without any gap from here until now


def since_log(reader: Reader, click: datetime) -> SinceLog:
    """The stretches from the click until now have to join up. One hole is let through: from the end
    of the last stretch of another version, kept with its own numbers at a clean stop, until the
    start that found the row of exactly that stop within `HOLE`, with a sum that was still right
    (`Day.restarts`). Why a day is broken says nothing here: after a hard stop that can be the same.
    Every other hole can have taken numbers with it, and then 0 is no proof."""
    memory = _in_memory()  # before the days, as in `judged`
    watch = _watching[0]() if _watching else None
    now, click = _wall(), click.replace(microsecond=0)
    begun = None if watch is None or watch._pending else watch._since
    watching = begun is not None and write_journal.whole() == "on"
    # a write of just after midnight can stand on the day before it: the look comes later
    first = (click - timedelta(seconds=2 * TICK_S)).date().isoformat()
    uncovered = memory + uncovered_since(reader, first)  # a day that cannot be read is a fault
    unknown = len(write_journal.unknown_words())
    spans: list[tuple[datetime, datetime]] = []
    restarts: set[tuple[datetime, datetime]] = set()
    # now before the click: the clock was set back since, and what is counted may be from before it
    lost: str | None = "clock" if now < click else None
    for name, text in sorted(_rows(reader, DAY).items()):
        day = Day.read(text) if _is_day(name) and name >= first else None
        if day is None:
            continue
        restarts |= {(_when(r["stop"]), _when(r["start"])) for r in day.restarts}
        spans += [(_when(s["from"]), _when(s["to"])) for s in day.stretches]
        if len(day.broken) >= MARKS:
            lost = "gap"  # there can have been more
        for at, why in ((_when(b["at"]), b["why"]) for b in day.broken):
            if at >= click and why != "lists":  # that one is said after a hard stop too
                lost = lost or why
    if begun is None:
        return SinceLog(uncovered, unknown, False, lost or "gap", None)
    spans.append((begun, max(now, begun)))
    reached: datetime | None = None
    alone: datetime | None = None
    for a, b in sorted(span for span in spans if span[1] >= click):
        if reached is None:
            joins, alone = a <= click, max(a, click)
        else:
            joins = a <= reached or (reached, a) in restarts
            alone = alone if a <= reached else a
        lost = lost if joins else lost or "gap"
        reached = b if reached is None else max(reached, b)
    return SinceLog(uncovered, unknown, watching, lost, alone)


def _is_day(name: str) -> bool:
    """A key that names no day is nobody's day."""
    try:
        day = date.fromisoformat(name)
    except ValueError:
        return False
    return day.isoformat() == name and day.year < 9999


def _too_slow(
    marks: list[tuple[str, str, str]], read: dict[str, Day | None], commands: dict[str, str]
) -> bool:
    """The last three restarts were too slow, and no good day came after them. A restart over
    midnight left a mark on both days and counts once."""

    def good(name: str, day: Day) -> bool:
        ran = _command(commands[name]) if name in commands else {}
        return (
            not day.broken
            and day.whole(date.fromisoformat(name))
            and ran is not None
            and sum(ran.values()) + sum(s[k] for s in day.stretches for k in KINDS) > 0
        )

    since = max((name for name, day in read.items() if day and good(name, day)), default="")
    apart: list[tuple[str, str, str]] = []
    for mark in marks:  # the newest first
        if mark[2] <= since:
            break
        later = apart[-1] if apart else None
        if later is None or later[1:] == (mark[1], mark[2]) or later[1] != mark[1]:
            apart.append(mark)
        elif _when(later[0]) - _when(mark[0]) > HOLE:
            apart.append(mark)
    return len(apart) >= 3 and all(why == "too_slow" for _, why, _ in apart[:3])


def judged(reader: Reader, today: date | None = None) -> Judged:
    memory = _in_memory()  # before the days: one that is kept meanwhile counts twice, never not
    unknown = len(write_journal.unknown_words())
    days, commands = _rows(reader, DAY), _rows(reader, COMMAND)
    on = write_journal.whole() == "on"
    day, now = today or _wall().date(), lists()
    gap = _gap(days.get(day.isoformat()), day, now)
    return judge(days, commands, day, now, unknown=unknown, on=on, memory=memory, gap=gap)
