"""CL-853: which days the write journal watched whole, for the people who decide about the roles."""

import ast
import asyncio
import json
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from itertools import product
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

import crewhub_loops
from conftest import settled_template
from crewhub_loops import backup_gate, serve
from crewhub_loops.api import main
from crewhub_loops.contracts.auth import WriteJournalDays
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import current_version, discover
from crewhub_loops.domain import journal_days as jd
from crewhub_loops.domain import role_count_days, write_journal
from crewhub_loops.domain.board import move_ticket
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.seed.config_loader import ADOPTED_KEY
from crewhub_loops.settings import Settings
from crewhub_loops.shutdown import ShutdownClock
from test_park_kept_every_writer import world

DAY = date(2026, 12, 27)
NOON = datetime(2026, 12, 27, 12, tzinfo=UTC)
ROOT = Path(crewhub_loops.__file__).resolve().parents[4]


class Clock:
    """A wall clock and a running clock that only move when a test says so."""

    def __init__(self, at: datetime = NOON) -> None:
        self.at, self.ran = at, 0.0

    def on(self, **by: float) -> None:
        self.at += timedelta(**by)
        self.ran += timedelta(**by).total_seconds()


@pytest.fixture
def db() -> Iterator[Database]:
    write_journal.reset_process_state()
    made, _ = world()
    create_ticket(made, None, actor_id="nick", project="demo", title="first")  # the journal is on
    yield made
    made.close()


def look_back(db: Database, clock: Clock) -> jd.Found:
    with db.exclusive("a start") as conn:
        return jd.look_back(db.path, conn, clock.at)


def begin(db: Database, clock: Clock) -> jd.Watch:
    """A start, without the thread."""
    watch = jd.Watch(db, look_back(db, clock), wall=lambda: clock.at, running=lambda: clock.ran)
    watch.look()
    return watch


def write(db: Database, title: str = "one more") -> None:
    ticket = create_ticket(db, None, actor_id="nick", project="demo", title=title)
    move_ticket(
        db, None, str(ticket["id"]), actor_id="nick", version=int(ticket["version"]),
        status="in_progress", after_id=None,
    )  # fmt: skip


def meta(db: Database, key: str) -> Any:
    row = db.query_one("SELECT value FROM meta WHERE key = ?", (key,))
    return None if row is None else json.loads(row["value"])


def whys(db: Database, day: date = DAY) -> list[str]:
    kept = meta(db, jd.DAY + day.isoformat())
    return [] if kept is None else [b["why"] for b in kept["broken"]]


def judged(db: Database, today: date) -> jd.Judged:
    return jd.judged(db, today)


def test_a_day_with_a_clean_restart_in_it_is_watched_whole(db: Database) -> None:
    clock = Clock(datetime(2026, 12, 26, 23, tzinfo=UTC))
    watch = begin(db, clock)
    clock.on(hours=2)
    watch.look()  # just after midnight: the 26th ends, not whole
    write(db)
    clock.on(hours=11)
    watch.stop(lambda: 5.0)
    assert meta(db, jd.STOP)["sum"] and not whys(db)
    clock.on(seconds=20)
    watch = begin(db, clock)
    assert meta(db, jd.STOP) is None  # read once
    write(db)
    clock.on(hours=12)
    watch.look()
    (stretch,) = meta(db, jd.DAY + "2026-12-27")["stretches"]
    assert stretch["from"] == "2026-12-27T00:00:00Z" and stretch["to"] == "2026-12-28T00:00:00Z"
    assert stretch["covered"] > 0
    found = judged(db, date(2026, 12, 28))
    assert (found.good, found.last, found.why) == (1, "2026-12-27", None)


def test_a_hard_stop_leaves_no_proof(db: Database) -> None:
    clock = Clock(datetime(2026, 12, 27, tzinfo=UTC))
    begin(db, clock)
    clock.on(hours=5)
    watch = begin(db, clock)  # the first one never said goodbye
    clock.on(hours=20)
    watch.look()
    assert judged(db, date(2026, 12, 28)).why == "no_proof"


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ("UPDATE users SET role = 'member' WHERE principal_id = 'nick'", "differs"),
        (
            "INSERT INTO events (type, project_id, actor_id, payload, ts)"
            " SELECT type, project_id, actor_id, payload, ts FROM events LIMIT 1",
            "went_on",
        ),
        (  # an older version of crewhub: an account it changed makes an entry and no event
            "INSERT INTO audit_entries (ts, actor_id, action)"
            " VALUES ('2026-12-27T12:00:20.000Z', 'nick', 'user.role')",
            "went_on",
        ),
    ],
)
def test_what_changed_while_it_was_stopped_is_found(db: Database, change: str, why: str) -> None:
    clock = Clock()
    begin(db, clock).stop(lambda: 5.0)
    clock.on(seconds=30)
    with db.write() as conn:
        conn.execute(change)
    begin(db, clock)
    assert whys(db) == [why]
    found = judged(db, DAY)
    assert found.why == why and (found.differs is not None) == (why == "differs")


def test_the_operators_command_is_no_strange_hand_and_two_lose_nothing(db: Database) -> None:
    clock = Clock(jd._wall())
    today = clock.at.date()
    begin(db, clock).stop(lambda: 5.0)
    assert not whys(db, today)
    for _ in range(2):
        jd.command_begins(db)
        assert "command" in whys(db, today)  # one that is cut off leaves this
        write(db)
        jd.command_ends(db)
        assert not whys(db, today)
    both = meta(db, jd.COMMAND + today.isoformat())["covered"]
    jd.command_ends(db)  # over already: nothing twice
    assert both > 0 and meta(db, jd.COMMAND + today.isoformat())["covered"] == both
    clock.on(seconds=30)
    begin(db, clock)
    assert whys(db, today) == ["command"]
    assert judged(db, today).differs is None


@pytest.mark.parametrize(
    ("key", "value", "why"),
    [
        ("at", "2026-12-27T12:00:40Z", "clock"),
        ("at", "2026-12-27T11:40:00Z", "hole"),
        ("lists", "another version", "lists"),
        ("sum", None, "broken_off"),
        ("v", 2, None),
        ("at", "a while ago", None),
    ],
)
def test_a_stop_that_cannot_be_used_says_why_and_the_start_goes_on(
    db: Database, key: str, value: object, why: str | None
) -> None:
    clock = Clock()
    begin(db, clock).stop(lambda: 5.0)
    row = {**meta(db, jd.STOP), key: value, "why": "a word of another version"}
    with write_journal_tx(db) as tx:
        jd._store(tx, jd.STOP, row, clock.at)
    clock.on(seconds=30)
    begin(db, clock)
    assert whys(db) == ([why] if why else [])
    assert meta(db, jd.STOP) is None


