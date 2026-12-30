"""CL-925: a recipient that is in the way is held, and nothing for it is lost. On 21/12 eight comments were given up after three tries in ten
minutes and nobody heard of it. The real app in memory (one for the module), the real watcher and the real `deliver next`; the clock, the
lanes, the boxes and the typing are fakes."""

import argparse
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4

import crewhub as cli
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from conftest import record_in_memory_for_module_app
from crewhub_loops import timeutil
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.main import create_app
from crewhub_loops.api.routers import deliveries as router
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import deliveries, dm, late_deliveries, projects, watchdog
from crewhub_loops.domain.coordinator import coordinator_id
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

ROOT = Path(__file__).resolve().parents[3]
loader = SourceFileLoader("postman_watch_waits", str(ROOT / "scripts" / "postman-watch"))
spec = spec_from_loader(loader.name, loader)
assert spec is not None
watch = module_from_spec(spec)
loader.exec_module(watch)

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
POSTMAN = Principal(
    id="postman", kind="agent", display_name="postman", via="key", agent_role="router"
)
START = datetime(2026, 12, 21, 17, 11, tzinfo=UTC)
LEAD, OTHER = "press-lead", "loop-lead"


def call(client: TestClient, who: Principal, method: str, path: str, body: Any = None) -> Any:
    client.app.dependency_overrides[current_principal] = lambda: who  # type: ignore[attr-defined]
    got = client.request(method, path, json=body)
    if got.status_code >= 400:
        error = got.json()["error"]
        raise cli.CliError(f"{error['code']}: {error['message']}", 1, None, got.status_code)
    return got.json() if got.content else None


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    tmp = tmp_path_factory.mktemp("busy")
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "u",
        config_dir=ROOT / "config",
        watchdog_mode="off",
    )
    with (
        record_in_memory_for_module_app(),
        TestClient(
            create_app(settings),
            base_url="http://localhost",
            headers={"origin": settings.public_url},
        ) as c,
    ):
        # the tickets are made once, and the first use of the routes is no test's time either
        keys = {}
        for lead in (LEAD, OTHER):
            body = {"project": "acme-press", "title": "T", "assigneeId": lead}
            keys[lead] = call(c, OWNER, "POST", "/api/tickets", body)["ticket"]["key"]
            call(c, OWNER, "POST", f"/api/tickets/{keys[lead]}/comments", {"bodyMarkdown": "W."})
        body = {"bodyMarkdown": "Hello.", "clientId": "first"}
        call(c, OWNER, "POST", f"/api/dm/threads/{LEAD}/messages", body)
        call(c, POSTMAN, "POST", "/api/deliveries/claim")
        c.app.state.keys = keys  # type: ignore[attr-defined]
        call(c, POSTMAN, "GET", "/api/notifications?kinds=all")
        yield c


