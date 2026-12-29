"""CL-853: what the project roles answer on Log is kept per day, and only a day with proof counts. The clock is set by hand and the worker takes its steps by hand."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, get_args

import pytest
from fastapi.testclient import TestClient

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import caller, role_counts
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.role_counts import Mark, RoleCounts
from crewhub_loops.contracts.lanes import LaneObservations, ObservedSession
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import deliveries, lanes, project_access, role_asks, role_count_days
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from test_automations import ADMIN, app, as_, client  # noqa: F401
from test_role_asks import ids, switch

REAL_OPEN = RoleCounts._open  # conftest gives every test one in memory
MONDAY = datetime(2026, 3, 2, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[3]


class Clock:
    def __init__(self) -> None:
        self.now = MONDAY

    def __call__(self) -> datetime:
        return self.now


class World:
    """A counter without its thread: `step` is what the thread does."""

    def __init__(self, db: Database, path: Path = Path("role-counts.db")) -> None:
        self.db, self.path, self.clock, self.last = db, path, Clock(), Mark()
        self.at = ids(db)["alpha"]
        self.counts = self._made(None)

    def _made(self, conn: sqlite3.Connection | None) -> RoleCounts:
        counts = RoleCounts(self.path, self.db, self.counts_mark(), wall=self.clock)
        counts._conn = conn or counts._open()
        role_counts._of[self.db] = counts
        counts._step()  # the first round of the worker
        return counts

    def counts_mark(self) -> Mark:
        with self.db.exclusive("a test: the start of a server") as conn:
            return role_counts.last_event(conn)

    def restart(self, away: timedelta = timedelta(seconds=20), clean: bool = True) -> None:
        conn = self.counts._conn
        if clean:
            with self.counts._lock:
                self.counts._roll()
                self.counts._queue.append(role_counts._End(self.counts._now, self.clock()))
            self.counts._step()
        self.clock.now += away
        self.counts = self._made(conn)

    def event(self) -> None:
        with write_tx(self.db) as tx:
            tx.emit("feature.updated", actor_id=asked.OWNER, payload={"key": "x", "revision": 1})

    def days(self, *questions: int) -> None:
        """One whole day for each number: so many questions of an agent, and one event."""
        for n in questions:
            if n:
                self.counts.put([role_counts.row_of(answer(project_id=self.at))] * n)
            self.event()
            self.counts._step()
            self.clock.now += timedelta(days=1)
            self.counts._step()

    def rows(self) -> list[sqlite3.Row]:
        assert self.counts._conn is not None
        return role_counts.read_from(self.counts._conn, "2000-01-01").counts

    def judged(self, journal: str | None = None, **more: Any) -> role_count_days.Judged:
        assert self.counts._conn is not None
        kept = role_counts.read_from(self.counts._conn, "2000-01-01")
        since = MONDAY - timedelta(hours=1)
        return role_count_days.judge(
            kept, lambda names: dict.fromkeys(names, journal), since, self.clock().date(), **more
        )


def answer(**more: Any) -> role_asks.Answer:
    fields = {
        "action": "ticket.create",
        "project_id": "p",
        "kind": "agent",
        "allowed": True,
        "why": "role",
        "actor_id": "worker",
    }
    return role_asks.Answer(**{**fields, **more})


@pytest.fixture
def world() -> Iterator[World]:
    with closing(asked.world()) as db:
        asked.project(db)
        switch(db, '"log"')
        made = World(db)
        yield made
        made.counts._close()


def ask(tx: Tx, at: str, action: str = "ticket.create", who: str = "worker") -> None:
    role_asks.ask(tx, who, action, at)


# -- no count lost, none faked -----------------------------------------------------------------------


def test_only_what_was_saved_counts_and_the_same_question_once(world: World) -> None:
    with write_tx(world.db) as tx:
        ask(tx, world.at)
        ask(tx, world.at)
        with pytest.raises(KeyError), tx.savepoint():
            ask(tx, world.at, "ticket.assign")
            raise KeyError
        world.counts._step()
        assert world.rows() == []  # not before it is saved
    with pytest.raises(KeyError), write_tx(world.db) as tx:
        ask(tx, world.at, "ticket.link")
        raise KeyError
    world.counts._step()
    (row,) = world.rows()
    assert (row["project"], row["action"], row["n"]) == (world.at, "ticket.create", 1)


def test_a_lane_signal_and_a_note_on_a_delivery_are_no_question(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent makes thousands of these a day. They leave events; only questions are counted."""
    made = create_ticket(world.db, None, actor_id=asked.OWNER, project="alpha", title="one")
    ticket = str(made["id"])
    monkeypatch.setattr(lanes, "_last_updated", {})
    with world.db.write() as conn:
        conn.execute("UPDATE global_features SET value = '\"observe\"' WHERE key = 'lane_wakes'")
    with write_tx(world.db) as tx:
        seq = tx.emit("ticket.updated", actor_id=asked.OWNER, ticket_id=ticket)
        assert tx.add_delivery(seq, "ops-lead", ticket, "assigned")
    world.counts._step()
    before, start = [tuple(r) for r in world.rows()], world.counts_mark().seq
    seen = LaneObservations(
        host="here", sweep_at="2026-03-02T00:00:00Z", sweep_ms=5, lanes=[],  # type: ignore[arg-type]
        sessions=[ObservedSession(session="s", ok=False, error="list_failed")],
    )  # fmt: skip
    lanes.ingest(world.db, None, "worker", seen, owner_user_id=asked.OWNER)
    assert deliveries.claim(world.db, None, public_url="http://x", actor_id="worker")
    left = world.db.query("SELECT type FROM events WHERE seq > ? AND actor_id = 'worker'", (start,))
    assert {"lane-watch.updated", "delivery.updated"} <= {row["type"] for row in left}
    world.counts._step()
    assert [tuple(r) for r in world.rows()] == before
    with write_tx(world.db) as tx:
        ask(tx, world.at)
    world.counts._step()
    assert [tuple(r) for r in world.rows()] != before  # the counter was listening