def write_journal_tx(db: Database) -> Any:
    from crewhub_loops.domain.tx import write_tx

    return write_tx(db)


@pytest.mark.parametrize("by", [timedelta(days=366), timedelta(hours=-3)])
def test_a_clock_that_jumps_costs_the_day_and_wipes_nothing(db: Database, by: timedelta) -> None:
    clock = Clock()
    with write_journal_tx(db) as tx:
        for n in range(1, 62):
            jd._change(tx, DAY - timedelta(days=n), clock.at, lambda day: None)
    watch = begin(db, clock)
    clock.at += by
    clock.ran += 60
    watch.look()
    for _ in range(2):
        clock.on(days=1)
        watch.look()
    # at the new time and at the one it would have been: the same day only for the hours back
    assert set(whys(db)) == {"clock"} and whys(db, clock.at.date() - timedelta(days=2))
    assert len(jd._rows(db, jd.DAY)) >= 61


def test_sixty_days_stay(db: Database) -> None:
    clock = Clock()
    with write_journal_tx(db) as tx:
        for n in range(1, 80):
            jd._change(tx, DAY - timedelta(days=n), clock.at, lambda day: None)
    watch = begin(db, clock)
    clock.on(days=1)
    watch.look()
    kept = sorted(jd._rows(db, jd.DAY))
    assert kept[0] == (DAY - timedelta(days=60)).isoformat() and kept[-1] == DAY.isoformat()


def test_a_journal_that_fell_out_costs_every_day_it_is_out(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    watch = begin(db, clock)
    monkeypatch.setattr(write_journal, "whole", lambda: "failed")
    watch.look()
    clock.on(days=1)
    watch.look()
    watch.stop(lambda: 5.0)
    assert whys(db) == ["failed"] and whys(db, DAY + timedelta(days=1)) == ["failed"]
    assert meta(db, jd.STOP) is None


# -- the sum: in time, after the last write, before the migration ---------------------------------


def slow(monkeypatch: pytest.MonkeyPatch) -> None:
    """A question that never ends by itself: only the interrupt can break it off."""
    count = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n) SELECT max(i) FROM n"
    monkeypatch.setattr(jd, "_watched", lambda conn: iter([(f"({count})", "meta", "1")]))


def test_a_slow_sum_is_broken_off_at_a_stop_and_the_last_write_is_kept(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, order = Clock(), []
    watch = begin(db, clock)
    slow(monkeypatch)
    monkeypatch.setattr(jd, "RESERVE_S", 0.0)
    monkeypatch.setattr(main.reader_log, "flush", lambda *a, **k: order.append("last write"))
    monkeypatch.setattr(main.reader_log, "warn_unflushed", lambda: None)
    real = jd._sum
    monkeypatch.setattr(jd, "_sum", lambda *a: (order.append("sum"), real(*a[:2], 0.01))[1])
    stop = ShutdownClock(now=lambda: 0, deadline=5)
    stop.after_last_write = watch.stop
    began = time.monotonic()
    main._last_write(db, stop, safe=True)
    assert time.monotonic() - began < 1 and db.closed
    assert order == ["last write", "sum"]


KEYS = (
    "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at)"
    " VALUES ('{0}', 'lead', '{0}', '2026-12-27T00:00:00Z')"
)


def test_neither_a_key_nor_its_ordinary_use_gets_into_the_sum(db: Database) -> None:
    def total(change: str) -> str | None:
        with db.exclusive("a test") as conn:
            conn.execute(change)
            return jd._add_up(conn, 5).value

    with db.exclusive("a test") as conn:
        conn.execute("DELETE FROM agent_keys")
    one = total(KEYS.format("a" * 64))
    assert one == total("UPDATE agent_keys SET last_used_at = '2026-12-27T12:00:30Z'")
    assert one == total("UPDATE agents SET last_seen_at = '2026-12-27T12:00:30Z'")
    assert one == total("UPDATE users SET password_hash = 'another'")
    assert one != total("UPDATE agent_keys SET revoked_at = '2026-12-27T12:00:30Z'")
    with db.exclusive("a test") as conn:
        read = [columns + key for columns, _, key in jd._watched(conn)]
    assert not [r for r in read if re.search("digest|fingerprint|password", r)]


# Columns whose name looks like a secret and that are none: somebody decided about each.
NO_SECRET = {
    ("tickets", "key"),  # its name, as in AA-1
    ("users", "cred_version"),  # counts the sign-outs everywhere
    ("p_intake_files", "sha256"),  # of the file that somebody sent
    ("p_intake_files", "storage_key"),  # the name the file is stored under
    ("p_intake_removals", "storage_key"),  # the same name, of a file that has to go
}


def test_a_new_column_that_looks_like_a_secret_waits_for_a_decision(db: Database) -> None:
    from crewhub_loops.plugins import migrations

    migrations.apply(db, "intake", ROOT / "plugins/intake")
    looks = re.compile(
        "hash|digest|passw|token|secret|cred|key|sha|fingerprint|salt|nonce|signature|cookie|code"
    )
    found = {
        (table, str(column["name"]))
        for table in {**jd.GOVERNED, **jd.GOVERNED_PLUGINS}
        for column in db.query(f"PRAGMA table_info({table})")
        if looks.search(str(column["name"]))
    }
    left_out = {(t, c) for t, columns in jd.LEFT_OUT.items() for c in columns}
    assert found - left_out == NO_SECRET, "leave it out of the sum, or say here why it is none"
    for table, column in left_out:
        assert db.query_one(f"SELECT count({column}) AS n FROM {table}") is not None


def test_a_key_used_before_the_stop_costs_nothing_and_after_it_somebody_worked(
    db: Database,
) -> None:
    clock = Clock()
    with db.write() as conn:
        conn.execute(KEYS.format("b" * 64))
    begin(db, clock).stop(lambda: 5.0)
    clock.on(seconds=30)
    for used, why in (("2026-12-27T11:59:59.900Z", None), ("2026-12-27T12:00:20.000Z", "went_on")):
        with db.write() as conn:
            conn.execute("UPDATE agent_keys SET last_used_at = ?", (used,))
        assert look_back(db, clock) == jd.Found(NOON, why)


def test_a_day_with_a_table_that_is_not_watched_does_not_count(db: Database) -> None:
    with db.exclusive("a test: a plugin of another version") as conn:
        conn.execute("CREATE TABLE p_intake_files (project_id TEXT, file_id TEXT)")
    clock = Clock()
    watch = begin(db, clock)
    write(db)
    clock.on(minutes=1)
    watch.look()
    assert meta(db, f"write_journal_day:{DAY}")["broken"][-1]["why"] == "unwatched"
    with db.reading() as reader:
        assert jd.judged(reader, DAY + timedelta(days=1)).good == 0


def test_a_start_whose_sum_is_broken_off_skips_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    slow(monkeypatch)
    told: list[jd.Sum] = []

    def look(path: str, conn: sqlite3.Connection) -> jd.Found:
        conn.execute("CREATE TABLE events (seq INTEGER)")
        conn.execute("CREATE TABLE meta (key TEXT)")
        conn.execute("INSERT INTO meta VALUES ('a row')")
        told.append(jd._add_up(conn, 0.01))
        conn.execute("DROP TABLE events")
        conn.execute("DROP TABLE meta")
        return jd.Found(NOON, told[0].why)

    monkeypatch.setattr(main.journal_days, "look_back", look)
    state = main.build_state(Settings(db_path=Path(":memory:"), config_dir=ROOT / "config"))
    assert told == [jd.Sum(None, 0, "too_slow")]
    with state.db.exclusive("a test") as conn:  # the very connection the sum was broken off on
        assert current_version(conn) == len(discover())  # the migration came after it, whole
    with state.db.write() as conn:
        conn.execute("UPDATE meta SET value = value")
    assert "journal_days" in state.services
    state.db.close()


def test_the_sum_takes_nothing_from_a_connection_that_goes_on(db: Database) -> None:
    with db.exclusive("a test") as conn:
        assert jd._add_up(conn, 5).value and jd._add_up(conn, -1).why == "too_slow"
        endless = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n LIMIT 9999)"
        assert conn.execute(f"{endless} SELECT max(i) FROM n").fetchone()[0] == 9999
        assert not conn.in_transaction