class World:
    """One host: a clock, the lanes herdr knows, what stands in each box, and what was typed."""

    def __init__(self, client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp: Path) -> None:
        self.client, self.db = client, client.app.state.chl.db  # type: ignore[attr-defined]
        self.now = START
        self.box: dict[str, str] = {}  # agent -> the state of its box; absent: empty
        self.status: dict[str, str | None] = {}  # absent: idle; None: herdr does not know the lane
        self.herdr_takes = 0.0  # seconds per answer
        self.slow = False  # a line that was just typed stands in the box for 3 seconds
        self.obeys = True  # the postman lane runs `deliver next` when it is woken
        self.then: str | None = None  # its status once our line has left the box
        self.shown: dict[str, datetime] = {}
        self.woken = 0  # how often the watcher woke the postman
        self.typed: list[tuple[str, str]] = []
        self.looks: list[str] = []
        with self.db.write() as conn:
            conn.execute(
                "UPDATE deliveries SET state = 'obsolete', attempted_session = 's',"
                " attempt_started_at = NULL, created_at = '2026-12-01', updated_at = '2026-12-01'"
            )
            conn.execute("DELETE FROM notifications")
            conn.execute("DELETE FROM meta WHERE key LIKE 'delivery_wait:%'")
        self.boss = str(coordinator_id(self.db))
        for module in (timeutil, deliveries, router, dm, projects, watchdog):
            monkeypatch.setattr(module, "utcnow", lambda: self.now)
        self.corrected = timedelta(0)  # how far the clock on the wall was moved
        running = lambda: (self.now - self.corrected - START).total_seconds()  # noqa: E731
        monkeypatch.setattr(deliveries.delivery_wait, "_running", running)
        monkeypatch.setenv("POSTMAN_WATCH_STATE", str(tmp / "watch.json"))
        monkeypatch.setenv("POSTMAN_RECEIPTS_DIR", str(tmp / "receipts"))
        lanes = tmp / "run"
        lanes.mkdir(mode=0o700)
        for name, fake in {
            "herdr_agent_status": self._status,
            "run_herdr": self._type,
            "read_box": self._read,
            "lanes_path": lambda: lanes / "crewhub-lanes",
            "_wall_now": lambda: self.now.timestamp(),
            "_now": lambda: self.now.timestamp(),
            "_sleep": self._pass,
            "flush_receipts": lambda _: (0, 0),
            "write_receipt": lambda *_: SimpleNamespace(unlink=lambda **_: None),
            "emit": lambda _args, data, _text: self.results.append(data["results"]),
        }.items():
            monkeypatch.setattr(cli, name, fake)
        self.results: list[list[dict[str, str]]] = []
        self.nudger = watch.Nudger(cli, self, "s")
        self.nudger._run_delivery = self.deliver_next

    def _pass(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def _status(self, _session: str, agent: str) -> str | None:
        found = self.status.get(agent, "idle")
        if self.then and agent in self.shown and self._read("", agent).state == "empty":
            found = self.then
        end = cli._START_DEADLINE.get()  # what `run_herdr` cuts every call to
        left = self.herdr_takes if end is None else max(0.1, end - self.now.timestamp())
        self._pass(min(self.herdr_takes, left))
        if left < self.herdr_takes:
            raise cli.HerdrDown
        if agent != watch.POSTMAN:
            self.looks.append(agent)
        if found == "down":
            raise cli.HerdrDown
        return found

    def _type(self, argv: list[str], *_: Any, **__: Any) -> Any:
        agent, line = argv[-2], argv[-1]
        if agent == watch.POSTMAN:
            self.woken += 1
            if self.obeys:
                self.deliver_next(None)
        else:
            assert self._read("", agent).state == "empty"  # never over anything
            assert cli._START_DEADLINE.get() is None  # a send is never cut short
            self.typed.append((agent, line))
            self.shown[agent] = self.now
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def _read(self, _session: str, agent: str) -> Any:
        shown = self.shown.get(agent)
        ours = self.slow and shown is not None and self.now - shown < timedelta(seconds=3)
        return SimpleNamespace(state="typed" if ours else self.box.get(agent, "empty"))

    def request(self, method: str, path: str, body: Any = None, **_: Any) -> Any:
        """The postman's calls, straight to the functions of the routes (no HTTP: a day is short)."""
        url = urlsplit(path)
        query, parts = dict(parse_qsl(url.query)), url.path.split("/")[2:]
        state = self.client.app.state.chl  # type: ignore[attr-defined]
        who: dict[str, Any] = {"state": state}
        try:
            if parts[0] == "notifications" and len(parts) == 1:
                got: Any = router.list_notifications(POSTMAN, state, kinds="all")
            elif parts[0] == "notifications":
                if parts[2] == "claim":
                    got = router.notification_claim(parts[1], POSTMAN, state)
                else:
                    sent = router.NotificationSent.model_validate(body)
                    got = router.notification_sent(parts[1], sent, POSTMAN, state)
            elif parts[1:] == ["dm-due"]:
                got = router.dm_due(POSTMAN, state)
            elif parts[1:] == ["claim"]:
                got = router.claim(POSTMAN, state, query.get("reason"))  # type: ignore[arg-type]
            elif method == "GET" and len(parts) == 2:
                got = router.delivery_detail(parts[1], POSTMAN, state)
            elif len(parts) == 1:
                got = router.list_deliveries(POSTMAN, state, None, due=int(query["due"]))
            else:
                name = parts[2].replace("-", "_")
                model = {
                    "retry_later": router.RetryLaterRequest,
                    "unroutable": router.UnroutableRequest,
                }.get(name, router.AttemptRequest)
                key = "_" if name == "started" else "principal"
                got = getattr(router, name)(
                    parts[1], model.model_validate(body), **{key: POSTMAN}, **who
                )
        except ApiError as exc:
            raise cli.CliError(f"{exc.code}: {exc.message}", 1, None, exc.status) from exc
        return got.model_dump(mode="json", by_alias=True) if isinstance(got, BaseModel) else None

    def deliver_next(self, reason: str | None) -> list[dict[str, str]]:
        cli.cmd_deliver_next(self, argparse.Namespace(limit=5, reason=reason, no_drain=True))
        return self.results.pop()

    def comments(self, n: int, to: str = LEAD) -> None:
        """`n` comments: the first by the real route, the others as copies of its delivery."""
        key = self.client.app.state.keys[to]  # type: ignore[attr-defined]
        call(self.client, OWNER, "POST", f"/api/tickets/{key}/comments", {"bodyMarkdown": "W."})
        with self.db.write() as conn:
            for table, own in (("events", "seq"), ("deliveries", "id")):
                last = conn.execute(f"SELECT * FROM {table} ORDER BY rowid DESC LIMIT 1").fetchone()  # noqa: S608
                self.copy(conn, table, own, dict(last), n)

    def copy(self, conn: Any, table: str, own: str, row: dict[str, Any], n: int) -> None:
        for i in range(1, n):
            if table == "events":
                new = row | {own: row[own] + i}
            else:
                new = row | {own: f"{row[own]}{i}", "event_seq": row["event_seq"] + i}
            conn.execute(
                f"INSERT INTO {table} ({', '.join(new)}) VALUES ({', '.join('?' * len(new))})",  # noqa: S608
                tuple(new.values()),
            )

    def chat(self) -> str:
        body = {"bodyMarkdown": "Hello.", "clientId": uuid4().hex}
        got = call(self.client, OWNER, "POST", f"/api/dm/threads/{LEAD}/messages", body)
        return str(got["message"]["id"])

    def watch(self, minutes: float, step: float = 1) -> None:
        """The watcher lives on: its check runs now and then every minute (`step`: a quiet stretch in larger steps)."""
        end = self.now + timedelta(minutes=minutes)
        while True:
            watch.check(cli, self, self.nudger, (self.now - START).total_seconds())
            if self.now >= end:
                return
            self.now = min(end, self.now + timedelta(minutes=step))

    def move(self, session: str) -> str:
        """The lead gets another herdr session; answers the one it had."""
        with self.db.write() as conn:
            query = "SELECT herdr_session FROM agents WHERE principal_id = ?"
            old = conn.execute(query, (LEAD,)).fetchone()[0]
            conn.execute(
                "UPDATE agents SET herdr_session = ? WHERE principal_id = ?", (session, LEAD)
            )
        return str(old)

    def states(self, reason: str = "comment") -> dict[str, int]:
        rows = self.db.query(
            "SELECT state, count(*) AS n FROM deliveries WHERE reason = ? AND state != 'obsolete'"
            " GROUP BY state",
            (reason,),
        )
        return {r["state"]: r["n"] for r in rows}

    def got(self, agent: str) -> int:
        return sum(who == agent for who, _ in self.typed)

    def told(self) -> list[str]:
        return [line for agent, line in self.typed if agent == self.boss]


@pytest.fixture
def world(client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    return World(client, monkeypatch, tmp_path)


def test_a_full_field_loses_nothing_and_costs_one_look_in_five_minutes(world: World) -> None:
    world.comments(8)
    world.box[LEAD] = "typed"
    world.watch(12, step=2)  # the third try was the last one on 21/12
    world.status[LEAD] = "down"
    world.watch(6, step=2)
    world.status[LEAD] = "blocked"
    world.watch(6, step=2)
    assert (world.states(), world.typed) == ({"pending": 8}, [])
    assert len(world.looks) <= 6
    world.status, world.box = {}, {}
    world.watch(6)  # one run is five: the watcher wakes the postman for the rest too
    assert (world.states(), world.got(LEAD)) == ({"forwarded": 8}, 8)


def test_the_rest_gets_a_wake_up_of_its_own_and_nobody_is_kept_waiting(world: World) -> None:
    world.comments(30)
    with world.db.write() as conn:  # an assignment always has a line of its own
        conn.execute("UPDATE deliveries SET reason = 'assigned' WHERE state = 'pending'")
    world.comments(2, to=OTHER)
    world.now += timedelta(minutes=1)
    world.watch(1)
    assert world.got(OTHER) == 2  # one in every run, before the many are through
    world.watch(5)
    assert (world.got(LEAD), world.states("assigned")) == (30, {"forwarded": 30})
    assert world.woken == 7  # 32 lines, five in a run


def in_the_way(world: World, n: int, each: int = 1) -> list[str]:
    """`n` agents with a full field, and `each` messages that wait for every one of them."""
    rows = world.db.query(
        "SELECT principal_id FROM agents WHERE role = 'lead' AND disabled = 0 AND external = 0"
        " AND principal_id NOT IN (?, ?, ?) ORDER BY 1 LIMIT ?",
        (LEAD, OTHER, world.boss, n - 1),
    )
    who = [LEAD, *(str(r["principal_id"]) for r in rows)]
    assert len(who) == n
    world.comments(each)
    waits = [dict(r) for r in world.db.query("SELECT * FROM deliveries WHERE state = 'pending'")]
    with world.db.write() as conn:
        for new in ({**row, "id": uuid4().hex, "recipient_id": a} for row in waits for a in who):
            if new["recipient_id"] != LEAD:
                conn.execute(
                    f"INSERT INTO deliveries ({', '.join(new)})"  # noqa: S608
                    f" VALUES ({', '.join('?' * len(new))})",
                    tuple(new.values()),
                )
    world.box |= dict.fromkeys(who, "typed")
    world.now += timedelta(minutes=1)
    return who


def test_seven_that_are_in_the_way_keep_a_free_one_waiting_two_minutes_at_most(
    world: World,
) -> None:
    in_the_way(world, 7)
    world.comments(1, to=OTHER)
    world.now += timedelta(minutes=1)
    world.watch(2)
    assert world.got(OTHER) == 1


def test_twelve_in_the_way_cost_at_most_fifteen_wake_ups_an_hour_and_nobody_falls_out(
    world: World,
) -> None:
    who = in_the_way(world, 12, each=3)
    last: dict[str, datetime] = {}
    for _ in range(61):
        before = len(world.looks)
        world.watch(0)
        for agent in set(world.looks[before:]) & set(who):
            quiet = world.now - last.get(agent, world.now - timedelta(minutes=5))
            assert timedelta(minutes=5) <= quiet <= timedelta(minutes=15)
            last[agent] = world.now
        world.now += timedelta(minutes=1)
    assert len(last) == 12 and world.now - min(last.values()) <= timedelta(minutes=16)
    assert world.woken <= 15
    tries = world.db.query(
        "SELECT DISTINCT state, attempts FROM deliveries WHERE state != 'obsolete'"
    )
    assert [tuple(r) for r in tries] == [("pending", 0)]  # no look brings the end any nearer


def test_a_field_that_comes_free_among_twelve_has_its_message_in_fifteen_minutes(
    world: World,
) -> None:
    who = in_the_way(world, 12)
    world.watch(2)
    del world.box[who[0]]  # looked at first, so its next look comes last
    world.watch(15, step=2.5)
    assert world.got(who[0]) == 1


def test_a_clock_that_goes_back_or_a_restart_does_not_keep_the_five_minutes_closed(
    world: World,
) -> None:
    in_the_way(world, 7)
    world.watch(3)
    woken = world.woken
    world.nudger.last_prompt += 86400  # as if the clock went back a day
    world.watch(6)
    assert world.woken > woken
    world.watch(3)
    woken = world.woken
    world.nudger = watch.Nudger(cli, world, "s")
    world.nudger._run_delivery = world.deliver_next
    world.watch(1)
    assert world.woken <= woken + 1
    world.watch(6)
    assert world.woken > woken


@pytest.mark.parametrize("beside", [0, 1])
def test_our_own_look_for_a_chat_message_is_not_the_postmans(world: World, beside: int) -> None:
    world.obeys = False
    world.comments(3)
    if beside:
        world.comments(beside, to=OTHER)
    world.watch(1)
    world.box[LEAD] = "typed"
    world.chat()
    world.watch(12)
    assert world.looks.count(LEAD) >= 3  # the watcher looked, for the chat message
    world.box = {}
    world.watch(10)
    assert (world.states("dm"), world.woken) == ({"forwarded": 1}, 1)


def test_a_postman_that_does_nothing_is_woken_again_only_for_a_message_that_is_gone(
    world: World,
) -> None:
    world.obeys = False
    world.comments(8)
    world.watch(20, step=5)
    assert world.woken == 1  # a postman that does nothing: once for the same ones
    ids = [r["id"] for r in world.db.query("SELECT id FROM deliveries WHERE state = 'pending'")]
    reader = Principal(id=LEAD, kind="agent", display_name="l", via="key", agent_role="lead")
    call(world.client, reader, "POST", f"/api/deliveries/{ids[0]}/seen")
    world.watch(10, step=5)
    assert world.woken == 2
    with world.db.write() as conn:
        conn.execute("UPDATE deliveries SET state = 'unroutable' WHERE id = ?", (ids[1],))
    world.watch(10, step=5)
    assert world.woken == 3
    later = timeutil.to_iso(world.now + timedelta(minutes=30))
    with world.db.write() as conn:  # put off, and not by a look: that is not the postman
        conn.execute("UPDATE deliveries SET next_attempt_at = ? WHERE id = ?", (later, ids[2]))
    world.watch(10, step=5)
    assert (world.woken, world.got(LEAD)) == (3, 0)


def test_a_postman_that_is_busy_is_not_woken_for_the_rest(world: World) -> None:
    world.obeys = False
    world.comments(8)
    world.watch(1)
    world.deliver_next(None)
    in_hand = call(world.client, POSTMAN, "POST", "/api/deliveries/claim")["delivery"]
    assert in_hand["state"] == "claimed"
    world.watch(1)
    assert (world.woken, world.got(LEAD)) == (1, 5)  # its round is not over
    body = {"attemptId": in_hand["attemptId"], "code": "input_obstructed"}
    call(world.client, POSTMAN, "POST", f"/api/deliveries/{in_hand['id']}/retry-later", body)
    with world.db.write() as conn:
        conn.execute("DELETE FROM meta WHERE key LIKE 'delivery_wait:%'")
    world.status[watch.POSTMAN] = "working"
    world.watch(3)
    assert world.woken == 1
    del world.status[watch.POSTMAN]
    world.watch(5)
    assert world.woken == 2


@pytest.mark.parametrize("remembered", [True, False])
def test_a_restart_of_the_watcher_costs_one_wake_up_at_most(world: World, remembered: bool) -> None:
    world.obeys = False
    world.comments(8)
    world.watch(1)
    if not remembered:
        watch.state_path().unlink()
    for _ in range(3):
        world.nudger = watch.Nudger(cli, world, "s")
        world.nudger._run_delivery = world.deliver_next
        world.watch(5)
    assert world.woken == (1 if remembered else 2)
    world.deliver_next(None)  # five are gone while the watcher is down
    world.nudger = watch.Nudger(cli, world, "s")
    world.nudger._run_delivery = world.deliver_next
    world.watch(10)
    assert world.woken == (2 if remembered else 3)


def test_a_burst_all_arrives_although_our_own_line_stands_in_the_field(world: World) -> None:
    world.slow = True
    world.comments(10)
    world.watch(2)  # the watcher wakes the postman for the rest: no round of its own is needed
    assert (world.states(), world.got(LEAD)) == ({"forwarded": 10}, 10)


def test_a_postman_that_does_nothing_is_woken_once_and_the_alarm_reports_what_waits(
    world: World,
) -> None:
    world.obeys = False
    world.comments(10)
    world.watch(35, step=5)
    assert (world.woken, world.states(), world.got(LEAD)) == (1, {"pending": 10}, 0)
    assert [line.split(": ")[2][:14] for line in world.told()] == ["10 wait longer"]


def test_25_waiting_for_one_keep_nobody_else_waiting(world: World) -> None:
    world.comments(25)
    world.box[LEAD] = "typed"
    world.watch(1)
    world.comments(3, to=OTHER)
    world.watch(1)
    assert (world.got(OTHER), world.got(LEAD), len(world.looks)) == (3, 0, 4)
    world.watch(20, step=5)
    world.comments(1, to=OTHER)
    world.watch(2)
    assert world.got(OTHER) == 4


def test_a_draft_right_behind_our_line_is_never_typed_over(world: World) -> None:
    world.slow = True
    world.comments(1)
    world.watch(0)
    world.comments(1)
    world.box[LEAD] = "typed"
    world.deliver_next(None)
    assert (world.got(LEAD), world.states()) == (1, {"forwarded": 1, "pending": 1})


@pytest.mark.parametrize("then", ["blocked", "unknown"])
def test_nothing_is_typed_when_our_line_leaves_the_field_for_a_question(
    world: World, then: str
) -> None:
    world.slow, world.then = True, then
    world.comments(2)
    world.deliver_next(None)
    assert (world.got(LEAD), world.states()) == (1, {"forwarded": 1, "pending": 1})


def test_a_lane_that_stays_away_is_given_up_for_all_that_waited(world: World) -> None:
    world.comments(12)
    world.status[LEAD] = None
    world.watch(6, step=3)
    del world.status[LEAD]
    world.box[LEAD] = "typed"
    world.watch(6, step=3)  # it is back: missing is counted anew
    world.status[LEAD] = None
    world.watch(9, step=3)
    assert world.states() == {"pending": 12}
    world.comments(1)
    world.watch(8, step=2)
    world.watch(1)
    assert world.states() == {"unroutable": 12, "pending": 1}  # the young one stays
    assert world.told() == [f"postman: for {LEAD}: 12 notices given up: lane not reachable"]
    said = world.db.query_one(
        "SELECT count(*) AS n FROM comments c JOIN deliveries d ON d.id = c.delivery_id"
        " WHERE c.system_code = 'unroutable' AND d.state = 'unroutable'"
    )
    assert said["n"] == 12  # each at its own ticket


@pytest.mark.parametrize(
    ("status", "box", "word", "why", "chat"),
    [
        ("idle", "typed", "input", "input field full", "a receiver's input field is full"),
        ("blocked", "empty", "question", "question open", "a receiver has an open question"),
        (
            "down",
            "empty",
            "unreachable",
            "lane not reachable",
            "a receiver's lane is not reachable",
        ),
    ],
)
def test_what_is_held_is_in_the_one_alarm_with_what_is_in_the_way(
    world: World, status: str, box: str, word: str, why: str, chat: str
) -> None:
    world.comments(2)
    world.chat()
    world.status[LEAD], world.box[LEAD] = status, box
    world.watch(29, step=4)
    assert world.told() == []
    world.watch(1)
    page = call(world.client, OWNER, "GET", "/api/deliveries/late")
    assert [(one["agent"], one["inTheWay"]) for one in page["late"]] == [(LEAD, word)]
    assert [line.split("UTC: ")[1].split(". ")[0] for line in world.told()] == [
        f"2 for {LEAD} ({why}, last delivered never), 1 chat ({chat})"
    ]


def test_a_wake_that_gets_too_old_is_told_once_and_not_after_one_old_look(world: World) -> None:
    def look() -> None:
        with deliveries.write_tx(world.db, None) as tx:
            deliveries.delivery_wait.hold(tx, LEAD, "input_obstructed", world.now)

    def told() -> list[str]:
        with deliveries.write_tx(world.db, None) as tx:
            deliveries.delivery_wait.tell_too_old(tx, LEAD, world.now)
        rows = world.db.query("SELECT subject FROM notifications ORDER BY rowid")
        return [r["subject"] for r in rows]

    world.comments(1)
    look()
    damaged = json.dumps({"since": "zzz", "until": timeutil.to_iso(world.now)})
    with world.db.write() as conn:
        conn.execute("UPDATE meta SET value = ? WHERE key LIKE 'delivery_wait:%'", (damaged,))
    assert told() == []  # a time that is none is no record
    look()
    world.now += timedelta(minutes=35)  # nobody looks: its lead works
    assert told() == []
    for _ in range(3):
        look()
        found = told()
        world.now += timedelta(minutes=5)
    assert [line.split(": ")[2] for line in found] == ["1 notice waited since 2026-12-21 17:46 UTC"]


def test_an_unread_alarm_goes_when_nothing_waits_any_more(world: World) -> None:
    world.comments(2)
    world.box = {LEAD: "typed", world.boss: "typed"}
    world.watch(30, step=6)
    unread = "SELECT 1 FROM notifications WHERE code = 'deliveries_late'"
    assert len(world.db.query(unread)) == 1
    with world.db.write() as conn:
        conn.execute("UPDATE deliveries SET state = 'obsolete' WHERE state = 'pending'")
    world.watch(0)
    assert world.db.query(unread) == []


def test_a_notice_with_nothing_to_say_is_not_given_up(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    world.comments(2)
    world.status[LEAD] = None
    world.watch(6, step=3)
    last = world.db.query_one("SELECT max(id) AS id FROM deliveries WHERE state = 'pending'")["id"]
    check = deliveries.generic_send_check
    monkeypatch.setattr(
        deliveries,
        "generic_send_check",
        lambda reader, row: "over" if row["id"] == last else check(reader, row),
    )
    world.watch(6, step=3)
    assert world.states() == {"unroutable": 1}  # the other ended silently, as at a claim
    assert f"for {LEAD}: 1 notice given up: lane not reachable" in caplog.text


def test_a_route_the_client_refuses_ends_alone(world: World) -> None:
    world.comments(3)
    with world.db.write() as conn:
        old = conn.execute("SELECT herdr_session FROM agents WHERE principal_id = ?", (LEAD,))
        session = old.fetchone()[0]
        conn.execute("UPDATE agents SET herdr_session = 'a@b' WHERE principal_id = ?", (LEAD,))
    world.now += timedelta(minutes=20)
    first = world.request("POST", "/api/deliveries/claim")
    with world.db.write() as conn:
        conn.execute("UPDATE agents SET herdr_session = ? WHERE principal_id = ?", (session, LEAD))
    assert cli.deliver_one(world, first)[1] == "unroutable"
    world.deliver_next(None)
    assert (world.states(), world.got(LEAD)) == ({"unroutable": 1, "forwarded": 2}, 2)


def test_the_ten_minutes_of_a_missing_lane_are_real_and_of_one_session(world: World) -> None:
    def look() -> dict[str, int]:
        world.deliver_next(None)
        world.now += timedelta(minutes=5)
        return world.states()

    world.comments(1)
    world.status[LEAD] = None
    waits = {"pending": 1}
    assert [look(), look()] == [waits, waits]
    with world.db.write() as conn:
        conn.execute("UPDATE agents SET herdr_session = 'other' WHERE principal_id = ?", (LEAD,))
    assert look() == waits  # looked for in its new session for the first time
    world.corrected = timedelta(minutes=5)  # the clock is set forward
    world.now += world.corrected
    assert look() == waits
    with world.db.write() as conn:
        conn.execute("UPDATE agents SET herdr_session = 's' WHERE principal_id = ?", (LEAD,))
    assert [look(), look(), look()] == [waits, waits, {"unroutable": 1}]


def test_two_clients_keep_the_order_of_one_recipient(world: World) -> None:
    def claim(reason: str = "") -> Any:
        return world.request("POST", f"/api/deliveries/claim{reason}")

    world.comments(2)
    world.chat()
    world.comments(1, to=OTHER)
    first = claim()
    assert claim()["delivery"]["recipientId"] == OTHER  # nobody else waits for it
    assert (claim(), claim("?reason=dm"), deliveries.dm_due(world.db)) == (None, None, False)
    world.now += timedelta(seconds=deliveries.LEASE_SECONDS + 1)  # the first client crashed
    again = claim()
    assert again["delivery"]["id"] == first["delivery"]["id"]
    assert cli.deliver_one(world, again)[1] == "forwarded"
    assert claim()["delivery"]["recipientId"] == OTHER  # in turn
    second = claim()["delivery"]
    assert second["recipientId"] == LEAD
    assert second["eventSeq"] == first["delivery"]["eventSeq"] + 1


def test_a_lane_that_another_process_types_to_is_not_missing(world: World) -> None:
    world.comments(2)
    world.status[LEAD] = None
    world.watch(5, step=5)
    world.now += timedelta(minutes=5)
    got = world.request("POST", "/api/deliveries/claim")
    body = {"attemptId": got["attemptId"], "code": "recipient_busy"}
    world.request("POST", f"/api/deliveries/{got['delivery']['id']}/retry-later", body)
    world.watch(1)
    assert world.states() == {"pending": 2}


@pytest.mark.parametrize(
    ("path", "code"), [("unroutable", "agent_missing"), ("retry-later", "agent_blocked")]
)
def test_a_report_that_comes_too_late_says_nothing(world: World, path: str, code: str) -> None:
    world.comments(1)
    got = world.request("POST", "/api/deliveries/claim")
    world.now += timedelta(minutes=3)
    body = {"attemptId": got["attemptId"], "code": code}
    with pytest.raises(cli.CliError, match="took too long"):
        world.request("POST", f"/api/deliveries/{got['delivery']['id']}/{path}", body)
    world.deliver_next(None)
    assert world.states() == {"forwarded": 1}


def test_a_lead_that_moves_during_the_last_look_loses_nothing(world: World) -> None:
    world.comments(2)
    world.status[LEAD] = None
    world.watch(5, step=5)
    world.now += timedelta(minutes=5)
    got = world.request("POST", "/api/deliveries/claim")
    old = world.move("other")
    assert cli.deliver_one(world, got)[1] == "retry-later"
    world.move(old)
    assert world.states() == {"pending": 2}


def test_a_missing_lane_ends_only_what_goes_to_its_session(world: World) -> None:
    own = world.move("")  # no session of its own: each line goes to the session of its project
    old = {r["id"]: r["herdr_session"] for r in world.db.query("SELECT * FROM projects")}
    world.comments(2)
    with world.db.write() as conn:
        conn.execute("UPDATE projects SET herdr_session = 'one' WHERE slug = 'acme-press'")
        conn.execute("UPDATE projects SET herdr_session = 'two' WHERE slug = 'crewhub-loops'")
        moved = conn.execute(
            "UPDATE deliveries SET ticket_id = (SELECT t.id FROM tickets t JOIN projects p"
            " ON p.id = t.project_id WHERE p.slug = 'crewhub-loops' LIMIT 1)"
            " WHERE id = (SELECT max(id) FROM deliveries WHERE state = 'pending')"
        )
    assert moved.rowcount == 1
    world.status[LEAD] = None
    world.watch(10)
    states = world.states()
    world.move(own)
    with world.db.write() as conn:
        for project, session in old.items():
            conn.execute("UPDATE projects SET herdr_session = ? WHERE id = ?", (session, project))
    assert states == {"unroutable": 1, "pending": 1}


def test_a_look_from_before_the_clock_went_back_is_no_recent_look(world: World) -> None:
    world.comments(1)
    world.status[LEAD] = None
    world.now += timedelta(minutes=30)
    world.deliver_next(None)
    world.corrected = timedelta(hours=-1)
    world.now += world.corrected + timedelta(minutes=50)
    world.deliver_next(None)
    assert (world.states(), len(world.looks)) == ({"pending": 1}, 2)


def test_a_lease_from_before_the_clock_went_back_holds_nobody(world: World) -> None:
    world.comments(2)
    world.now += timedelta(days=1)
    first = world.request("POST", "/api/deliveries/claim")  # and its client crashes
    world.now -= timedelta(days=1)
    second = world.request("POST", "/api/deliveries/claim")
    assert second["delivery"]["id"] == first["delivery"]["id"]  # and the order stays
    assert second["attemptId"] != first["attemptId"]


def test_an_alarm_that_waits_says_it_when_one_more_waits(world: World) -> None:
    notices = "SELECT id FROM notifications WHERE code = 'deliveries_late'"
    world.comments(7)
    world.now += timedelta(minutes=1)
    world.comments(1)
    world.box = {LEAD: "typed", world.boss: "typed"}
    world.watch(29, step=6)
    before = [r["id"] for r in world.db.query(notices)]
    del world.box[world.boss]
    world.now += timedelta(minutes=1)
    world.watch(0)
    assert [line.split(": ")[2][:13] for line in world.told()] == ["8 wait longer"]
    assert [r["id"] for r in world.db.query(notices)] == before


def test_an_alarm_says_what_is_so_when_it_is_typed(world: World) -> None:
    world.comments(3)
    world.chat()
    world.box = {LEAD: "typed", world.boss: "typed"}
    world.watch(30, step=6)
    with world.db.write() as conn:
        conn.execute(
            "UPDATE deliveries SET state = 'obsolete' WHERE id ="
            " (SELECT id FROM deliveries WHERE reason = 'comment' AND state = 'pending' LIMIT 1)"
        )
    del world.box[world.boss]
    world.watch(1)
    assert [line.split(": ")[2][:13] for line in world.told()] == ["3 wait longer"]


def test_an_alarm_comes_although_one_more_waits_at_every_claim(world: World) -> None:
    world.comments(1)
    world.box[LEAD] = "typed"
    world.watch(24, step=6)
    ask = world.request

    def busy(method: str, path: str, body: Any = None, **_: Any) -> Any:
        if path.startswith("/api/notifications/") and path.endswith("/claim"):
            world.comments(1)  # between the list and the claim
        return ask(method, path, body)

    world.request = busy  # type: ignore[method-assign]
    world.watch(12, step=6)
    assert [line.split(": ")[2][:14] for line in world.told()] == ["1 waits longer"]


@pytest.mark.parametrize("back", [0.05, 2, 120])
def test_a_clock_that_is_set_back_does_not_start_the_wait_again(world: World, back: float) -> None:
    world.comments(1)
    world.box[LEAD] = "typed"
    world.watch(25, step=5)
    world.corrected = -timedelta(seconds=back)  # right after a look, and the next one comes at once
    world.now += world.corrected
    world.deliver_next(None)
    world.watch(10, step=5)
    assert len(world.told()) == 1


def test_an_alarm_waits_for_a_coordinator(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (deliveries, late_deliveries):
        monkeypatch.setattr(module, "coordinator_id", lambda _: None)
    world.comments(1)
    world.box[LEAD] = "typed"
    world.watch(40, step=5)
    assert world.told() == []
    for module in (deliveries, late_deliveries):
        monkeypatch.setattr(module, "coordinator_id", lambda _: world.boss)
    world.watch(5, step=5)
    assert len(world.told()) == 1


def test_a_write_that_is_rolled_back_leaves_no_line_in_the_log(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.comments(1)
    row = world.db.query_one("SELECT * FROM deliveries WHERE state = 'pending'")
    with pytest.raises(ZeroDivisionError), deliveries.write_tx(world.db, None) as tx:
        deliveries.give_up(tx, [row], "agent_missing", OWNER_ID, world.now)
        1 / 0  # noqa: B018
    assert "given up" not in caplog.text


def test_an_old_look_decides_nothing_for_archive_and_chat(world: World) -> None:
    world.comments(1)
    message = world.chat()
    world.box[LEAD] = "typed"
    world.deliver_next(None)
    world.now += timedelta(minutes=35)
    assert deliveries.delivery_wait.outwaited(world.db, world.now) == []
    path = f"/api/dm/messages/{message}"
    assert call(world.client, OWNER, "GET", path)["message"]["deliveryWait"] is None


def test_nothing_is_typed_without_the_module_that_reads_the_field(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "read_box", lambda *_: None)
    world.comments(1)
    world.deliver_next(None)
    assert (world.typed, world.states()) == ([], {"pending": 1})


def test_a_slow_herdr_does_not_stretch_the_looks_at_our_own_line(world: World) -> None:
    world.comments(1)
    world.deliver_next(None)
    world.box[LEAD], world.herdr_takes = "typed", 3.0
    world.comments(1)
    start = world.now
    world.deliver_next(None)
    assert (world.now - start).total_seconds() <= 3 + 10
    found = world.db.query_one("SELECT last_error FROM deliveries WHERE state = 'pending'")
    assert found["last_error"] == "input_obstructed"  # a look that was cut short says nothing


def test_a_damaged_or_old_record_holds_nobody(world: World) -> None:
    far = timeutil.to_iso(START + timedelta(days=3))
    with world.db.write() as conn:
        for who, value in (
            (LEAD, "{no json"),
            (OTHER, json.dumps({"since": far, "until": far})),
            ("nobody", json.dumps({"since": "zzz", "until": "zzz"})),
        ):
            conn.execute("INSERT INTO meta VALUES (?, ?, ?)", (f"delivery_wait:{who}", value, far))
    world.comments(1)
    world.comments(1, to=OTHER)
    world.deliver_next(None)
    assert world.states() == {"forwarded": 2}
    world.watch(1)
    left = world.db.query_one("SELECT count(*) AS n FROM meta WHERE key LIKE 'delivery_wait:%'")
    assert left["n"] == 0


@pytest.mark.parametrize(
    ("status", "box", "why"),
    [
        ("idle", "typed", "input"),
        ("blocked", "empty", "question"),
        ("down", "empty", "unreachable"),
    ],
)
def test_a_chat_message_says_after_ten_minutes_why_it_waits(
    world: World, status: str, box: str, why: str
) -> None:
    world.status[LEAD], world.box[LEAD] = status, box
    message = world.chat()

    def waits() -> Any:
        path = f"/api/dm/messages/{message}"
        return call(world.client, OWNER, "GET", path)["message"]["deliveryWait"]

    world.watch(9, step=9)
    assert waits() is None
    world.watch(1)
    assert waits() == why


def test_a_chat_message_to_a_lane_that_is_not_there_says_so_at_once(world: World) -> None:
    world.status[LEAD] = None
    message = world.chat()
    world.watch(0)
    path = f"/api/dm/messages/{message}"
    assert call(world.client, OWNER, "GET", path)["message"]["deliveryWait"] == "missing"
    later = f"/api/dm/messages/{world.chat()}"  # not tried itself: it says nothing yet
    assert call(world.client, OWNER, "GET", later)["message"]["deliveryWait"] is None
    world.watch(10, step=5)
    assert world.states("dm") == {"unroutable": 2}


def test_a_held_chat_message_arrives_when_the_field_is_free(world: World) -> None:
    world.chat()
    world.box[LEAD] = "typed"
    world.watch(35, step=7)
    world.box = {}
    world.watch(5, step=5)
    assert world.states("dm") == {"forwarded": 1}


def test_a_long_wait_keeps_no_project_from_its_archive_and_no_ticket_from_its_nudge(
    world: World,
) -> None:
    world.comments(2)
    world.box[LEAD] = "typed"
    world.watch(9)
    row = projects.get_project(world.db, "acme-press")
    key = world.client.app.state.keys[LEAD]  # type: ignore[attr-defined]
    ticket = world.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    assert projects.project_busy(world.db, row["id"])["deliveries"] == 2
    assert watchdog.open_delivery_tickets(world.db, [ticket]) == {ticket}
    world.watch(1)
    assert projects.project_busy(world.db, row["id"])["deliveries"] == 0
    assert watchdog.open_delivery_tickets(world.db, [ticket]) == set()
    with deliveries.write_tx(world.db, None) as tx:
        projects.archive_in_tx(tx, row, OWNER_ID, action=projects.CREATE_ARCHIVE)
    with world.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at = NULL WHERE id = ?", (row["id"],))
    assert world.states() == {"unroutable": 2}  # they end there, not some day


def test_a_send_that_started_is_never_put_back(world: World) -> None:
    world.comments(1)
    got = world.request("POST", "/api/deliveries/claim")
    base, body = f"/api/deliveries/{got['delivery']['id']}", {"attemptId": got["attemptId"]}
    world.request("POST", f"{base}/started", body)
    for path, code in (("retry-later", "session_down"), ("unroutable", "agent_missing")):
        with pytest.raises(cli.CliError, match="already started"):
            world.request("POST", f"{base}/{path}", {**body, "code": code})
    assert world.states() == {"claimed": 1}


def test_a_requeued_delivery_starts_its_wait_again(world: World) -> None:
    world.comments(1)
    world.status[LEAD] = None
    world.watch(10)
    assert world.states() == {"unroutable": 1}
    found = world.db.query_one("SELECT id FROM deliveries WHERE state = 'unroutable'")
    deliveries.requeue(world.db, None, found["id"], OWNER_ID)
    world.watch(8, step=2)
    assert world.states() == {"pending": 1}
    world.watch(8, step=2)
    assert world.states() == {"unroutable": 1}


def test_a_renamed_recipient_is_held_under_its_new_name(world: World) -> None:
    world.comments(1)
    with deliveries.write_tx(world.db, None) as tx:
        tx.execute(
            "UPDATE agents SET disabled = 1, successor_id = ? WHERE principal_id = ?", (OTHER, LEAD)
        )
        deliveries.delivery_wait.hold(tx, OTHER, "input_obstructed", world.now)
    world.deliver_next(None)
    assert (world.looks, world.typed) == ([], [])
    world.now += timedelta(minutes=5)
    world.deliver_next(None)
    with world.db.write() as conn:
        conn.execute(
            "UPDATE agents SET disabled = 0, successor_id = NULL WHERE principal_id = ?", (LEAD,)
        )
    assert world.got(OTHER) == 1


def test_a_lane_wake_that_gets_too_old_behind_a_full_field_is_told(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.comments(1)
    world.now += timedelta(minutes=40)  # its lead worked so long; then the field was full
    now = timeutil.to_iso(world.now)
    with world.db.write() as conn:
        conn.execute(
            "INSERT INTO lane_observations (host, session, name, pane, status, state_class, episode_seq,"
            " seq, observed_at, received_at, status_since, appeared_at, jobs_state) SELECT 'h',"
            " herdr_session, principal_id, 'p', 'idle', 'quiet', 1, 1, ?, ?, ?, ?, 'unknown'"
            " FROM agents WHERE principal_id = ?",
            (now, now, now, now, LEAD),
        )
        conn.execute(
            "INSERT INTO lane_alerts (id, display_seq, host, session, name, pane, agent_session,"
            " episode_seq, kind, category, state, lead_id, ticket_basis, evidence, opened_at)"
            " VALUES ('lv_t', 9001, 'h', 's', 'dev', 'p', 'a', 1, 'blocked', 'blocked', 'open', ?,"
            " 'none', '{}', ?)",
            (LEAD, timeutil.to_iso(START)),
        )
        conn.execute(
            "UPDATE deliveries SET reason = 'lane', ticket_id = NULL, comment_id = NULL,"
            " lane_alert_id = 'lv_t' WHERE reason = 'comment' AND state = 'pending'"
        )
    monkeypatch.setattr(deliveries, "_mode_is_nudge", lambda _: True)
    monkeypatch.setattr(
        deliveries,
        "_nudge_params",
        lambda: {
            "lanes": "[]",
            "leads": json.dumps([LEAD]),
            "all_lanes": 1,
            "all_leads": 0,
        },
    )
    assert deliveries.lane_due(world.db)
    world.comments(1)
    world.request("POST", "/api/deliveries/claim")
    assert not deliveries.lane_due(world.db)  # a line for its lead is in somebody's hands
    with world.db.write() as conn:
        conn.execute("UPDATE deliveries SET state = 'obsolete' WHERE state = 'claimed'")
    got = world.request("POST", "/api/deliveries/claim?reason=lane")
    body = {"attemptId": got["attemptId"], "code": "lead_busy"}
    world.request("POST", f"/api/deliveries/{got['delivery']['id']}/retry-later", body)
    assert not deliveries.lane_due(world.db)  # another lead's wake goes first
    world.now += timedelta(seconds=10)
    assert deliveries.lane_due(world.db)
    with deliveries.write_tx(world.db, None) as tx:
        deliveries.delivery_wait.hold(tx, LEAD, "input_obstructed", world.now)
    assert not deliveries.lane_due(world.db)
    for _ in range(3):  # a lead at rest is looked at every five minutes
        world.now += timedelta(minutes=5)
        with deliveries.write_tx(world.db, None) as tx:
            deliveries.delivery_wait.hold(tx, LEAD, "input_obstructed", world.now)
    deliveries.sweep(world.db, None)
    assert world.states("lane") == {"pending": 1}
    world.comments(1)
    world.box[world.boss] = "typed"
    world.now += timedelta(minutes=6)
    deliveries.sweep(world.db, None)
    world.deliver_next(None)  # the comment goes out: its lead is free again, but the wake is gone
    assert (world.states("lane"), world.got(LEAD)) == ({}, 1)
    del world.box[world.boss]
    world.watch(1)
    assert world.told() == [
        f"postman: for {LEAD}: 2 notices waited since 2026-12-21 17:51 UTC: input field not free;"
        " a lane wake is too old now and ends"
    ]


def test_text_in_the_postmans_field_is_said_once(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    """CL-932: otherwise nothing tells why no wake-up goes."""
    said = "the postman's field holds text"
    world.box[watch.POSTMAN] = "taken"
    world.comments(1)
    world.watch(10)
    assert (world.woken, capsys.readouterr().err.count(said)) == (0, 1)
    del world.box[watch.POSTMAN]
    world.watch(10)
    assert world.woken > 0
    assert said not in capsys.readouterr().err