def test_on_on_a_refusal_counts_once_and_another_rollback_does_not(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    with pytest.raises(ApiError), write_tx(world.db) as tx:
        ask(tx, world.at, who=asked.OWNER)  # a yes, taken back with the rest
        ask(tx, world.at)
    world.counts._step()
    (row,) = world.rows()
    assert (row["answer"], row["account"], row["n"]) == ("no", "worker", 1)


def test_a_name_stands_only_with_a_no_a_fault_a_tie_or_a_case_apart(world: World) -> None:
    named = [
        answer(allowed=False, why="no role", roles=("viewer",), almost="left"),
        answer(allowed=False, why="fault"),
        answer(why="tie", tie="assignee"),
        answer(apart="ready set"),
    ]
    world.counts.put([role_counts.row_of(a) for a in [*named, answer(), answer(why="confirmed")]])
    world.counts._step()
    assert sorted(
        (r["account"], r["why"], r["tie"], r["apart"], r["almost"]) for r in world.rows()
    ) == [
        ("", "confirmed", "", "", ""),
        ("", "role", "", "", ""),
        ("worker", "fault", "", "", ""),
        ("worker", "no role", "", "", "left"),
        ("worker", "role", "", "ready set", ""),
        ("worker", "tie", "assignee", "", ""),
    ]


@pytest.mark.parametrize("fault", ["file", "queue", "worker", "itself"])
def test_a_counter_that_fails_changes_no_write_and_costs_the_day(
    world: World, fault: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = world.counts._conn
    assert conn is not None
    if fault == "file":
        conn.execute(
            "CREATE TEMP TRIGGER no BEFORE INSERT ON main.role_counts BEGIN SELECT RAISE(ABORT, 'no'); END"
        )
    elif fault == "queue":
        monkeypatch.setattr(role_counts, "QUEUE_MAX", 0)
    elif fault == "worker":
        world.counts._closed = True
    else:
        monkeypatch.setattr(role_counts, "row_of", lambda _: 1 / 0)
    with write_tx(world.db) as tx:
        ask(tx, world.at)
        tx.emit("feature.updated", actor_id=asked.OWNER, payload={"key": "x", "revision": 7})
    assert (
        world.db.query_one("SELECT count(*) AS n FROM events WHERE payload LIKE '%:7%'")["n"] == 1
    )  # type: ignore[index]
    world.counts._step()
    monkeypatch.undo()
    world.days(0)
    day = world.judged().days[1]
    assert (day.state, day.why) == (
        "broken",
        {"file": "write", "itself": "lost"}.get(fault, "queue"),
    )


def test_a_full_file_stops_counting_and_keeps_the_old_days(world: World) -> None:
    world.days(150)
    conn = world.counts._conn
    assert conn is not None
    assert (
        conn.execute("PRAGMA max_page_count").fetchone()[0]
        * conn.execute("PRAGMA page_size").fetchone()[0]
        == 16 * 1024 * 1024
    )
    before = [tuple(r) for r in world.rows()]
    conn.execute(f"PRAGMA max_page_count = {conn.execute('PRAGMA page_count').fetchone()[0]}")
    world.counts.put(
        [role_counts.row_of(answer(allowed=False, actor_id=f"{n}" * 500)) for n in range(60)]
    )
    world.counts._step()
    assert [tuple(r) for r in world.rows()] == before
    assert world.counts.state()["why"] == "full"


# -- when a day counts -------------------------------------------------------------------------------


def test_a_day_counts_from_150_questions_of_agents_and_a_quieter_one_is_skipped(
    world: World,
) -> None:
    world.days(150)
    people = [
        answer(kind="admin"),
        answer(kind="member"),
        answer(why="confirmed", kind="admin_key"),
        answer(apart="new wait"),
        answer(allowed=False, why="fault"),
    ]
    world.counts.put([role_counts.row_of(a) for a in people] * 100)
    world.days(149, 0, 151)
    found = world.judged()
    assert [d.state for d in found.days[1:5]] == ["counts", "quiet", "quiet", "counts"]
    assert (found.good, found.days[3].questions) == (1, 149)
    world.days(*[149] * 20)
    assert world.judged().good == 1  # the day of 21 days ago
    world.days(149)
    assert world.judged().good == 0


def test_a_day_that_is_not_whole_breaks_the_row_and_says_why(world: World) -> None:
    world.days(150)
    role_counts.gap("switch")
    world.days(150, 150)
    found = world.judged()
    assert found.good == 1
    assert [(d.state, d.why) for d in found.days[1:4]] == [
        ("counts", None),
        ("broken", "switch"),
        ("counts", None),
    ]
    assert world.judged(journal="hole").days[1].why == "journal_hole"
    assert world.judged(broken_now="queue").good == 0  # today is broken already


def test_an_ordinary_restart_keeps_the_day_and_a_hard_stop_does_not(world: World) -> None:
    world.counts.put([role_counts.row_of(answer())] * 150)
    world.event()
    world.restart()
    world.days(150)
    assert world.judged().days[1].questions == 300 and world.judged().good == 1
    world.clock.now = MONDAY + timedelta(days=1, hours=23, minutes=59, seconds=50)
    world.counts.put([role_counts.row_of(answer())] * 150)
    world.restart()  # over midnight
    world.days(150)
    assert [d.state for d in world.judged().days[1:4]] == ["counts"] * 3
    world.counts.put([role_counts.row_of(answer())] * 150)
    world.event()
    world.restart(clean=False)
    world.days(150)
    assert [(d.state, d.why) for d in world.judged().days[1:2]] == [("broken", "not_running")]
    assert world.judged().good == 0


def test_a_run_without_the_counter_leaves_no_whole_day(world: World) -> None:
    """Two clean ends with a write between them that this counter did not see."""
    world.counts.put([role_counts.row_of(answer())] * 150)
    world.restart()
    with write_tx(world.db) as tx:
        tx.emit("feature.updated", actor_id=asked.OWNER, payload={"key": "x", "revision": 1})
    world.restart(clean=False)
    world.days(150)
    assert world.judged().days[1].why == "not_running"


class Rounds:
    """Stands in for the event that ends the worker: between two rounds it does the next thing."""

    def __init__(self, *things: Any) -> None:
        self.things = list(things)

    def is_set(self) -> bool:
        return not self.things

    def wait(self, _: float) -> None:
        self.things.pop(0)()


def test_a_fault_at_midnight_costs_that_day_and_the_worker_goes_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    counts, real = world.counts, world.counts._event
    old = MONDAY - timedelta(days=95)
    name = role_counts.row_of(answer(allowed=False, why="no role", actor_id="old-name"))
    left: list[int] = []

    def locked(seq: int | None = None) -> Mark:
        monkeypatch.setattr(counts, "_event", real)
        raise sqlite3.OperationalError("database is locked")

    def a_day(fails: bool = False) -> None:
        counts.put([role_counts.row_of(answer(project_id=world.at))] * 150)
        world.event()
        if fails:
            monkeypatch.setattr(counts, "_event", locked)
            counts._keep(old, [name])  # too old already: the next cleaning takes it
        world.clock.now += timedelta(days=1)

    def look() -> None:
        left.append(sum(r["account"] == "old-name" for r in world.rows()))

    monkeypatch.setattr(counts, "_close", lambda: None)  # the file in memory stays to be read
    counts._leave = Rounds(  # type: ignore[assignment]
        lambda: a_day(fails=True), a_day, a_day, lambda: None, look
    )
    counts._run()
    assert left == [0]
    assert [d.why for d in world.judged().days[1:4]] == [None, None, "not_running"]
    assert world.judged().good == 1


@pytest.mark.parametrize("event", [False, True])
@pytest.mark.parametrize(
    ("end", "new_process"),
    [
        ("mark at midnight", False),
        ("row at midnight", False),
        ("mark at midnight", True),
        ("row at midnight", True),
        ("mark at a stop", True),
        ("row at a stop", True),
        ("killed", True),
        ("no row", True),
    ],
)
def test_a_stretch_without_its_closing_row_breaks_its_day(
    world: World, end: str, new_process: bool, event: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clean restart, a few questions, and then an end that leaves no closing row. An event after
    the restart or none, and the same process goes on or a new one starts: never a good day."""

    def full(*_: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    world.counts.put([role_counts.row_of(answer(project_id=world.at))] * 150)
    world.event()
    with monkeypatch.context() as mp:
        if end == "no row":  # the next run cannot write the file from its start to its end
            made = world._made
            mp.setattr(
                world,
                "_made",
                lambda conn: mp.setattr(RoleCounts, "_end_stretch", full) or made(conn),
            )
        world.restart()
        world.counts.put([role_counts.row_of(answer(project_id=world.at))] * 5)
        if event:
            world.event()
        world.counts._step()
        # so short that only the rows can tell; a run without any leaves nothing but its time
        world.clock.now += timedelta(minutes=11 if end == "no row" else 5)
        if "midnight" in end:
            world.clock.now = MONDAY + timedelta(days=1)
        if end != "killed":
            mp.setattr(world.counts, "_event" if "mark" in end else "_end_stretch", full)
            if "midnight" not in end:
                world.counts._queue.append(role_counts._End(world.counts._now, world.clock()))
            world.counts._step()
    if new_process:
        world.restart(clean=False)
    world.clock.now = max(world.clock.now, MONDAY + timedelta(days=1))
    world.days(150, 150)
    days = world.judged().days
    assert (days[3].state, days[1].state) == ("broken", "counts")
    # after a midnight that failed, the same process has a good day; a killed one has not
    assert days[2].state == ("broken" if new_process and "midnight" in end else "counts")


def test_a_kill_soon_after_midnight_costs_the_new_day(world: World) -> None:
    """The day before ended well. What was asked since then left no event."""
    world.days(150)
    world.counts.put([role_counts.row_of(answer(project_id=world.at))] * 5)
    world.clock.now += timedelta(minutes=5)
    world.restart(clean=False)
    world.days(150)
    world.clock.now = MONDAY + timedelta(days=2)
    world.counts._step()
    assert [d.state for d in world.judged().days[1:3]] == ["broken", "counts"]


def test_a_start_that_cannot_look_waits_and_cleans_all_the_same(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Until it knows that no older copy was put back, it closes no day. What is too old goes."""
    world.days(150)
    world.counts._keep(MONDAY - timedelta(days=95), [role_counts.row_of(answer(actor_id="x"))])
    counts = RoleCounts(world.path, world.db, world.counts_mark(), wall=world.clock)
    counts._conn, world.counts = world.counts._conn, counts
    real = counts._event
    monkeypatch.setattr(counts, "_event", lambda *_: 1 / 0)
    counts.put([role_counts.row_of(answer(project_id=world.at))] * 150)
    counts._step()
    assert [r["day"] for r in world.rows()] == ["2026-03-02"]
    monkeypatch.setattr(counts, "_event", real)
    counts._step()
    assert [r["day"] for r in world.rows()] == ["2026-03-02", "2026-03-03"]


@pytest.mark.parametrize("later", [timedelta(minutes=5), timedelta(days=1)])
def test_after_an_older_copy_is_put_back_no_day_before_it_counts(
    world: World, later: timedelta
) -> None:
    world.days(150, 150)
    copy = sqlite3.connect(":memory:")
    with world.db.exclusive("a test: a copy of the folder") as conn:
        conn.backup(copy)
    world.event()
    assert world.judged().good == 1
    with world.db.exclusive("a test: the copy is put back") as conn:
        world.counts._lock.acquire()
        world.counts._queue.append(role_counts._End(world.counts._now, world.clock()))
        world.counts._lock.release()
        world.counts._step()  # its clean stop still saw the event that is gone now
        copy.backup(conn)
    copy.close()
    world.restart(away=later, clean=False)
    assert world.judged().good == 0
    assert {
        d.why for d in world.judged().days if d.name <= "2026-03-03" and d.state == "broken"
    } == {"older_copy"}
    world.days(0, 150)
    assert world.judged().good == 1  # the count starts again


def test_a_write_refused_because_the_switch_was_unreadable_breaks_the_day(world: World) -> None:
    def ask_as(who: Principal) -> None:
        token = caller.current.set(who)
        try:
            with write_tx(world.db) as tx:
                ask(tx, world.at, who=who.id)
        finally:
            caller.current.reset(token)

    whys = []
    for who, refused in (
        (Principal("worker", "agent", "", "key"), True),
        (Principal(asked.OWNER, "user", "", "session", role="admin"), False),
    ):
        switch(world.db, '"nonsense"')
        if refused:
            with pytest.raises(project_access.SwitchUnreadableError):
                ask_as(who)
        else:
            ask_as(who)  # an admin goes on, without the roles being asked
        switch(world.db, '"log"')
        world.days(150)
        whys.append(world.judged().days[1].why)
    assert whys == ["switch", "switch"]


def test_the_days_begin_at_the_owners_own_click(world: World) -> None:
    def click(value: object, revision: int) -> None:
        with write_tx(world.db) as tx:
            from crewhub_loops.domain import audit

            tx.execute(
                "UPDATE global_features SET revision = ? WHERE key = 'roles_enforced'", (revision,)
            )
            audit.record(
                tx,
                actor_id=asked.OWNER,
                action=audit.GLOBAL_FEATURE_SET,
                target_id="roles_enforced",
                outcome="set",
                evidence={"revision": revision, "value": value},
            )

    assert role_count_days.on_log_since(world.db) is None  # written by hand
    click("log", 1)
    first = role_count_days.on_log_since(world.db)
    assert first is not None
    with write_tx(world.db) as tx:  # somebody writes the same value once more, without the click
        tx.execute("UPDATE global_features SET revision = 9 WHERE key = 'roles_enforced'")
    assert role_count_days.on_log_since(world.db) is None
    click(False, 2)
    click("log", 3)
    click(True, 4)
    assert (role_count_days.on_log_since(world.db) or MONDAY) >= first
    switch(world.db, "false")
    assert role_count_days.on_log_since(world.db) is None
    world.days(150)
    kept = role_counts.read_from(world.counts._conn, "2000-01-01")  # type: ignore[arg-type]
    same_day = role_count_days.judge(
        kept, lambda names: dict.fromkeys(names), MONDAY, world.clock().date()
    )
    assert (same_day.good, same_day.days[1].state) == (0, "before")


# -- names: how long, and who sees them ----------------------------------------------------------------


def test_after_90_days_a_name_is_gone_from_the_bytes_of_the_file(tmp_path: Path) -> None:
    with closing(asked.world()) as db:
        today = date(2026, 6, 30)
        noon = datetime(2026, 6, 30, 12, tzinfo=UTC)
        counts = RoleCounts(tmp_path / "role-counts.db", db, Mark(), wall=lambda: noon)
        conn = counts._conn = REAL_OPEN(counts)
        for name, back in (("old-name-", 91), ("young-name-", 89)):
            rows = [
                role_counts.row_of(answer(allowed=False, why="no role", actor_id=f"{name}{n}"))
                for n in range(300)
            ]
            counts._keep(today - timedelta(days=back), rows)

        def bytes_of() -> bytes:
            return b"".join(p.read_bytes() for p in tmp_path.iterdir())

        assert b"old-name-" in bytes_of()
        counts._step()  # the first round of a start
        assert b"old-name-" not in bytes_of() and b"young-name-" in bytes_of()
        assert (tmp_path / "role-counts.db").stat().st_mode & 0o777 == 0o600
        conn.close()


def test_the_main_database_under_another_name_is_never_used(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = tmp_path / "crewhub.db"
    main.write_bytes(b"")
    (tmp_path / "role-counts.db").hardlink_to(main)
    monkeypatch.setattr(RoleCounts, "_open", REAL_OPEN)
    with closing(asked.world()) as db:
        monkeypatch.setattr(db, "path", str(main))
        counts = RoleCounts(tmp_path / "role-counts.db", db, Mark())
        counts.start()
        assert (counts.state()["counting"], main.read_bytes()) == (False, b"")
        counts.stop()
    assert "the counts of the roles are off" in caplog.text


def test_no_log_line_holds_a_name_from_the_counts(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    conn = world.counts._conn
    assert conn is not None
    world.counts.put([role_counts.row_of(answer(allowed=False, actor_id="secret-name"))])
    conn.execute("DROP TABLE role_counts")
    world.counts._step()
    world.counts._clean()
    assert caplog.records and "secret-name" not in caplog.text


def test_only_a_human_admin_reads_the_counts(client: TestClient) -> None:  # noqa: F811
    as_(client, ADMIN)
    found = client.get("/api/permissions/role-counts")
    assert found.status_code == 200
    assert (
        found.json()["good"],
        found.json()["needed"],
        found.json()["enough"],
        len(found.json()["days"]),
    ) == (0, 1, 150, 22)
    as_(client, Principal("worker", "agent", "", "key", agent_role="lead", operator=True))
    assert client.get("/api/permissions/role-counts").status_code == 403


def test_the_page_names_every_role_and_action_that_was_not_seen(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [
        answer(project_id=world.at, roles=("contributor",)),
        answer(project_id=world.at, allowed=False, why="no role", action="ticket.assign"),
    ]
    world.counts.put([role_counts.row_of(a) for a in rows])
    world.days(150)
    kept = role_counts.read_from(world.counts._conn, "2000-01-01")  # type: ignore[arg-type]
    monkeypatch.setattr(role_counts, "read_counts", lambda *_, **__: kept)
    monkeypatch.setattr(role_count_days, "on_log_since", lambda _: MONDAY - timedelta(days=1))
    monkeypatch.setattr(
        role_count_days.journal_days, "why_not", lambda _, names: dict.fromkeys(names)
    )
    now = {"counting": True, "why": None}  # this counter has no thread
    shown: dict[str, Any] = role_count_days.shown(world.db, world.path, world.clock().date(), now)
    assert (
        shown["good"] == 1
        and "contributor" not in shown["rolesNotSeen"]
        and "planner" in shown["rolesNotSeen"]
    )
    names = {role_asks.catalogue.action(a).name for a in ("ticket.create", "ticket.assign")}
    assert len(shown["actionsNotSeen"]) > 20 and names.isdisjoint(shown["actionsNotSeen"])
    (refused,) = shown["refused"]
    assert (refused["account"], refused["project"], refused["times"]) == ("worker", "Alpha", 1)


def test_the_days_are_judged_the_same_from_the_sums(world: World) -> None:
    more = [
        answer(project_id="q", allowed=False, why="no role"),
        answer(project_id="s", allowed=False, why="no role"),
        answer(project_id="r", why="tie", tie="assignee"),
        answer(project_id="r", allowed=False, why="fault"),
        answer(project_id="r", apart="ready set"),
        answer(project_id="r", kind="admin"),
    ]
    for _ in range(3):
        world.counts.put([role_counts.row_of(a) for a in more] * 2)
        world.days(149)
    whole = world.judged()
    conn = world.counts._conn
    assert conn is not None
    kept = role_counts.read_from(conn, "2000-01-01", sums=True)
    since = MONDAY - timedelta(hours=1)
    sums = role_count_days.judge(kept, dict.fromkeys, since, world.clock().date())
    assert sums == whole and (whole.good, whole.days[1].tied, whole.days[1].faults) == (1, 2, 2)
    assert len(kept.counts) < len(world.rows())


def test_the_counter_says_nothing_of_itself_before_it_looked_for_an_older_copy(
    world: World,
) -> None:
    counts = RoleCounts(world.path, world.db, world.counts_mark(), wall=world.clock)
    assert counts.live() is None
    counts._conn = world.counts._conn
    counts._step()
    assert counts.live() == counts.state()


def test_the_thread_counts_and_leaves_its_row_at_a_clean_stop(world: World) -> None:
    counts = RoleCounts(world.path, world.db, world.counts_mark())
    counts.start()
    assert counts.state() == {"counting": True, "why": None}
    with write_tx(world.db) as tx:
        ask(tx, world.at)
    taken: list[role_counts.Kept] = []
    close = counts._close
    counts._close = lambda: (
        taken.append(role_counts.read_from(counts._conn, "2000-01-01")),
        close(),
    )[1]  # type: ignore[method-assign, func-returns-value, arg-type]
    counts.stop()
    assert counts._thread is not None and not counts._thread.is_alive()
    (row,) = taken[0].stretches
    assert (row["asked"], row["kept"], row["why"], len(taken[0].counts)) == (1, 1, "", 1)


def test_every_case_apart_and_every_reason_has_its_sentence_on_the_page() -> None:
    text = (ROOT / "apps/web/src/i18n/en/roleCounts.ts").read_text(encoding="utf-8")
    from crewhub_loops.domain import journal_days, ties

    keys = [f"apart.{a.replace(': ', '_').replace(' ', '_')}" for a in get_args(role_asks.Apart)]
    keys += [f"why.{w}" for w in [*role_counts.WHY, "not_running"]] + [
        f"tie.{t.name}" for t in ties.TIES
    ]
    assert [k for k in keys if f'"roleCounts.{k}"' not in text] == []
    watched = (ROOT / "apps/web/src/i18n/en/watchdog.ts").read_text(encoding="utf-8")
    whys = [*journal_days.WHY, "unreadable", "no_proof"]
    assert [w for w in whys if f'"watchdog.days.why.{w}"' not in watched] == []


def test_the_words_before_off_name_the_number_that_a_day_needs() -> None:
    """The question before Off and the guide write it out: whoever changes it changes them too."""
    said = f"a day counts only when agents asked crewhub at least {role_count_days.ENOUGH} times."
    for page in ("apps/web/src/i18n/en/rolesOff.ts", "docs/permissions.md"):
        assert said in " ".join((ROOT / page).read_text(encoding="utf-8").split()), page