def test_a_slow_sum_does_not_hold_up_a_start(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    begin(db, clock).stop(lambda: 5.0)
    slow(monkeypatch)
    monkeypatch.setattr(jd, "START_S", 0.01)
    began = time.monotonic()
    begin(db, clock)
    assert time.monotonic() - began < 1 and whys(db) == ["too_slow"]


def test_no_time_left_at_a_stop_makes_no_sum_and_a_fault_does_not_reach_it(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    watch = begin(db, clock)
    watch.stop(lambda: 0.1)
    assert (meta(db, jd.STOP)["sum"], meta(db, jd.STOP)["why"]) == (None, "too_slow")
    monkeypatch.setattr(watch, "_look", lambda *a, **k: 1 / 0)
    watch.stop(lambda: 5.0)  # raises nothing


def test_the_sum_sees_every_column_and_not_the_order_of_writing() -> None:
    def total(*rows: tuple[str, str]) -> str | None:
        conn = sqlite3.connect(":memory:", isolation_level=None)
        conn.execute("CREATE TABLE events (seq INTEGER)")
        conn.execute("CREATE TABLE users (principal_id TEXT PRIMARY KEY, role TEXT)")
        conn.executemany("INSERT INTO users VALUES (?, ?)", rows)
        return jd._add_up(conn, 5).value

    assert total(("a", "x"), ("b", "y")) == total(("b", "y"), ("a", "x")) != total(("a", "x"))
    assert total(("a", "x")) != total(("a", "y"))
    # another sum of the same rows is no strange hand: raise `HOW`, and put it here
    assert (jd.HOW, str(total(("a", "x")))[:16]) == (2, "ad53f96717e13552")


def test_the_start_compares_before_the_migration_and_the_stop_sums_after_the_last_write() -> None:
    source = Path(main.__file__).read_text(encoding="utf-8")
    assert source.index("journal_days.look_back(") < source.index("backup_gate.migrate(conn")
    last = source[source.index("def _last_write(") :]
    order = [
        "reader_log.flush(",
        "clock.after_last_write(",
        "db.close_if_idle(workers_stopped=idle)",
    ]
    places = [last.index(w) for w in order]
    assert places == sorted(places)


# -- judging ----------------------------------------------------------------------------------------


def day_row(lists: str = "L", *, covered: int = 5, uncovered: int = 0, broken: str = "") -> Any:
    def row(day: date) -> str:
        at, end = (jd._iso(jd._midnight(day + timedelta(days=n))) for n in (0, 1))
        stretch = {"from": at, "to": end, "covered": covered, "setup": 1 if covered else 0}
        marks = [{"at": at, "why": broken}] if broken else []
        stretches = [{**stretch, "uncovered": uncovered}]
        return json.dumps({"v": 1, "lists": lists, "stretches": stretches, "broken": marks})

    return row


def judge(*days: Any, commands: dict[int, str] | None = None) -> jd.Judged:
    """`days`: yesterday first."""
    rows = {
        (DAY - timedelta(days=n)).isoformat(): make(DAY - timedelta(days=n))
        for n, make in enumerate(days, 1)
        if make is not None
    }
    ran = {(DAY - timedelta(days=n)).isoformat(): v for n, v in (commands or {}).items()}
    return jd.judge(rows, ran, DAY, "L")


GOOD, EMPTY, LEAK = day_row(), day_row(covered=0), day_row(uncovered=3)


def test_one_measured_day_without_an_uncovered_write_is_enough() -> None:
    assert judge(GOOD).enough and judge(*[GOOD] * 7).setup == 1  # only the last one
    assert not judge().enough and not judge(EMPTY).enough
    leak = judge(LEAK, GOOD)
    assert (leak.good, leak.uncovered, leak.enough) == (1, 3, False)
    assert judge(GOOD, LEAK).enough
    assert judge(*[EMPTY] * 20, GOOD).enough  # a quiet day is skipped
    assert not judge(*[EMPTY] * 21, GOOD).enough  # within 21 days


def test_a_strange_hand_stays_on_the_dashboard_until_seven_good_days() -> None:
    strange = day_row(broken="differs")
    for n in range(7):
        found = judge(*[GOOD, EMPTY] * n, strange)
        assert (found.enough, found.differs is not None) == (n > 0, True)
        assert found.stopped == (None if n else "2026-12-26")
    assert judge(*[GOOD, EMPTY] * 7, strange).differs is None


def test_the_page_says_the_rule_that_the_code_follows() -> None:
    assert WriteJournalDays.model_fields["needed"].default == jd.NEEDED
    page = (ROOT / "apps/web/src/i18n/en/watchdog.ts").read_text(encoding="utf-8")
    said = "A day without any change is skipped. A day that does not count starts the count again."
    assert f'"watchdog.days.rule": "{said}"' in page
    skipped = judge(EMPTY, EMPTY, GOOD)
    assert (skipped.good, skipped.stopped) == (1, None)
    again = judge(EMPTY, day_row(broken="hole"), GOOD, GOOD)
    assert (again.good, again.stopped, again.why) == (0, "2026-12-25", "hole")


@pytest.mark.parametrize(
    ("bad", "why"),
    [
        (day_row("another list"), "lists"),
        (day_row(broken="hole"), "hole"),
        (day_row(broken="a word of later"), "unreadable"),
        (lambda day: '{"v":2}', "unreadable"),
        (lambda day: "not json", "unreadable"),
        (None, "no_proof"),
    ],
)
def test_a_day_that_does_not_count_ends_the_row(bad: Any, why: str) -> None:
    found = judge(bad, *[GOOD] * 7)
    assert (found.good, found.stopped, found.why) == (0, "2026-12-26", why)


def test_a_word_nobody_knows_must_be_gone_first() -> None:
    days = {
        (DAY - timedelta(days=n)).isoformat(): GOOD(DAY - timedelta(days=n)) for n in range(1, 8)
    }
    assert jd.judge(days, {}, DAY, "L").enough
    held = jd.judge(days, {}, DAY, "L", unknown=1)
    assert (held.good, held.enough) == (1, False)


def _seven() -> dict[str, str]:
    return {
        (DAY - timedelta(days=n)).isoformat(): GOOD(DAY - timedelta(days=n)) for n in range(1, 8)
    }


def test_an_uncovered_write_of_today_is_not_enough_kept_or_still_in_memory() -> None:
    today = DAY.isoformat()
    ran = {"v": 1, "last": "2026-12-27T09:00:00Z", "covered": 1, "setup": 0, "uncovered": 0}
    fine = {today: json.dumps(ran)}
    found = jd.judge({**_seven(), today: GOOD(DAY)}, fine, DAY, "L")
    assert (found.enough, found.today) == (True, 0)
    for days, commands, memory, n in (
        ({today: LEAK(DAY)}, {}, 0, 3),
        ({}, {today: json.dumps({**ran, "uncovered": 2})}, 0, 2),
        ({}, {}, 1, 1),
        ({today: LEAK(DAY)}, {today: json.dumps({**ran, "uncovered": 2})}, 1, 6),
    ):
        held = jd.judge({**_seven(), **days}, commands, DAY, "L", memory=memory)
        assert (held.good, held.uncovered, held.enough, held.today) == (1, 0, False, n)
    unread = jd.judge(_seven(), {today: "?"}, DAY, "L")  # it cannot say there was none
    assert (unread.good, unread.gap, unread.enough) == (1, True, False)
    held = jd.judge(_seven(), {}, DAY, "L", gap=True)
    assert (held.good, held.gap, held.enough) == (1, True, False)
    assert not jd.judge({**_seven(), today: "?"}, {}, DAY, "L").enough


def _since_midnight(db: Database) -> tuple[Clock, jd.Watch]:
    """Seven good days, and a server that has watched since midnight. It is noon now."""
    clock = Clock(jd._midnight(DAY))
    with db.write() as conn:
        for name, text in _seven().items():
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, '')",
                (jd.DAY + name, text.replace('"L"', f'"{jd.lists()}"')),
            )
    write_journal.sandbox(db)  # an uncovered write is on purpose here
    watch = begin(db, clock)
    write(db)
    clock.on(hours=12)
    assert judged(db, DAY).enough
    return clock, watch


