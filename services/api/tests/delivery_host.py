"""One host for the tests of deliveries: the real app in memory, the real watcher and the real `deliver next`; the clock, the lanes and the typing are fakes."""

import argparse
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import crewhub as cli
import pytest
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops import timeutil
from crewhub_loops.api.main import create_app
from crewhub_loops.api.routers import deliveries as router
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import deliveries
from crewhub_loops.domain.coordinator import coordinator_id
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

ROOT = Path(__file__).resolve().parents[3]
loader = SourceFileLoader("postman_watch_host", str(ROOT / "scripts" / "postman-watch"))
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


def lead(name: str) -> Principal:
    return Principal(id=name, kind="agent", display_name=name, via="key", agent_role="lead")


def call(client: TestClient, who: Principal, method: str, path: str, body: Any = None) -> Any:
    client.app.dependency_overrides[current_principal] = lambda: who  # type: ignore[attr-defined]
    got = client.request(method, path, json=body)
    assert got.status_code < 400, got.text
    return got.json() if got.content else None


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    tmp = tmp_path_factory.mktemp("late")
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
        keys = {}  # made once, and the first use of the routes is no test's time either
        for lead in (LEAD, OTHER):
            body = {"project": "acme-press", "title": "T", "assigneeId": lead}
            keys[lead] = call(c, OWNER, "POST", "/api/tickets", body)["ticket"]["key"]
            call(c, OWNER, "POST", f"/api/tickets/{keys[lead]}/comments", {"bodyMarkdown": "W."})
        c.app.state.keys = keys  # type: ignore[attr-defined]
        call(c, POSTMAN, "POST", "/api/deliveries/claim")
        call(c, POSTMAN, "GET", "/api/notifications?kinds=all")
        yield c


class World:
    """One host: a clock, a postman lane that obeys or refuses, and what was typed to whom."""

    def __init__(self, client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp: Path) -> None:
        self.client, self.db = client, client.app.state.chl.db  # type: ignore[attr-defined]
        self.now, self.obeys, self.herdr_types = START, True, True
        self.typed: list[tuple[str, str]] = []
        self.box: dict[str, str] = {}  # what stands in an input field; absent: empty
        self.results: list[list[dict[str, str]]] = []
        with self.db.write() as conn:
            conn.execute(
                "UPDATE deliveries SET state = 'obsolete', seen_at = NULL, attempted_session = 's',"
                " attempt_started_at = NULL, created_at = '2026-12-01', updated_at = '2026-12-01'"
            )
            conn.execute("DELETE FROM notifications")
            conn.execute("DELETE FROM meta WHERE key LIKE 'delivery_wait:%'")
            conn.execute(
                "INSERT OR IGNORE INTO agent_lanes (id, agent_id, session, name, kind)"
                " VALUES ('ln_postman', 'postman', 's', 'postman', 'claude')"
            )
        self.boss = str(coordinator_id(self.db))
        for module in (timeutil, deliveries, router):
            monkeypatch.setattr(module, "utcnow", lambda: self.now)
        running = lambda: (self.now - START).total_seconds()  # noqa: E731
        monkeypatch.setattr(deliveries.delivery_wait, "_running", running)
        monkeypatch.setenv("POSTMAN_WATCH_STATE", str(tmp / "watch.json"))
        monkeypatch.setenv("POSTMAN_RECEIPTS_DIR", str(tmp / "receipts"))
        lanes = tmp / "run"
        lanes.mkdir(mode=0o700)
        for name, fake in {
            "herdr_agent_status": lambda *_: "idle",
            "run_herdr": self._type,
            "read_box": lambda _, agent: SimpleNamespace(state=self.box.get(agent, "empty")),
            "lanes_path": lambda: lanes / "crewhub-lanes",
            "_wall_now": lambda: self.now.timestamp(),
            "_now": lambda: self.now.timestamp(),
            "_sleep": self._pass,
            "flush_receipts": lambda _: (0, 0),
            "write_receipt": lambda *_: SimpleNamespace(unlink=lambda **_: None),
            "emit": lambda _args, data, _text: self.results.append(data["results"]),
        }.items():
            monkeypatch.setattr(cli, name, fake)
        self.start()

    def start(self, mode: str = "lane") -> None:
        self.nudger = watch.Nudger(cli, self, "s", mode)
        self.nudger._run_delivery = self.deliver_next

    def _pass(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def _type(self, argv: list[str], *_: Any, **__: Any) -> Any:
        agent, line = argv[-2], argv[-1]
        if agent != watch.POSTMAN:
            self.typed.append((agent, line))
        elif self.obeys:
            self.deliver_next(None)
        return SimpleNamespace(returncode=0 if self.herdr_types else 1, stdout="", stderr="")

    def request(self, method: str, path: str, body: Any = None, **_: Any) -> Any:
        return call(self.client, POSTMAN, method, path, body)

    def deliver_next(self, reason: str | None) -> list[dict[str, str]]:
        cli.cmd_deliver_next(self, argparse.Namespace(limit=5, reason=reason, no_drain=True))
        return self.results.pop()

    def comments(self, n: int, to: str) -> None:
        """`n` comments: the first by the real route, the others as copies of its delivery."""
        key = self.client.app.state.keys[to]  # type: ignore[attr-defined]
        call(self.client, OWNER, "POST", f"/api/tickets/{key}/comments", {"bodyMarkdown": "W."})
        with self.db.write() as conn:
            for table, own in (("events", "seq"), ("deliveries", "id")):
                last = conn.execute(f"SELECT * FROM {table} ORDER BY rowid DESC LIMIT 1").fetchone()  # noqa: S608
                for i in range(1, n):
                    new = dict(last)
                    new[own] = new[own] + i if table == "events" else f"{new[own]}{i}"
                    if table == "deliveries":
                        new["event_seq"] += i
                    conn.execute(
                        f"INSERT INTO {table} ({', '.join(new)})"  # noqa: S608
                        f" VALUES ({', '.join('?' * len(new))})",
                        tuple(new.values()),
                    )

    def check(self, after: float = 0) -> None:
        self.now += timedelta(minutes=after)
        watch.check(cli, self, self.nudger, (self.now - START).total_seconds())

    def drain(self) -> None:
        """The notices alone, by the client this host faked (other tests load a second one)."""
        cli.drain_notifications(self)

    def got(self, agent: str) -> int:
        return sum(who == agent for who, _ in self.typed)

    def pending(self) -> list[str]:
        rows = self.db.query("SELECT id FROM deliveries WHERE state = 'pending' ORDER BY rowid")
        return [str(r["id"]) for r in rows]


@pytest.fixture
def world(client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    return World(client, monkeypatch, tmp_path)