def _slip(db: Database) -> None:
    slip: Any = ("some-plugin.close",)
    with write_tx(db) as tx, write_journal.authorize(tx, slip, ()):
        tx.execute("UPDATE tickets SET title = 'odd'")


def test_an_unknown_action_of_today_holds_it_up_after_a_clean_restart_too(db: Database) -> None:
    clock, watch = _since_midnight(db)
    _slip(db)
    assert write_journal.unknown_words() and not judged(db, DAY).enough
    n = judged(db, DAY).today
    assert n > 0
    clock.on(hours=1)
    watch.stop(lambda: 5.0)
    assert judged(db, DAY).today == n  # kept now, and counted once
    write_journal.reset_process_state()
    clock.on(seconds=20)
    watch = begin(db, clock)
    assert not write_journal.unknown_words() and not whys(db)
    found = judged(db, DAY)
    assert (found.good, found.today, found.gap, found.enough) == (1, n, False, False)


def test_a_clean_restart_leaves_no_gap_and_a_hard_stop_does(db: Database) -> None:
    clock, watch = _since_midnight(db)
    watch.stop(lambda: 5.0)
    clock.on(seconds=20)
    watch = begin(db, clock)
    assert judged(db, DAY).enough  # as a whole day may have a clean restart in it
    _slip(db)
    write_journal.reset_process_state()  # killed: what it had counted is gone
    clock.on(seconds=20)
    watch = begin(db, clock)
    found = judged(db, DAY)
    assert (found.good, found.today, found.gap, found.enough) == (1, 0, True, False)
    watch.stop(lambda: 5.0)
    clock.on(seconds=20)
    watch = begin(db, clock)
    assert judged(db, DAY).gap  # a clean one afterwards does not mend it


@pytest.mark.parametrize("minutes", [30, -30])
def test_a_jump_of_the_clock_that_is_not_kept_yet_holds_it_up(
    db: Database, monkeypatch: pytest.MonkeyPatch, minutes: int
) -> None:
    clock, watch = _since_midnight(db)
    _slip(db)
    write_journal.reset_process_state()
    clock.at += timedelta(minutes=minutes)
    with monkeypatch.context() as mp:
        mp.setattr(jd, "write_tx", Mock(side_effect=RuntimeError("locked")))
        watch.look()
    assert not whys(db) and judged(db, DAY).good == 1
    assert (judged(db, DAY).gap, judged(db, DAY).enough) == (True, False)


def test_today_is_watched_only_when_it_all_joins_up(db: Database) -> None:
    _, watch = _since_midnight(db)
    noon, none = jd._iso(NOON), dict.fromkeys(jd.KINDS, 0)

    def kept(**changed: Any) -> str:
        row = {"v": 1, "lists": "L", "broken": []}
        first = {"from": "2026-12-27T00:00:00Z", "to": noon, **none}
        return json.dumps({**row, "stretches": [first], **changed})

    watch._since = NOON
    assert not jd._gap(kept(), DAY, "L")
    late = {"from": "2026-12-27T00:00:01Z", "to": noon, **none}
    mark = {"at": noon, "why": "hole"}
    for text in (None, "?", kept(stretches=[late]), kept(broken=[mark]), kept(lists="other")):
        assert jd._gap(text, DAY, "L")
    for since in (NOON - timedelta(seconds=1), NOON + timedelta(seconds=1), None):
        watch._since = since
        assert jd._gap(kept(), DAY, "L")
    watch._since, watch._pending = NOON, [(NOON, "clock")]
    assert jd._gap(kept(), DAY, "L")
    jd._watching.clear()  # nobody watches here
    assert jd._gap(None, DAY, "L")


def test_what_was_uncovered_on_a_day_before_is_not_counted_as_today(db: Database) -> None:
    clock = Clock()
    write_journal.sandbox(db)
    watch = begin(db, clock)
    with write_tx(db) as tx:
        tx.execute("UPDATE tickets SET title = 'nobody approved this'")
    assert judged(db, DAY).today > 0
    clock.on(hours=13)
    watch.look()  # just after midnight
    assert judged(db, DAY + timedelta(days=1)).today == 0


def test_a_command_on_a_new_install_leaves_it_empty_for_its_first_start(db: Database) -> None:
    jd.command_begins(db)
    write(db)
    jd.command_ends(db)
    assert not db.query("SELECT key FROM meta WHERE key >= 'write_journal' AND key < 'write_k'")


def test_a_tick_looks_once_a_minute_and_at_midnight(db: Database) -> None:
    clock = Clock(datetime(2026, 12, 27, 23, 59, 50, tzinfo=UTC))
    watch, looks = begin(db, clock), []
    watch.look = lambda: looks.append(clock.ran)  # type: ignore[method-assign]
    clock.on(seconds=5)
    watch.tick()
    assert not looks
    clock.on(seconds=5)
    watch.tick()
    assert looks == [10.0]


def test_a_command_counts_along_and_an_unreadable_one_costs_its_day() -> None:
    row = {"v": 1, "last": "2026-12-26T09:00:00Z", "covered": 0, "setup": 1, "uncovered": 2}
    assert judge(GOOD, commands={1: json.dumps(row)}).uncovered == 2
    assert judge(GOOD, commands={1: "?"}).why == "unreadable"


def test_three_slow_restarts_in_a_row_are_said() -> None:
    slow_day = day_row(broken="too_slow")
    assert judge(slow_day, slow_day, slow_day).too_slow
    assert not judge(slow_day, day_row(broken="hole"), slow_day, slow_day).too_slow
    assert not judge(GOOD, slow_day, slow_day, slow_day).too_slow  # over, since a good day
    assert not judge(slow_day, GOOD, slow_day, slow_day).too_slow
    assert judge(slow_day, EMPTY, slow_day, slow_day).too_slow  # a day without a change is skipped


def test_a_slow_restart_over_midnight_is_one() -> None:
    def marked(*at: str) -> Any:
        return lambda day: json.dumps(
            {"v": 1, "lists": "L", "stretches": [],
             "broken": [{"at": f"{day}T{t}Z", "why": "too_slow"} for t in at]}
        )  # fmt: skip

    assert not judge(marked("00:00:20"), marked("12:00:00", "23:59:50")).too_slow
    assert judge(marked("00:00:20", "00:02:00"), marked("23:59:50", "12:00:00")).too_slow


def test_the_days_are_not_enough_while_the_journal_does_not_watch() -> None:
    days = {
        (DAY - timedelta(days=n)).isoformat(): GOOD(DAY - timedelta(days=n)) for n in range(1, 8)
    }
    assert jd.judge(days, {}, DAY, "L").enough
    assert not jd.judge(days, {}, DAY, "L", on=False).enough


def test_a_row_that_names_no_day_is_left_alone() -> None:
    days = {
        (DAY - timedelta(days=n)).isoformat(): GOOD(DAY - timedelta(days=n)) for n in range(1, 8)
    }
    odd = dict.fromkeys(("zzz", "", "20261226", "9999-12-31"), GOOD(DAY))
    assert jd.judge({**days, **odd}, {}, DAY, "L") == jd.judge(days, {}, DAY, "L")


@pytest.mark.parametrize("value", ["CAST(X'7BFF' AS TEXT)", "X'00FF'", f"'{'[' * 20000}'"])
def test_a_damaged_row_costs_its_day_and_nothing_else(db: Database, value: str) -> None:
    clock = Clock()
    watch = begin(db, clock)
    with db.write() as conn:
        for key in (jd.DAY + "2026-12-27", jd.DAY + "2026-12-26", jd.COMMAND + "2026-12-26"):
            conn.execute(
                f"INSERT INTO meta (key, value, updated_at) VALUES (?, {value}, '')", (key,)
            )
    found = judged(db, date(2026, 12, 28))
    assert (found.why, found.stopped) == ("unreadable", "2026-12-27")
    watch.stop(lambda: 5.0)
    assert meta(db, jd.STOP)["sum"]  # the stop is still kept


def test_what_an_admin_must_be_told_is_never_cut_off(db: Database) -> None:
    watch = begin(db, Clock())
    watch._pending = [(NOON, "clock")] * 30 + [(NOON, "differs")]
    watch.look()
    assert whys(db)[0] == "differs" and len(whys(db)) == 20


@pytest.mark.parametrize(("left", "asked"), [(0.2, []), (2.0, ["busy_timeout = 0", "stop"])])
def test_the_last_stretch_needs_time_and_waits_for_no_other_writer(
    monkeypatch: pytest.MonkeyPatch, left: float, asked: list[str]
) -> None:
    monkeypatch.setattr(main, "reader_log", Mock())
    db, order = Mock(), []
    db.lock_held.return_value = False
    db.pragma.side_effect = order.append
    clock = ShutdownClock(now=lambda: 0, deadline=left)
    clock.after_last_write = lambda _: order.append("stop")
    main._last_write(db, clock, safe=True)
    assert order[-2:] == asked


def test_a_start_waits_for_no_other_writer_and_that_day_does_not_count(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, waits = Clock(), []
    begin(db, clock).stop(lambda: 5.0)
    usual = db.pragma("busy_timeout")
    watch = jd.Watch(db, look_back(db, clock), wall=lambda: clock.at, running=lambda: clock.ran)

    def busy(_: Any) -> None:
        waits.append(db.pragma("busy_timeout"))
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(jd, "write_tx", busy)
        watch.begin()
    assert waits == [0] and db.pragma("busy_timeout") == usual and not whys(db)
    clock.on(minutes=1)
    watch.tick()
    assert whys(db) == ["broken_off"] and meta(db, jd.STOP) is None

    watch = jd.Watch(db, jd.Found(), wall=lambda: clock.at, running=lambda: clock.ran)
    with monkeypatch.context() as patch:
        patch.setattr(jd, "write_tx", busy)
        patch.setattr(jd.write_journal, "whole", lambda: "off")
        watch.begin()
    assert watch._since is None  # nobody watches, so no stretch begins


def test_the_first_look_comes_with_the_migration(monkeypatch: pytest.MonkeyPatch) -> None:
    looks: list[int] = []

    def look(watch: jd.Watch) -> None:
        with watch._db.exclusive("a test") as conn:
            looks.append(current_version(conn))

    monkeypatch.setattr(jd.Watch, "look", look)
    state = main.build_state(Settings(db_path=Path(":memory:"), config_dir=ROOT / "config"))
    assert looks == [len(discover())]
    state.db.close()


# -- what it may touch, and who may see it ------------------------------------------------------------


def test_another_list_of_writers_starts_the_count_again() -> None:
    import hashlib

    text = (ROOT / "scripts/write-scoped-writers.txt").read_text(encoding="utf-8")
    lines = [x for x in text.splitlines() if x.strip() and not x.startswith("#")]
    now = hashlib.sha256("".join(f"{x}\n" for x in lines).encode()).hexdigest()
    assert now == jd.WRITERS, f"put {now} in journal_days.WRITERS"


def test_another_watched_table_or_key_starts_the_count_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = jd.lists()
    name, kept = next(iter(jd.GOVERNED.items()))
    monkeypatch.setitem(jd.GOVERNED, name, replace(kept, key_col="another"))
    assert jd.lists() != before


def test_every_reader_of_meta_names_a_key() -> None:
    """The sum of the watched tables stands there: no route, export or plugin shows it all."""
    seen = 0
    for path in [
        *(ROOT / "services/api/src").rglob("*.py"),
        *(ROOT / "plugins").rglob("*.py"),
    ]:
        source = Path(path).read_text(encoding="utf-8")
        if "meta" not in source:  # without the word there is nothing to find: not parsed
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.JoinedStr):
                text = "".join(
                    str(v.value) if isinstance(v, ast.Constant) else "{}" for v in node.values
                )
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value
            else:
                continue
            for found in re.finditer(r"\b(?:FROM|JOIN) meta\b(.*)", text, re.S):
                seen += 1
                assert re.match(r"( m)? (WHERE key|ON m\.key|WHERE \{\})", found[1]) or (
                    found[1] == " WHERE "
                ), (path, text)
    assert seen > 40


def test_only_the_fixed_words_are_kept() -> None:
    assert jd.WHY == {
        "off", "failed", "unwatched", "hole", "too_slow", "broken_off", "differs", "clock", "lists",
        "went_on", "command",
    }  # fmt: skip


# -- On without a whole day on Log: what is proven since the click --------------------------------

CLICK = NOON + timedelta(minutes=5)
# of migration 134, and of 135 behind it
NEW_TABLES = (
    "external_agent_limits external_agent_wakes threads thread_messages thread_reads".split()
)
SINCE_134 = [path for number, path in discover() if number >= 134]


def take_134_away(conn: sqlite3.Connection) -> None:
    for name in ("trg_external_agent_wakes", "trg_external_agent_limit"):
        conn.execute(f"DROP TRIGGER {name}")
    for name in ("idx_events_written", "idx_events_thread_written"):
        conn.execute(f"DROP INDEX {name}")
    for name in reversed(NEW_TABLES):
        conn.execute(f"DROP TABLE {name}")


class Restarts:
    """The version of before migration 134 runs since `NOON`, Log went on at `CLICK`, and the next
    version starts on what a real stop left: its row and its stretch, or neither. Every start is a
    process of its own: it lays its own journal, on the tables of its own version."""

    def __init__(self, db: Database, mp: pytest.MonkeyPatch) -> None:
        self.db, self.clock, self.mp, self.counted = db, Clock(), mp, 0
        mp.setattr(jd, "_wall", lambda: self.clock.at)
        mp.setattr(jd, "_worked_since", lambda *_: False)  # the rows of a test have the real time
        mp.setattr(write_journal, "counts", lambda: {("t", "insert", "uncovered"): self.counted})
        self.new, self.migrated = (jd.GOVERNED, jd.WRITERS), False
        self.lists({k: g for k, g in jd.GOVERNED.items() if k not in NEW_TABLES}, "before 134")
        with db.exclusive("a test: the database of before 134") as conn:
            take_134_away(conn)
        self.start()
        self.clock.on(minutes=10)

    def lists(self, governed: dict[str, Any], writers: str) -> None:
        self.mp.setattr(jd, "GOVERNED", governed)
        self.mp.setattr(write_journal, "GOVERNED", governed)
        self.mp.setattr(jd, "WRITERS", writers)

    def click(self) -> datetime:
        return CLICK  # the audit log has it, also after a hard stop

    def start(self, click: Any = lambda: None) -> None:
        with self.db.exclusive("a start") as conn:
            write_journal._clear(conn)  # another process has another connection
            write_journal.reset_process_state()
            self.counted = 0
            found = jd.look_back(self.db.path, conn, self.clock.at)
            if not self.migrated and jd.GOVERNED is self.new[0]:
                for path in SINCE_134:
                    conn.executescript(path.read_text())
                self.migrated = True
        clock = self.clock
        self.watch = jd.Watch(self.db, found, wall=lambda: clock.at, running=lambda: clock.ran)
        self.watch.begin(click)

    def update(self) -> None:
        """The next start is of the new version. Nothing of the old one runs after this."""
        self.lists(*self.new)

    def stop(self, left: float = 5.0) -> None:
        self.watch.stop(lambda: left)

    def seen(self) -> jd.SinceLog:
        self.clock.on(minutes=1)
        return jd.since_log(self.db, CLICK)


@pytest.fixture
def runs(db: Database, monkeypatch: pytest.MonkeyPatch) -> Restarts:
    return Restarts(db, monkeypatch)


@pytest.mark.parametrize("clean", [True, False])
def test_a_new_version_knows_a_clean_stop_from_a_hard_one(runs: Restarts, clean: bool) -> None:
    """Migration 134 changes the lists. The day says "lists" after both, so that decides nothing."""
    if clean:
        runs.stop()
    runs.update()
    runs.clock.on(minutes=10)
    runs.start()
    today = jd._rows(runs.db, jd.DAY).get(DAY.isoformat())
    assert clean == (today is not None and "lists" in whys(runs.db))
    after = runs.clock.at
    assert runs.seen() == jd.SinceLog(0, 0, True, None if clean else "gap", after)


def test_a_hard_stop_on_a_day_that_was_kept_before_says_lists_too(runs: Restarts) -> None:
    runs.stop()
    runs.clock.on(seconds=10)
    runs.start()  # the same version: it joins up
    assert runs.seen().lost is None and not whys(runs.db)
    runs.update()  # and now without a stop
    runs.clock.on(seconds=10)
    runs.start()
    assert jd.why_not(runs.db, [DAY.isoformat()]) == {DAY.isoformat(): "lists"}
    assert runs.seen().lost == "gap"


@pytest.mark.parametrize("when", ["before the click", "in memory", "before the stop", "after"])
def test_one_uncovered_write_on_either_side_of_a_restart_counts(runs: Restarts, when: str) -> None:
    if when == "in memory":  # no day holds it yet
        runs.counted += 1
        assert not jd._rows(runs.db, jd.DAY) and runs.seen().uncovered == 1
        return
    runs.counted += when != "after"
    runs.stop()
    runs.update()
    runs.clock.on(minutes=1)
    runs.start()
    runs.counted += when == "after"
    assert (runs.seen().uncovered, runs.seen().lost) == (1, None)


@pytest.mark.parametrize(
    ("case", "why"),
    [
        ("ten minutes and one second", "hole"),
        ("an event during the stop", "went_on"),
        ("a write past crewhub during the stop", "gap"),
        ("no time for the sum", "gap"),
        ("clean and then hard", "gap"),
        ("hard and then clean", "gap"),
        ("hard, the same version", "gap"),
        ("a jump of the clock", "clock"),
    ],
)
def test_hours_that_can_have_lost_their_numbers_are_no_proof(
    runs: Restarts, case: str, why: str
) -> None:
    if case == "a jump of the clock":
        runs.clock.at += timedelta(minutes=2)
        runs.watch.look()
        assert runs.seen().lost == why
        return
    if case == "hard and then clean":
        runs.clock.on(seconds=10)
        runs.start()
        runs.clock.on(minutes=1)
    if case != "hard, the same version":
        runs.stop(0.0 if case == "no time for the sum" else 5.0)
        if case == "an event during the stop":
            write(runs.db)  # by the old version, once more
        runs.update()
    if case == "a write past crewhub during the stop":
        with runs.db.write() as conn:
            conn.execute("UPDATE tickets SET title = 'by hand'")
    runs.clock.on(seconds=601 if case == "ten minutes and one second" else 10)
    runs.start()
    if case == "clean and then hard":
        assert runs.seen().lost is None
        runs.clock.on(seconds=5)
        runs.start()
    assert (runs.seen().lost, runs.seen().watching) == (why, True)


@pytest.mark.parametrize(
    ("then", "hours"),
    [("not looked", 0), *product(("looked", "clean stop", "hard stop"), (0, 2))],
)
def test_a_clock_set_back_to_before_the_click_is_no_proof(
    runs: Restarts, then: str, hours: int
) -> None:
    """What was counted after the click is thrown away or gone, and the new stretch begins before
    the click: by the clock alone it seems to be watched from then on."""
    runs.counted = 1  # nobody approved this
    runs.clock.at = CLICK - timedelta(hours=1)
    runs.clock.on(seconds=30)
    if then == "looked":
        runs.watch.look()
    elif then != "not looked":
        if then == "clean stop":
            runs.stop()
        runs.clock.on(seconds=30)
        runs.start(runs.click)
    if hours:  # the clock is past the click again
        runs.clock.on(hours=hours)
        runs.watch.look()
    assert runs.seen().lost == "clock"


def test_a_clock_set_back_after_a_clean_stop_hides_no_hard_stop_after_a_new_click(
    runs: Restarts,
) -> None:
    runs.clock.on(hours=2)
    runs.stop()
    runs.clock.at = CLICK - timedelta(hours=1)  # and the owner clicks again, at `CLICK`
    runs.start()
    runs.clock.on(hours=1, minutes=1)
    runs.counted = 1  # gone with the hard stop, under the stretch of before
    runs.start(runs.click)
    assert runs.seen().lost == "clock"


@pytest.mark.parametrize("kept", [True, False])
def test_the_day_of_the_last_look_is_marked_when_it_runs_again(runs: Restarts, kept: bool) -> None:
    """25 hours back just before midnight: now is the day before, and the clock would have had the
    day after. The day in between then runs a second time, from midnight to midnight. Without a
    stretch until that midnight only the last look can tell."""
    runs.clock.on(hours=11, minutes=50)  # midnight
    if kept:
        runs.watch.look()
    else:
        runs.start()  # after a hard stop
    runs.clock.on(hours=23, minutes=59, seconds=30)
    runs.watch.look()
    runs.counted = 1  # on that day, and thrown away at the jump
    runs.clock.at -= timedelta(hours=25)
    runs.clock.on(seconds=40)
    runs.watch.look()
    for _ in range(2):
        runs.clock.on(hours=24)
        runs.watch.look()
    twice = (DAY + timedelta(days=1)).isoformat()
    assert jd.why_not(runs.db, [twice]) == {twice: "clock"}


def test_a_click_between_a_jump_ahead_and_one_back_is_no_proof(runs: Restarts) -> None:
    """Both within one look: now, and the time it would have been, lie before the click."""
    click = runs.clock.at + timedelta(minutes=30)
    said: list[datetime | None] = [None]
    runs.start(lambda: said[0])
    said[0] = click
    runs.counted = 1  # after the click, and thrown away at the jump
    runs.clock.at -= timedelta(minutes=2)
    runs.clock.on(seconds=40)
    runs.watch.look()
    runs.clock.on(hours=1)
    runs.watch.look()
    assert jd.since_log(runs.db, click).lost == "clock"


def test_a_start_in_the_second_of_the_click_is_no_proof(runs: Restarts) -> None:
    runs.counted = 1  # after the click, and gone with the hard stop
    runs.clock.at = CLICK
    runs.start(runs.click)
    assert runs.seen().lost == "clock"


def test_a_clock_set_back_over_midnight_hides_no_hard_stop(runs: Restarts) -> None:
    """The stretch until midnight is kept, so it lies over the start that comes "before" it."""
    runs.clock.at = datetime(2026, 12, 28, 0, 0, 10, tzinfo=UTC)
    runs.clock.ran = (runs.clock.at - NOON).total_seconds()
    runs.watch.look()
    runs.counted = 1  # gone with the hard stop
    runs.clock.at -= timedelta(hours=1)
    runs.start(runs.click)
    assert runs.seen().lost == "clock"


def test_a_click_that_cannot_be_read_at_the_start_proves_nothing(runs: Restarts) -> None:
    runs.start(Mock(side_effect=ValueError("no moment")))
    assert not runs.seen().watching


@pytest.mark.parametrize("ends", [True, False])
def test_a_command_before_the_first_kept_day_counts(runs: Restarts, ends: bool) -> None:
    """A new installation: the first start is done and the roles are on Log, but no day is over."""
    with write_journal_tx(runs.db) as tx:
        jd._store(tx, jd.SEEDED, {}, runs.clock.at)
    assert jd.SEEDED == ADOPTED_KEY and not jd._rows(runs.db, jd.DAY)
    jd.command_begins(runs.db)
    runs.counted = 1
    if ends:
        jd.command_ends(runs.db)
        runs.counted = 0  # it was another process
    seen = runs.seen()
    assert (seen.uncovered, seen.lost) == (1, None if ends else "command")


class Built(Exception):  # noqa: N818 - no error
    """The start came as far as the state of the server."""


class RealStart:
    """A database file of before migration 134, stopped by that version, and then whole starts of
    this one along `serve._start`, up to where the server would serve."""

    def __init__(self, folder: Path, mp: pytest.MonkeyPatch, copy: str, clean: bool) -> None:
        folder.mkdir(mode=0o700)
        self.settings = Settings(
            state_dir=folder,
            db_path=folder / "crewhub.db",
            plugins_dir=folder / "none",
            migration_copy=copy,
        )
        self.mp, self.states = mp, []
        clock = Clock(jd._wall() - timedelta(minutes=5))
        self.click = clock.at + timedelta(minutes=1)
        new = jd.GOVERNED
        with mp.context() as before:
            old = {k: g for k, g in new.items() if k not in NEW_TABLES}
            before.setattr(jd, "GOVERNED", old)
            before.setattr(write_journal, "GOVERNED", old)
            before.setattr(jd, "WRITERS", "before 134")
            with closing(sqlite3.connect(self.settings.db_path, isolation_level=None)) as conn:
                settled_template().backup(conn)
                conn.execute("PRAGMA journal_mode = WAL")
                take_134_away(conn)
                conn.execute("PRAGMA user_version = 133")
            write_journal.reset_process_state()
            db = Database(self.settings.db_path)
            watch = jd.Watch(db, jd.Found(), wall=lambda: clock.at, running=lambda: clock.ran)
            watch.begin()
            clock.on(minutes=4)
            if clean:
                watch.stop(lambda: 5.0)
            db.close()
        build = main.build_state

        def built(*args: Any, **more: Any) -> None:
            self.states.append(build(*args, **more))
            raise Built

        async def until_built(server: Any) -> None:
            ask = AsyncMock(return_value={"type": "lifespan.startup"})
            await server.config.app()({"type": "lifespan"}, ask, AsyncMock())

        mp.setattr(main, "build_state", built)
        mp.setattr(main, "Settings", lambda: self.settings)
        mp.setattr(serve, "bind_unix", Mock())
        mp.setattr(serve, "bind_tcp", Mock())
        mp.setattr(serve, "serve", lambda server, *_: asyncio.run(until_built(server)))

    def start(self) -> None:
        write_journal.reset_process_state()  # another process
        serve._start(self.settings, [], [])

    def seen(self) -> jd.SinceLog:
        with pytest.raises(Built):
            self.start()
        db = self.states[-1].db
        assert db.pragma("user_version") == len(discover())
        found = jd.since_log(db, self.click)
        db.close()
        return found


@pytest.mark.parametrize("copy", ["on", "off"])
@pytest.mark.parametrize("clean", [True, False])
def test_a_real_start_compares_before_it_migrates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copy: str, clean: bool
) -> None:
    found = RealStart(tmp_path / "state", monkeypatch, copy, clean).seen()
    assert (found.uncovered, found.watching, found.lost) == (0, True, None if clean else "gap")


def test_a_real_start_reads_when_the_roles_went_on_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = RealStart(tmp_path / "state", monkeypatch, "on", clean=False)
    ahead = jd._wall() + timedelta(days=2)
    monkeypatch.setattr(role_count_days, "on_log_since", lambda _: ahead)
    with pytest.raises(Built):
        real.start()
    db = real.states[-1].db
    assert whys(db, ahead.date()) == ["clock"]
    db.close()


@pytest.mark.parametrize(
    ("dies", "lost"), [("before the migration", None), ("after the migration", "gap")]
)
def test_a_start_after_one_that_failed_looks_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dies: str, lost: str | None
) -> None:
    """Nothing of an earlier start is used: after its migration the sum fits no more."""
    real = RealStart(tmp_path / "state", monkeypatch, "on", clean=True)
    with monkeypatch.context() as mp:
        if dies == "before the migration":
            mp.setattr(backup_gate, "make", Mock(side_effect=OSError("no room")))
        else:
            mp.setattr(serve, "bind_unix", Mock(side_effect=serve.SocketPathError("no")))
        with pytest.raises(SystemExit):
            real.start()
    assert real.seen().lost == lost


@pytest.mark.parametrize("why", ["went_on", "hole"])
def test_what_happens_while_the_copy_is_made_is_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    real = RealStart(tmp_path / "state", monkeypatch, "on", clean=True)

    def meanwhile(_: Path) -> Mock:  # after the migration, before the state is built
        if why == "hole":  # the copy took so long
            late = jd._wall() + jd.HOLE
            monkeypatch.setattr(jd, "_wall", lambda: late)
        else:
            with closing(sqlite3.connect(real.settings.db_path, isolation_level=None)) as conn:
                conn.execute(
                    "INSERT INTO events (ts, type, actor_id, payload) VALUES ('t', 'x', 'y', '{}')"
                )
        return Mock()

    monkeypatch.setattr(serve, "bind_unix", meanwhile)
    with pytest.raises(Built):
        real.start()
    db = real.states[-1].db
    assert why in whys(db, jd._wall().date()) and jd.since_log(db, real.click).lost is not None
    db.close()


@pytest.mark.parametrize("copy", ["on", "off"])
def test_a_look_that_fails_holds_back_no_start_and_proves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copy: str
) -> None:
    real = RealStart(tmp_path / "state", monkeypatch, copy, clean=True)
    monkeypatch.setattr(jd, "_look_back", Mock(side_effect=sqlite3.OperationalError("locked")))
    assert real.seen().lost == "gap" and jd._look_back.call_count == 1
