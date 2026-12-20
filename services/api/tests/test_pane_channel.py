"""CL-532 slice B, the ONE test file (in memory: fake clock, fake herdr, no process): the READ-ONLY pane channel.
Only the owner's session with an Origin opens a view of an agent's pane (an agent key, a host key and a missing
Origin are refused, and a lane no computer holds is refused); only the computer that holds the pane is handed its
work or may answer it; a read starts at most once per 1.5 s and one at a time; a late or foreign answer is dropped;
a changed lane, close and the 10-minute idle end the view and drop the snapshot; the audit rows hold counts, never
the screen; and the host's own read proves the lease and the pane first, strips and caps the screen, and refuses
an item that is not a read for this machine."""

import json
import subprocess
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.agents import fingerprint_of, key_digest
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.auth.service import SESSION_COOKIE, token_hash
from crewhub_loops.domain import pane_service
from crewhub_loops.domain.pane_channel import PaneChannel
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso, to_iso, utcnow
from other_host import record_other_host
from owner_id import OWNER_ID
from test_start_proof import load_crewhub

KEY_A, KEY_B = "chh_" + "P" * 43, "chh_" + "Q" * 43
AGENT_KEY = "chl_" + "c" * 43
SESSION = "-".join(("owner", "pane", "session"))
SECRET = "-".join(("Zq9", "never-in-an-audit-row"))
OPEN = "/api/agents/press-lead/terminal"


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


class World:
    def __init__(self, client: TestClient, db: Any, clock: Clock, a: str, b: str) -> None:
        self.client, self.db, self.clock, self.a, self.b = client, db, clock, a, b
        self.origin = client.app.state.chl.settings.public_url  # type: ignore[attr-defined]

    def owner(self, path: str) -> Any:
        self.client.cookies.clear()
        self.client.cookies.set(SESSION_COOKIE, SESSION)
        return self.client.post(path, json={}, headers={"origin": self.origin})

    def other(self, path: str, key: str, body: Any = None, origin: bool = True) -> Any:
        self.client.cookies.clear()
        headers = {"authorization": f"Bearer {key}"}
        if origin:
            headers["origin"] = self.origin
        return self.client.post(path, json={} if body is None else body, headers=headers)

    def poll(self, host: str, key: str) -> dict[str, Any]:
        self.client.cookies.clear()
        got = self.client.post(
            f"/api/hosts/{host}/pane-work",
            json={"boot": "testboot0001"},
            headers={"authorization": f"Bearer {key}"},
        )
        assert got.status_code == 200, got.text
        return got.json()  # type: ignore[no-any-return]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "u",
        config_dir=Path(__file__).resolve().parents[3] / "config",
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost") as client:
        clock = Clock()
        app.state.chl.services["pane_channel"] = PaneChannel(clock=clock)
        db = app.state.chl.db
        a, _, _ = HostKeys(db).enroll("mac-a", host_key_digest(KEY_A), local=True)
        b, _ = record_other_host(db, "mac-b", host_key_digest(KEY_B))
        with db.write() as conn:
            conn.execute(
                f"INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at) VALUES (?, '{OWNER_ID}', ?, ?, ?)",
                (token_hash(SESSION), now_iso(), now_iso(), to_iso(utcnow() + timedelta(days=1))),
            )
            digest = key_digest(AGENT_KEY)
            conn.execute(
                "INSERT INTO agent_keys (fingerprint, agent_id, digest, scope, created_at) VALUES (?, 'press-lead', ?, 'agent', ?)",
                (fingerprint_of(digest), digest, now_iso()),
            )
            for agent, host, pane in (
                ("press-lead", a, "w1:p1"),
                ("reach-lead", b, "w2:p1"),
                ("wiki-lead", None, "w3:p1"),
            ):
                conn.execute(
                    "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, workspace, cwd, desired_model, desired_effort, lifecycle, sort, host_id)"
                    " VALUES (?, ?, 's', ?, 'claude', ?, 'w1', '/home/tester', 'm', 'medium', 'fixed', 1, ?)",
                    (f"la_{agent}", agent, agent, pane, host),
                )
        yield World(client, db, clock, a, b)


PID = {"pid": 4242, "start": "0123abcd-0123:777"}


def fake_host() -> Any:
    """The host's client with its process proof stubbed (a real one reads /proc and runs herdr); `cli.real_pane_proof` is the real one."""
    cli = load_crewhub()
    cli.real_pane_proof = cli.pane_proof
    cli.pane_proof = lambda session, pane, agent, kind: dict(PID)
    return cli


def test_the_owner_reads_one_agents_pane_through_a_lease_on_the_host_that_holds_it_and_nothing_stays(
    world: World,
) -> None:
    w, client = world, world.client
    # who: only the owner's session with an Origin; an agent key, a host key, a missing Origin are refused; a lane no computer holds is refused
    assert w.other(OPEN, AGENT_KEY).status_code == 403 and w.other(OPEN, KEY_A).status_code == 403
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, SESSION)
    assert client.post(OPEN, json={}).status_code == 403  # no Origin
    assert (
        w.owner("/api/agents/wiki-lead/terminal").status_code == 409
    )  # its lane names no computer
    assert w.owner("/api/agents/nobody-here/terminal").status_code == 404
    opened = w.owner(OPEN)
    assert opened.status_code == 201 and opened.headers["cache-control"] == "private, no-store"
    lease = opened.json()["lease"]
    base = f"{OPEN}/{lease}"
    # a read asks the host (no screen yet); a second ask while that item is open is the SAME item, never a second one
    first = w.owner(f"{base}/read")
    assert (
        first.status_code == 200
        and first.json()["snapshot"] is None
        and first.headers["cache-control"] == "private, no-store"
    )
    assert w.owner(f"{base}/read").status_code == 200
    # the computer that does NOT hold the pane is handed nothing and cannot check or answer; the one that holds it gets ONE item, once
    # CL-768 3b: another computer's key is refused at the choke point on every pane-work route
    assert (
        w.other(f"/api/hosts/{w.b}/pane-work", KEY_B, {"boot": "testboot0001"}).status_code == 403
    )
    assert (
        w.other(f"/api/hosts/{w.b}/pane-work/{lease}/check", KEY_B).json()["error"]["code"]
        == "host_not_local"
    )
    polled = w.poll(w.a, KEY_A)
    [item] = polled["items"]
    assert (
        polled["leases"] == 1
        and item["kind"] == "read"
        and item["pane"] == "w1:p1"
        and item["host"] == w.a
    )
    assert w.poll(w.a, KEY_A)["items"] == []  # handed out once
    binding = {k: item[k] for k in ("lease", "agent", "host", "session", "pane", "revision")}
    binding["instance"] = {"pid": 4242, "start": "boot:777"}  # a proven screen names its process
    answer = f"/api/hosts/{w.a}/pane-work/{item['id']}/answer"
    assert (
        w.other(
            f"/api/hosts/{w.b}/pane-work/{item['id']}/answer",
            KEY_B,
            {"word": "ok", "binding": binding, "lines": [SECRET]},
        ).status_code
        == 403
    )
    assert (
        w.other(
            answer, KEY_A, {"word": "ok", "binding": binding, "lines": [SECRET], "kind": "key"}
        ).status_code
        == 422
    )  # an unknown field
    assert (
        w.other(
            answer,
            KEY_A,
            {"word": "ok", "binding": {**binding, "pane": "w9:p9"}, "lines": [SECRET]},
        ).status_code
        == 204
    )  # a foreign binding: dropped, never shown
    w.clock.now += 0.2
    assert (
        w.owner(f"{base}/read").status_code == 429
    )  # a new read within 1.5 s of the last: slow_down
    w.clock.now += 1.6
    assert w.owner(f"{base}/read").json()["snapshot"] is None  # the foreign answer showed nothing
    [item2] = w.poll(w.a, KEY_A)["items"]
    assert (
        w.other(
            f"/api/hosts/{w.a}/pane-work/{item2['id']}/answer",
            KEY_A,
            {"word": "ok", "binding": binding, "lines": [f"line {SECRET}\x1b[0m\x07"]},
        ).status_code
        == 204
    )
    w.clock.now += 1.6
    shown = w.owner(f"{base}/read").json()["snapshot"]
    assert (
        shown["lines"] == [f"line {SECRET} [0m "] and shown["seq"] == 2
    )  # control characters are gone on the server too
    # the lane changes under the lease (the pane is another now): the view ends before anything more is handed out
    with w.db.write() as conn:
        conn.execute(
            "UPDATE agent_lanes SET pane = 'w1:p7', revision = revision + 1 WHERE agent_id = 'press-lead'"
        )
    assert w.owner(f"{base}/read").status_code == 410
    # a new view; closing it ends it and a read after is 410
    lease2 = w.owner(OPEN).json()["lease"]
    assert (
        w.owner(f"{OPEN}/{lease2}/close").status_code == 204
        and w.owner(f"{OPEN}/{lease2}/read").status_code == 410
    )
    # idle: heartbeats renew the lease but are not owner activity: ten minutes without any and the server ends the view
    # (the heartbeats of those ten minutes are stood in for by pushing the lease's own 20 s expiry out)
    lease3 = w.owner(OPEN).json()["lease"]
    w.clock.now += 10
    assert w.owner(f"{OPEN}/{lease3}/heartbeat").status_code == 204
    chan = w.client.app.state.chl.services["pane_channel"]  # type: ignore[attr-defined]
    chan.leases[lease3].expires += 10_000
    w.clock.now += 585
    w.poll(w.a, KEY_A)  # the host keeps polling
    assert w.owner(f"{OPEN}/{lease3}/heartbeat").status_code == 204  # 595 s: still open
    assert (
        w.owner(f"{OPEN}/{lease3}/activity").status_code == 204
    )  # owner activity: the ten minutes start again
    chan.leases[lease3].expires += 10_000
    w.clock.now += 599
    w.poll(w.a, KEY_A)
    assert w.owner(f"{OPEN}/{lease3}/heartbeat").status_code == 204
    w.clock.now += 2
    w.poll(w.a, KEY_A)
    assert (
        w.owner(f"{OPEN}/{lease3}/heartbeat").status_code == 410
    )  # 601 s without activity: closed (idle)
    # a computer that stops polling: its view ends (30 s without a poll) however often the page renews it
    lease4 = w.owner(OPEN).json()["lease"]
    w.poll(w.a, KEY_A)
    w.clock.now += 19
    assert w.owner(f"{OPEN}/{lease4}/heartbeat").status_code == 204
    w.clock.now += 19
    assert w.owner(f"{OPEN}/{lease4}/heartbeat").status_code == 410
    # sign-out: the owner's session is gone, the next poll of the host finds no lease (and nothing is read)
    w.owner(OPEN)
    with w.db.write() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(SESSION),))
    assert w.poll(w.a, KEY_A) == {"leases": 0, "items": []}
    # the audit: one row to open and one to close each view, with the reads' count; never a screen
    rows = w.db.query(
        "SELECT action, target_id, outcome, evidence FROM audit_entries WHERE action LIKE 'terminal.%' ORDER BY id"
    )
    assert [r["action"] for r in rows].count("terminal.open") == 5
    assert {r["outcome"] for r in rows if r["action"] == "terminal.close"} == {
        "binding_changed",
        "closed",
        "idle",
        "signed_out",
        "host_gone",
    }
    assert SECRET not in json.dumps(
        [dict(r) for r in w.db.query("SELECT * FROM audit_entries")]
    ) and all(r["target_id"] == "press-lead" for r in rows)


def test_the_hosts_own_read_proves_the_lease_and_the_pane_first_cleans_the_screen_and_refuses_an_unknown_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = fake_host()
    sent: list[dict[str, Any]] = []

    class Api:
        host_id = "hs_0123456789AB"
        alive = "ok"

        def request(self, method: str, path: str, body: Any = None, *a: Any, **k: Any) -> Any:
            if path.endswith("/check"):
                return {"word": self.alive}
            sent.append(body)
            return {}

    item = {
        "id": "pw_" + "0" * 16,
        "kind": "read",
        "seq": 1,
        "lease": "pl_" + "A" * 22,
        "agent": "press-lead",
        "host": Api.host_id,
        "session": "s",
        "pane": "w1:p1",
        "revision": 3,
        "program": "claude",
        "instance": None,
        "key": None,
        "text": None,
        "ageMs": 0,
        "ttlMs": 5000,
    }
    # the screen: ANSI and control characters gone, each line cut to 240, only the last 60 lines, the blank tail dropped
    raw = (
        "x" * 300
        + "\nok\x1b[31m red\x1b[0m\x07\n"
        + "\n".join(f"l{n}" for n in range(100))
        + "\n\n\n"
    )
    monkeypatch.setattr(
        cli,
        "run_herdr",
        lambda argv, timeout, max_bytes=None: subprocess.CompletedProcess(argv, 0, raw, ""),
    )
    seen = cli.pane_visible("s", "w1:p1")
    assert (
        seen is not None
        and len(seen) == 60
        and seen[-1] == "l99"
        and all(len(x) <= 240 for x in seen)
        and "\x1b" not in "".join(seen)
    )
    monkeypatch.setattr(
        cli,
        "run_herdr",
        lambda argv, timeout, max_bytes=None: subprocess.CompletedProcess(
            argv, 0, "x" * 300 + "\nok\x1b[31m red\x1b[0m\x07\n\n", ""
        ),
    )
    assert cli.pane_visible("s", "w1:p1") == ["x" * 240, "ok red"]
    api = Api()
    # the pane is proven the agent's before it is read: another pane = binding_changed and NO screen read; an ended lease = nothing read, nothing said
    assert (
        cli.run_pane_read(
            api, item, lambda s, p, t=3.0: ["one", "two"], lambda s, a: {"pane_id": "w1:p1"}
        )
        == "ok"
    )
    assert (
        sent[-1]["word"] == "ok"
        and sent[-1]["lines"] == ["one", "two"]
        and sent[-1]["binding"]["revision"] == 3
    )
    assert (
        cli.run_pane_read(
            api,
            item,
            lambda s, p, t=3.0: pytest.fail("read another pane"),
            lambda s, a: {"pane_id": "w1:p9"},
        )
        == "binding_changed"
        and sent[-1]["lines"] == []
    )
    api.alive = "ended"
    before = len(sent)
    assert (
        cli.run_pane_read(
            api,
            item,
            lambda s, p, t=3.0: pytest.fail("read after the lease ended"),
            lambda s, a: {"pane_id": "w1:p1"},
        )
        == "dropped"
        and len(sent) == before
    )
    # an item that is not a read for THIS machine is never run
    for bad in (
        {**item, "kind": "key"},
        {**item, "host": "hs_AAAAAAAAAAAA"},
        {**item, "extra": 1},
        {**item, "pane": "-x"},
        {k: v for k, v in item.items() if k != "seq"},
        "x",
    ):
        assert cli.pane_item_ok(bad, Api.host_id) is False
    assert cli.pane_item_ok(item, Api.host_id) is True


def test_a_read_older_than_its_ttl_is_never_read_and_never_answered_late() -> None:
    cli = fake_host()
    sent: list[Any] = []

    class Api:
        host_id = "hs_0123456789AB"

        def request(self, method: str, path: str, body: Any = None, *a: Any, **k: Any) -> Any:
            if path.endswith("/check"):
                return {"word": "ok"}
            sent.append(body)
            return {}

    item = {
        "id": "pw_" + "0" * 16,
        "kind": "read",
        "seq": 1,
        "lease": "pl_" + "A" * 22,
        "agent": "press-lead",
        "host": Api.host_id,
        "session": "s",
        "pane": "w1:p1",
        "revision": 3,
        "program": "claude",
        "instance": None,
        "key": None,
        "text": None,
        "ageMs": 4800,
        "ttlMs": 5000,
    }
    now = [0.0]

    def slow(session: str, pane: str, t: float = 3.0) -> list[str]:
        now[0] += 0.3  # the screen takes 0.3 s to come
        return ["late"]

    listed = lambda s, a: {"pane_id": "w1:p1"}  # noqa: E731
    assert (
        cli.run_pane_read(
            Api(),
            item,
            lambda s, p, t=3.0: pytest.fail("read an old item"),
            listed,
            0.0,
            lambda: 0.3,
        )
        == "dropped"
    )  # 4.8 s + 0.3 s >= 5 s
    assert (
        cli.run_pane_read(Api(), item, slow, listed, 0.0, lambda: now[0]) == "dropped"
        and sent == []
    )  # read in time, but not answered late
    now[0] = 0.0
    assert cli.run_pane_read(
        Api(), {**item, "ageMs": 100}, slow, listed, 0.0, lambda: now[0]
    ) == "ok" and sent[-1]["lines"] == ["late"]
    assert (
        cli.pane_item_ok(item, Api.host_id) is True
        and cli.pane_item_ok({k: v for k, v in item.items() if k != "ttlMs"}, Api.host_id) is False
    )


def test_the_hosts_pane_loop_runs_on_its_own_and_stops_when_it_is_told() -> None:
    cli = fake_host()
    waits: list[float] = []

    class Stop(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            waits.append(timeout or 0.0)
            if len(waits) >= 3:
                self.set()
            return self.is_set()

    answers = iter([1, 1, 0, 0])
    cli.pane_loop(object(), Stop(), 10.0, lambda api, stop: next(answers))
    assert waits == [
        2.0,
        2.0,
        10.0,
    ]  # every 2 s while a lease is open, the base interval otherwise, and it ends on `stop`
    assert (
        "watch_once" not in cli.pane_loop.__code__.co_names
    )  # not tied to the loop of lead starts and host tasks


def test_a_second_tab_is_refused_unless_the_owner_takes_over_and_the_first_view_is_told_why(
    world: World,
) -> None:
    w = world
    first = w.owner(OPEN).json()["lease"]
    refused = w.owner(OPEN)
    assert (
        refused.status_code == 409
        and refused.json()["error"]["detail"]["reason"] == "open_elsewhere"
    )
    assert "already open in another tab or window" in refused.json()["error"]["message"]
    assert (
        w.owner(f"{OPEN}/{first}/read").status_code == 200
    )  # the first view was not touched by the refused open
    w.client.cookies.clear()
    w.client.cookies.set(SESSION_COOKIE, SESSION)
    took = w.client.post(OPEN, json={"takeOver": True}, headers={"origin": w.origin})
    assert took.status_code == 201 and took.json()["lease"] != first
    gone = w.owner(f"{OPEN}/{first}/read")
    assert (
        gone.status_code == 410 and gone.json()["error"]["detail"]["reason"] == "taken_over"
    )  # the first view is told why
    assert (
        w.db.query_one("SELECT outcome FROM audit_entries WHERE action = 'terminal.close'")[
            "outcome"
        ]
        == "taken_over"
    )


def test_time_alone_drops_views_and_old_reads_and_a_stale_answer_is_refused(world: World) -> None:
    w = world
    state = w.client.app.state.chl  # type: ignore[attr-defined]
    chan = state.services["pane_channel"]
    # the API's own timer (no request calls anything): an expired view, and a disabled computer's view, are gone with their snapshot
    lease = w.owner(OPEN).json()["lease"]
    w.owner(f"{OPEN}/{lease}/read")
    w.clock.now += 25
    pane_service.sweep(state)
    assert (
        chan.leases == {}
        and w.db.query_one("SELECT outcome FROM audit_entries WHERE action = 'terminal.close'")[
            "outcome"
        ]
        == "expired"
    )
    w.owner(OPEN)
    with w.db.write() as conn:
        conn.execute("UPDATE hosts SET disabled = 1 WHERE id = ?", (w.a,))
    pane_service.sweep(state)
    assert chan.leases == {}
    with w.db.write() as conn:
        conn.execute("UPDATE hosts SET disabled = 0 WHERE id = ?", (w.a,))
    # a read the host claimed and never answered is dropped after its own 5 s: the next ask queues another, which the host is handed
    lease = w.owner(OPEN).json()["lease"]
    w.owner(f"{OPEN}/{lease}/read")
    [lost] = w.poll(w.a, KEY_A)["items"]
    w.clock.now += 6
    assert w.owner(f"{OPEN}/{lease}/heartbeat").status_code == 204
    assert w.owner(f"{OPEN}/{lease}/read").status_code == 200
    [again] = w.poll(w.a, KEY_A)["items"]
    assert again["id"] != lost["id"] and again["ageMs"] == 0 and again["ttlMs"] == 5000
    # a late answer after the lane changed is refused: the old pane is not shown
    with w.db.write() as conn:
        conn.execute(
            "UPDATE agent_lanes SET pane = 'w1:p9', revision = revision + 1 WHERE agent_id = 'press-lead'"
        )
    binding = {k: again[k] for k in ("lease", "agent", "host", "session", "pane", "revision")}
    binding["instance"] = {"pid": 4242, "start": "boot:777"}
    assert (
        w.other(
            f"/api/hosts/{w.a}/pane-work/{again['id']}/answer",
            KEY_A,
            {"word": "ok", "binding": binding, "lines": ["old pane"]},
        ).status_code
        == 404
    )
    assert chan.leases == {}


def test_two_herdr_sessions_on_one_computer_do_not_share_a_read_budget(world: World) -> None:
    w = world
    with (
        w.db.write() as conn
    ):  # a second agent on the SAME computer with the SAME pane id in ANOTHER session
        conn.execute(
            "UPDATE agent_lanes SET host_id = ?, pane = 'w1:p1', session = 's2' WHERE agent_id = 'wiki-lead'",
            (w.a,),
        )
    one = w.owner(OPEN).json()["lease"]
    two = w.owner("/api/agents/wiki-lead/terminal").json()["lease"]
    assert w.owner(f"{OPEN}/{one}/read").status_code == 200
    w.poll(w.a, KEY_A)
    w.clock.now += 0.2
    assert (
        w.owner("/api/agents/wiki-lead/terminal/" + two + "/read").status_code == 200
    )  # not throttled by the other session's read of the same pane id


def test_contract_the_hosts_real_parser_and_answers_meet_the_servers_real_json_and_models(
    world: World,
) -> None:
    """Slice B has ONE message from the server to the host (the work item of the poll, and the word of the lease check) and ONE from the host
    to the server (the answer: ok / binding_changed / no_pane); no send exists yet. Nothing here is a hand-made dict: the item is the JSON the
    route sent, handed to the host's parser, and the host's own answer body goes to the route's model. Renaming a key on either side fails."""
    cli = fake_host()
    w = world
    lease = w.owner(OPEN).json()["lease"]
    stamp = [0.0]

    class Api:
        host_id = w.a

        def request(self, method: str, path: str, body: Any = None, *a: Any, **k: Any) -> Any:
            w.client.cookies.clear()
            got = w.client.request(
                method,
                path,
                json=body,
                headers={"authorization": f"Bearer {KEY_A}", "origin": w.origin},
            )
            assert got.status_code in (200, 204), (
                path,
                got.text,
            )  # the model accepted the host's JSON
            return got.json() if got.content else {}

    def one(entry: Any, visible: Any, proof: Any, expect: str, bound: bool = False) -> None:
        """A fresh view, one read (two for a bound one): the server's own item into the host's parser, the host's own answer into the server's model."""
        nonlocal lease
        w.owner(f"{OPEN}/{lease}/close")
        lease = w.owner(OPEN).json()["lease"]
        cli.pane_proof = proof
        for n in range(2 if bound else 1):
            w.clock.now += 2
            w.owner(f"{OPEN}/{lease}/read")
            [item] = w.poll(w.a, KEY_A)["items"]  # the route's own JSON
            assert cli.pane_item_ok(item, w.a) is True, item  # the host's own parser takes it
            assert (item["instance"] is None) == (n == 0), (
                item
            )  # the first proof binds; the next item carries it
            assert cli.run_pane_read(Api(), item, visible, entry, 0.0, lambda: stamp[0]) == expect

    here = lambda s, a: {"pane_id": "w1:p1"}  # noqa: E731
    moved = lambda s, a: {"pane_id": "w9:p9"}  # noqa: E731
    nobody = lambda session, pane, agent, kind: None  # noqa: E731
    me = lambda session, pane, agent, kind: dict(PID)  # noqa: E731
    one(here, lambda s, p, t=3.0: ["hello"], me, "ok", bound=True)
    w.clock.now += 2
    assert w.owner(f"{OPEN}/{lease}/read").json()["snapshot"]["lines"] == ["hello"]
    one(moved, lambda s, p, t=3.0: pytest.fail("read"), me, "binding_changed")
    one(here, lambda s, p, t=3.0: None, me, "no_pane")
    one(here, lambda s, p, t=3.0: pytest.fail("read"), nobody, "not_agent")
    ended = [
        r["outcome"]
        for r in w.db.query("SELECT outcome FROM audit_entries WHERE action = 'terminal.close'")
    ]
    assert "not_agent" in ended  # a refused process ends the view with its own fixed reason
    # the model refuses an ok that omits the instance or sends it null (a screen is only said for a proven process)
    w.owner(f"{OPEN}/{lease}/close")
    lease = w.owner(OPEN).json()["lease"]
    w.clock.now += 2
    w.owner(f"{OPEN}/{lease}/read")
    [item] = w.poll(w.a, KEY_A)["items"]
    bare = {k: item[k] for k in ("lease", "agent", "host", "session", "pane", "revision")}
    path = f"/api/hosts/{w.a}/pane-work/{item['id']}/answer"
    for binding in (bare, {**bare, "instance": None}):
        assert (
            w.other(path, KEY_A, {"word": "ok", "binding": binding, "lines": ["x"]}).status_code
            == 422
        )
    # the check word the server sends is the one the host reads: an ended lease is "ended", not "ok"
    assert w.other(f"/api/hosts/{w.a}/pane-work/{lease}/check", KEY_A).json() == {"word": "ok"}
    w.owner(f"{OPEN}/{lease}/close")
    assert w.other(f"/api/hosts/{w.a}/pane-work/{lease}/check", KEY_A).json() == {"word": "ended"}


def test_only_the_same_web_session_can_take_a_view_over(world: World) -> None:
    w = world
    first = w.owner(OPEN).json()["lease"]
    with w.db.write() as conn:  # the same owner on another browser: a second web session
        conn.execute(
            f"INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at) VALUES (?, '{OWNER_ID}', ?, ?, ?)",
            ("t2" * 32, now_iso(), now_iso(), to_iso(utcnow() + timedelta(days=1))),
        )
    chan = w.client.app.state.chl.services["pane_channel"]  # type: ignore[attr-defined]
    with pytest.raises(Exception) as caught:
        chan.open(OWNER_ID, "t2" * 32, "press-lead", w.a, "s", "w1:p1", 1, take_over=True)
    assert getattr(caught.value, "code", None) == "open_elsewhere"
    assert first in chan.leases  # the first view was not ended by the other session


def test_the_age_counts_from_the_poll_request_and_is_checked_before_every_post() -> None:
    cli = fake_host()
    sent: list[Any] = []

    class Api:
        host_id = "hs_0123456789AB"

        def request(self, method: str, path: str, body: Any = None, *a: Any, **k: Any) -> Any:
            if path.endswith("/check"):
                return {"word": "ok"}
            sent.append(body)
            return {}

    item = {
        "id": "pw_" + "0" * 16,
        "kind": "read",
        "seq": 1,
        "lease": "pl_" + "A" * 22,
        "agent": "press-lead",
        "host": Api.host_id,
        "session": "s",
        "pane": "w1:p1",
        "revision": 3,
        "program": "claude",
        "instance": None,
        "key": None,
        "text": None,
        "ageMs": 1000,
        "ttlMs": 5000,
    }
    now = [0.0]

    def slow_entry(s: str, a: str) -> dict[str, Any]:
        now[0] += 4.5  # the lookup is slow: 1 s + 4.5 s > 5 s once it is done
        return {"pane_id": "w9:p9"}  # a refusal word, which must not be said late either

    # the poll was SENT at 0.0 and answered at 1.0 (a slow server): the clock now says 1.0, so the age is 1 + 1 s
    now[0] = 1.0
    assert (
        cli.run_pane_read(Api(), item, lambda s, p, t=3.0: ["x"], slow_entry, 0.0, lambda: now[0])
        == "dropped"
        and sent == []
    )
    ok = lambda s, a: {"pane_id": "w1:p1"}  # noqa: E731
    young = {**item, "ageMs": 3500}
    assert cli.run_pane_read(Api(), young, lambda s, p, t=3.0: ["x"], ok, 0.0, lambda: 1.0) == "ok"
    # the poll left at 0.0 and the answer arrived at 1.6: counted from the SEND it is 3.5 + 1.6 > 5 s; from the arrival it would be 3.5 s
    assert (
        cli.run_pane_read(Api(), young, lambda s, p, t=3.0: ["x"], ok, 0.0, lambda: 1.6)
        == "dropped"
    )
    stop = threading.Event()
    stop.set()
    assert (
        cli.run_pane_read(Api(), item, lambda s, p, t=3.0: ["x"], None, 0.0, lambda: 0.0, stop)
        == "dropped"
    )


def test_two_opens_at_once_cannot_both_win(monkeypatch: pytest.MonkeyPatch) -> None:
    from crewhub_loops.api.errors import ApiError
    from crewhub_loops.domain import pane_channel as module

    queued = []
    results = []

    class Gate:
        """A reentrant lock that runs pending contenders at the first unlock."""

        depth = 0

        def __enter__(self) -> None:
            self.depth += 1

        def __exit__(self, *exc: object) -> None:
            self.depth -= 1
            if self.depth == 0 and queued:
                pending = queued.copy()
                queued.clear()
                for contender in pending:
                    contender()

    chan = PaneChannel(clock=lambda: 1000.0, lock=Gate())

    def attempt() -> None:
        try:
            chan.open(OWNER_ID, "s1", "sample", "hs_a", "s", "w1:p1", 1)
        except ApiError as exc:
            assert exc.code == "open_elsewhere"
            results.append("refused")
        else:
            results.append("won")

    class Contention:
        """Queue two contenders between the duplicate check and the insert."""

        scheduled = False

        def token_urlsafe(self, n: int) -> str:
            # A different caller must be excluded until the lease is visible.
            assert chan.lock.depth > 0
            if not self.scheduled:
                self.scheduled = True
                queued.extend([attempt, attempt])
            return "t" * n

    monkeypatch.setattr(module, "secrets", Contention())
    attempt()
    assert results == ["refused", "refused", "won"] and len(chan.leases) == 1


def test_the_hosts_pane_thread_is_kept_restarted_when_it_dies_and_joined_on_shutdown(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli = fake_host()
    runs: list[int] = []

    def loop(api: Any, stop: threading.Event, interval: float) -> None:
        runs.append(1)
        if len(runs) == 1:
            raise RuntimeError("boom")
        stop.wait(30)  # a healthy loop: it sits until told to stop

    worker = cli.PaneWorker(object(), 10.0, loop)
    worker.start()
    worker.thread.join(2)
    worker.ensure()  # the main loop's look: it died, so it is said and started again
    assert worker.restarts == 1 and worker.thread.is_alive()
    err = capsys.readouterr().err
    assert "thread died: RuntimeError" in err and "starting it again" in err
    thread = worker.thread
    worker.close(2)
    assert worker.stop.is_set() and not thread.is_alive()  # event set, joined
    worker.ensure()
    assert worker.restarts == 1  # not started again once it was told to stop


def test_the_age_of_a_polled_item_counts_from_when_the_poll_was_sent() -> None:
    cli = fake_host()
    clock = [0.0]

    class Time:
        @staticmethod
        def monotonic() -> float:
            return clock[0]

    class Api:
        host_id = "hs_0123456789AB"

        def request(self, method: str, path: str, body: Any = None, *a: Any, **k: Any) -> Any:
            clock[0] += 1.6  # the server was slow to answer
            item = {
                "id": "pw_" + "0" * 16, "kind": "read", "seq": 1, "lease": "pl_" + "A" * 22,
                "agent": "press-lead", "host": self.host_id, "session": "s", "pane": "w1:p1",
                "revision": 3, "program": "claude", "instance": None, "key": None, "text": None, "ageMs": 0, "ttlMs": 5000,
            }  # fmt: skip
            return {"leases": 1, "items": [item]}

    got: list[float] = []
    cli.time = Time  # the host's own clock, faked
    try:
        cli.pane_poll_once(
            Api(), None, lambda api, item, received, stop: got.append(received) or "ok"
        )
    finally:
        import time as real

        cli.time = real
    assert got == [0.0]  # the moment the request LEFT, not the 1.6 s later it came back


# -- slice C: who runs in the pane --------------------------------------------------------------------------------


class FakeFS:
    """An in-memory /proc and file tree for the Linux road: nothing on disk."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {"/proc/sys/kernel/random/boot_id": b"0123abcd-0123-4567\n"}
        self.links: dict[str, str] = {}
        self.symlinks: dict[str, str] = {"/usr/local/bin/claude": "/opt/claude/claude"}
        self.uids: dict[str, int] = {}
        self.pids: list[str] = []
        self.stats = 0
        self.change_after_first = False

    def add(self, pid: int, exe: str, argv: list[str], env: dict[str, str] | list[tuple[str, str]],
            ticks: str = "777", state: str = "S", pgrp: int | None = None, tpgid: int | None = None,
            tty: int = 34816, cwd: str = "/work", uid: int = 1000) -> None:  # fmt: skip
        pgrp = pid if pgrp is None else pgrp
        tpgid = pgrp if tpgid is None else tpgid
        fields = ["1"] * 20 + ["0"] * 5
        fields[0], fields[2], fields[4], fields[5], fields[19] = (
            state,
            str(pgrp),
            str(tty),
            str(tpgid),
            ticks,
        )
        self.files[f"/proc/{pid}/stat"] = f"{pid} (cl (au)de) {' '.join(fields)}".encode()
        pairs = list(env.items()) if isinstance(env, dict) else env
        self.files[f"/proc/{pid}/environ"] = (
            b"\0".join(f"{k}={v}".encode() for k, v in pairs) + b"\0"
        )
        self.files[f"/proc/{pid}/cmdline"] = b"".join(a.encode() + b"\0" for a in argv)
        self.links[f"/proc/{pid}/exe"], self.links[f"/proc/{pid}/cwd"] = exe, cwd
        self.uids[f"/proc/{pid}"] = uid
        if str(pid) not in self.pids:
            self.pids.append(str(pid))

    def read(self, path: str) -> bytes:
        if path.endswith("/stat"):
            self.stats += 1
            if self.change_after_first and self.stats > 2:
                return self.files[path].replace(b" 777 ", b" 888 ")
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def link(self, path: str) -> str:
        return self.links[path]

    def uid(self, path: str) -> int:
        return self.uids[path]

    def names(self, path: str) -> list[str]:
        return list(self.pids)

    def real(self, path: str) -> str:
        return self.symlinks.get(path, path)

    def isfile(self, path: str) -> bool:
        return path in self.files or path in self.symlinks.values()


def test_the_process_proof_refuses_everything_that_is_not_this_agents_program_in_this_agents_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = fake_host()
    fs = FakeFS()
    me = {"CREWHUB_AGENT": "press-lead", "PATH": "/usr/bin"}
    fs.files["/opt/claude/claude"] = b"\x7fELF"  # the native program
    fs.files["/opt/claude/cli.js"] = b"#!/usr/bin/env node\nconsole.log(1)\n"  # a script program
    fs.files["/usr/bin/node"] = b"\x7fELF"

    def proof(
        kind: str = "claude",
        pid: int | None = 4242,
        uid: int = 1000,
        program: str = "/usr/local/bin/claude",
    ) -> Any:
        return cli.real_pane_proof(
            "s", "w1:p1", "press-lead", kind,
            foreground=lambda s, p, t=3.0: pid,
            read=lambda n: cli.read_process(n, fs=fs),
            which=lambda k: program, uid=lambda: uid, fs=fs, darwin=False,
        )  # fmt: skip

    fs.add(4242, "/opt/claude/claude", ["claude", "--model", "m"], me)
    assert proof() == {
        "pid": 4242,
        "start": "0123abcd-0123-4567:777",
    }  # the real executable is the (resolved) program
    fs.add(4242, "/opt/claude/claude", ["claude"], {"PATH": "/usr/bin"})
    assert proof() is None  # no CREWHUB_AGENT
    fs.add(4242, "/opt/claude/claude", ["claude"], {"CREWHUB_AGENT": "reach-lead"})
    assert proof() is None  # another agent's
    fs.add(4242, "/opt/claude/claude", ["claude"], {"CREWHUB_AGENT": "press-lead-2"})
    assert proof() is None  # a name that only starts like it
    fs.add(
        4242,
        "/opt/claude/claude",
        ["claude"],
        [("CREWHUB_AGENT", "press-lead"), ("CREWHUB_AGENT", "press-lead")],
    )
    assert proof() is None  # twice: ambiguous
    fs.add(4242, "/usr/bin/vim", ["vim"], me)
    assert proof() is None  # not the agent program, whatever the environment says
    fs.add(4242, "/usr/bin/vim", ["claude"], me)
    assert proof() is None  # a process that only CALLS itself claude
    # P1: a script program run by its interpreter: the real interpreter AND the script as the first non-option argument
    js = "/opt/claude/cli.js"
    fs.add(4242, "/usr/bin/node", ["node", js], me)
    assert proof(program=js) is not None
    fs.add(4242, "/usr/bin/node", ["node", "--inspect", js], me)
    assert proof(program=js) is None  # no option before the script, whatever it is
    fs.add(4242, "/usr/bin/node", ["node", "--title", "x", js], me)
    assert proof(program=js) is None  # an option with a value in front of the script
    fs.add(4242, "/usr/bin/node", ["", "/tmp/helper.js", js], me)
    assert proof(program=js) is None  # an EMPTY argv[0] must not shift the helper out of the way
    fs.add(4242, "/usr/bin/node", ["node", "", js], me)
    assert proof(program=js) is None  # an empty entry before the script
    fs.add(4242, "/usr/bin/node", ["node", js], me)
    fs.files["/proc/4242/cmdline"] = (
        b"node\0" + js.encode() + b"\0x"
    )  # no trailing NUL: cut short or ambiguous
    assert proof(program=js) is None
    fs.add(4242, "/usr/bin/node", ["node", js, "--inspect"], me)
    assert proof(program=js) is not None  # options after the script are the script's own
    fs.add(4242, "/usr/bin/node", ["node", "cli.js"], me, cwd="/opt/claude")
    assert proof(program=js) is not None  # relative to the process's own folder
    fs.add(4242, "/usr/bin/node", ["node", "helper.js", js], me)
    assert proof(program=js) is None  # the agent's script only as an ARGUMENT of another script
    fs.add(4242, "/usr/bin/node", ["node", "--require", "x.js", js], me)
    assert proof(program=js) is None  # an option with a value hides which script runs: refused
    fs.add(4242, "/tmp/node", ["node", js], me)
    assert proof(program=js) is None  # not the interpreter the script's first line names
    fs.add(4242, "/usr/bin/node", ["node"], me)
    assert proof(program=js) is None  # no script at all
    fs.add(4242, "/opt/claude/claude", ["claude"], me, state="Z")
    assert proof() is None  # a zombie
    fs.add(4242, "/opt/claude/claude", ["claude"], me)
    assert proof(uid=1001) is None  # a process of another user
    assert proof(kind="vim") is None and proof(program="") is None  # a kind nobody knows
    assert (
        proof(pid=None) is None and proof(pid=999) is None
    )  # no foreground process; a process that is not there
    fs.add(
        4243, "/opt/claude/claude", ["claude"], me, pgrp=4242, tpgid=4242
    )  # a second member of the foreground group
    assert proof() is None
    fs.pids.remove("4243")
    fs.add(4242, "/opt/claude/claude", ["claude"], me, pgrp=4242, tpgid=99)
    assert proof() is None  # not in its terminal's foreground group
    fs.add(4242, "/opt/claude/claude", ["claude"], me, tty=0)
    assert proof() is None  # no terminal
    fs.add(4242, "/opt/claude/claude", ["claude"], me)
    fs.change_after_first, fs.stats = True, 0
    assert proof() is None  # the process changed while it was read
    fs.change_after_first = False
    del fs.files["/proc/4242/environ"]
    assert proof() is None  # an environ that cannot be read
    # herdr listing more than one foreground process: no pick
    two = {"result": {"process_info": {"foreground_processes": [{"pid": 4242}, {"pid": 4243}]}}}
    monkeypatch.setattr(cli, "herdr_call", lambda session, args: two)
    assert cli.pane_foreground_pid("s", "w1:p1") is None
    one = {"result": {"process_info": {"foreground_processes": [{"pid": 4242}]}}}
    monkeypatch.setattr(cli, "herdr_call", lambda session, args: one)
    assert cli.pane_foreground_pid("s", "w1:p1") == 4242


def test_a_macos_host_refuses_the_agents_identity_with_one_sentence(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli = fake_host()
    got = cli.real_pane_proof(
        "s",
        "w1:p1",
        "press-lead",
        "claude",
        foreground=lambda s, p, t=3.0: pytest.fail("read"),
        darwin=True,
    )
    assert got is None
    assert "the agent's identity cannot be proven on macOS yet (CL-547)" in capsys.readouterr().err


def run_item(
    cli: Any, item: dict[str, Any], proofs: list[Any], entry: Any = None
) -> tuple[str, list[Any], list[str]]:
    """run_pane_read with a proof that answers from a list (one per call), a pane that is the agent's, and a recording api."""
    sent: list[Any] = []
    read: list[str] = []
    seen = iter(proofs)

    class Api:
        host_id = item["host"]

        def request(self, method: str, path: str, body: Any = None, *a: Any, **k: Any) -> Any:
            if path.endswith("/check"):
                return {"word": "ok"}
            sent.append(body)
            return {}

    def screen(s: str, p: str, t: float = 3.0) -> list[str]:
        read.append(p)
        return ["screen"]

    word = cli.run_pane_read(
        Api(), item, screen, entry or (lambda s, a: {"pane_id": item["pane"]}), 0.0, lambda: 0.0,
        None, lambda s, p, a, k: next(seen),
    )  # fmt: skip
    return word, sent, read


def test_a_reused_pid_or_a_changed_process_is_refused_before_the_read_and_again_before_the_result() -> (
    None
):
    cli = fake_host()
    item = {
        "id": "pw_" + "0" * 16, "kind": "read", "seq": 1, "lease": "pl_" + "A" * 22,
        "agent": "press-lead", "host": "hs_0123456789AB", "session": "s", "pane": "w1:p1",
        "revision": 3, "program": "claude", "instance": None, "key": None, "text": None, "ageMs": 0, "ttlMs": 5000,
    }  # fmt: skip
    mine = {"pid": 4242, "start": "boot:777"}
    word, sent, read = run_item(
        cli, item, [mine, mine]
    )  # the first proof binds the view, and the result says which
    assert word == "ok" and sent[-1]["binding"]["instance"] == mine and read == ["w1:p1"]
    bound = {**item, "instance": mine}
    assert run_item(cli, bound, [mine, mine])[0] == "ok"
    reused = {"pid": 4242, "start": "boot:9999"}  # the pid is the same, the process is another one
    word, sent, read = run_item(cli, bound, [reused])
    assert word == "binding_changed" and read == [] and sent[-1]["lines"] == []  # nothing read
    assert sent[-1]["binding"]["instance"] == mine  # said against the binding the view has
    word, sent, read = run_item(cli, bound, [None])  # unreadable, foreign, another program or agent
    assert word == "not_agent" and read == [] and sent[-1]["lines"] == []
    word, sent, read = run_item(cli, bound, [mine, reused])  # it changed while the screen was read
    assert (
        word == "binding_changed"
        and read == ["w1:p1"]
        and all(x["word"] != "ok" and x["lines"] == [] for x in sent)
    )
    word, sent, read = run_item(cli, bound, [mine, None])
    assert word == "not_agent" and all(
        x["lines"] == [] for x in sent
    )  # the screen that was read is never posted
    assert cli.pane_item_ok({**item, "instance": {"pid": 4242}}, item["host"]) is False
    assert cli.pane_item_ok({**item, "program": "rm"}, item["host"]) is False


def test_the_server_binds_the_instance_once_and_rejects_a_result_with_another() -> None:
    clock = [1000.0]
    chan = PaneChannel(clock=lambda: clock[0])
    lease = chan.open(OWNER_ID, "t1", "press-lead", "hs_a", "s", "w1:p1", 3, program="claude")
    mine = {"pid": 4242, "start": "boot:777"}

    def read(binding_instance: Any, word: str = "ok") -> None:
        clock[0] += 2
        chan.read(lease)
        chan.heartbeat(lease)
        [(work, _)] = chan.poll("hs_a")[1]
        echo = {
            "lease": lease.id, "agent": "press-lead", "host": "hs_a", "session": "s",
            "pane": "w1:p1", "revision": 3, "instance": binding_instance,
        }  # fmt: skip
        chan.answer("hs_a", work.id, echo, word, ["x"], "now")

    read(None, "binding_changed")  # no instance is bound by a refusal ...
    assert lease.ended == "binding_changed" and lease.instance is None
    lease = chan.open(OWNER_ID, "t1", "press-lead", "hs_a", "s", "w1:p1", 3, program="claude")
    read(None)  # an ok that names no instance is no proven screen: dropped, binds nothing
    assert lease.snapshot is None and lease.instance is None
    read(mine)  # ... the first ok result binds it
    assert lease.instance == mine and lease.snapshot is not None
    lease.snapshot = None
    read(
        {"pid": 4242, "start": "boot:9999"}
    )  # another start time: the result is dropped, not shown
    assert lease.snapshot is None and lease.instance == mine
    read(None)  # an echo without the instance is another binding too
    assert lease.snapshot is None
    read(mine)
    assert lease.snapshot is not None
    read(mine, "not_agent")
    assert lease.ended == "not_agent"


# -- slice D: keys, one text line, "Enable input", guarded() ---------------------------------------------------------

BAD_LINES = [
    "", "x" * 201, "a\nb", "a\tb", "a\x1bb", "a\x7fb", "a\x85b", "!ls", "-rf", "   ",
    "a\u200bb", "a\xa0b", "a\u2028b", "a\ud800b", "a\ue000b", "a\u0378b",
]  # fmt: skip
GOOD_LINES = ["/compact", "yes please", "héllo wörld ✓", "x" * 200, "a !b -c"]


def send_item(kind: str, value: str, **change: Any) -> dict[str, Any]:
    return {
        "id": "pw_" + "1" * 16, "kind": kind, "seq": 0, "lease": "pl_" + "A" * 22,
        "agent": "press-lead", "host": "hs_0123456789AB", "session": "s", "pane": "w1:p1",
        "revision": 3, "program": "claude", "instance": dict(PID),
        "key": value if kind == "key" else None, "text": value if kind == "text" else None,
        "ageMs": 0, "ttlMs": 10000, **change,
    }  # fmt: skip


class SendWorld:
    """The host side of a send with a fake clock, fake herdr, fake server: every call is recorded in order."""

    def __init__(self, cli: Any) -> None:
        self.cli, self.now, self.log = cli, [0.0], []
        self.check_takes = 0.0  # what each lease check costs on the clock
        self.identity_takes = 0.0  # what the identity proof's I/O costs
        self.press_takes = 0.0  # what a press costs
        self.check_words: list[str] = []  # the words the next lease checks answer (then ok)
        self.posted: list[Any] = []
        world = self

        class Api:
            host_id = "hs_0123456789AB"

            def request(self, method: str, path: str, body: Any = None, *a: Any, **k: Any) -> Any:
                if "/check" in path:
                    world.log.append(("check", k.get("timeout")))
                    world.now[0] += world.check_takes
                    return {"word": world.check_words.pop(0) if world.check_words else "ok"}
                world.posted.append(body)
                return {}

        self.api = Api()

    def entry(self, session: str, agent: str) -> dict[str, Any]:
        self.now[0] += self.identity_takes
        self.log.append(("identity", None))
        return {"pane_id": "w1:p1"}

    def call(self, session: str, args: list[str], timeout: float = 30.0) -> None:
        self.now[0] += self.press_takes
        self.log.append(("herdr", (args[1], args[3], round(timeout, 2))))

    def run(self, item: dict[str, Any]) -> str:
        return self.cli.run_pane_send(
            self.api, item, self.entry, 0.0, lambda: self.now[0], None, lambda s, p, a, k: dict(PID), self.call, self.visible
        )  # fmt: skip

    def visible(self, session: str, pane: str, timeout: float = 3.0) -> list[str]:
        self.log.append(("read", round(timeout, 2)))
        return [
            "a shell prompt"
        ]  # a pane that shows no dialog: the guard reads it right before a plain press

    def presses(self) -> list[Any]:
        return [x for x in self.log if x[0] == "herdr"]


def test_a_slow_identity_proof_after_an_ok_check_never_presses_and_with_budget_left_it_does() -> (
    None
):
    cli = fake_host()
    # the lease check answers ok at 9.5 s of the item's 10 s (it had waited 9.4 s when the host claimed it), the identity proof then takes 2 s
    w = SendWorld(cli)
    w.check_takes, w.identity_takes = 0.1, 2.0
    assert w.run(send_item("key", "Enter", ageMs=9400)) == "refused"
    assert w.presses() == []  # NO send-keys / send-text reaches herdr
    assert w.posted[-1]["word"] == "refused" and w.posted[-1]["lines"] == []
    # the same, with budget left (it had waited 4.4 s): the key IS sent, bounded to min(3 s, what is left)
    w = SendWorld(cli)
    w.check_takes, w.identity_takes = 0.1, 2.0
    assert w.run(send_item("key", "Escape", ageMs=4400)) == "sent"
    assert w.presses() == [("herdr", ("send-keys", "esc", 3.0))]  # `esc`: herdr's own Escape
    assert w.posted[-1]["word"] == "sent"
    # a short rest bounds the dispatch: 0.4 s left after the final check
    w = SendWorld(cli)
    w.check_takes = 0.1
    assert w.run(send_item("key", "Tab", ageMs=9400)) == "sent"
    assert w.presses() == [("herdr", ("send-keys", "Tab", 0.4))]
    # a text line: the text is typed, then ONE Enter behind its own checks; the budget runs out between them
    w = SendWorld(cli)
    w.check_takes, w.press_takes = 0.1, 0.7
    assert w.run(send_item("text", "/compact", ageMs=9000)) == "refused"
    assert [x[1][0] for x in w.presses()] == ["send-text"]  # typed, never submitted
    w = SendWorld(cli)
    assert w.run(send_item("text", "/compact")) == "sent"
    assert [x[1][0] for x in w.presses()] == ["send-text", "send-keys"]
    assert sum(1 for x in w.log if x[0] == "check") == 4  # two checks for each of the two presses
    assert all(x[1] == 2.0 for x in w.log if x[0] == "check")  # each with a 2 s timeout
    # an item already past its budget does nothing, and a bad line is `bad_values`, nothing run
    w = SendWorld(cli)
    assert w.run(send_item("key", "y", ageMs=10000)) == "dropped" and w.log == []
    assert w.run(send_item("text", "!ls")) == "bad_values" and w.presses() == []
    # another process in the pane: refused with the end word, nothing pressed
    w = SendWorld(cli)
    word = cli.run_pane_send(
        w.api,
        send_item("key", "n"),
        w.entry,
        0.0,
        lambda: w.now[0],
        None,
        lambda s, p, a, k: None,
        w.call,
        w.visible,
    )
    assert word == "not_agent" and w.presses() == []


def test_a_send_needs_enable_input_and_every_line_is_checked_on_both_ends(world: World) -> None:
    cli = fake_host()
    w = world
    lease = w.owner(OPEN).json()["lease"]
    base = f"{OPEN}/{lease}"

    def post(path: str, body: Any) -> Any:
        w.client.cookies.clear()
        w.client.cookies.set(SESSION_COOKIE, SESSION)
        return w.client.post(f"{base}/{path}", json=body, headers={"origin": w.origin})

    assert post("key", {"key": "Enter"}).status_code == 409  # input is off
    assert post("key", {"key": "Enter"}).json()["error"]["code"] == "control_off"
    assert post("input", {}).status_code == 204
    assert (
        post("key", {"key": "Enter"}).json()["error"]["code"] == "not_ready"
    )  # nothing proven yet
    # a proven read binds the instance
    w.clock.now += 2
    w.owner(f"{base}/read")
    [item] = w.poll(w.a, KEY_A)["items"]
    cli.run_pane_read(
        SendApi(w),
        item,
        lambda s, p, t=3.0: ["x"],
        lambda s, a: {"pane_id": "w1:p1"},
        0.0,
        lambda: 0.0,
    )
    w.clock.now += 2
    assert w.owner(f"{base}/read").json()["input"] is True
    assert post("key", {"key": "Delete"}).status_code == 400 and post("key", {}).status_code == 400
    for bad in BAD_LINES:
        if "\ud800" not in bad:  # (a lone surrogate cannot even be encoded as JSON)
            assert post("text", {"text": bad}).status_code == 400, repr(bad)
        assert cli.pane_text_problem(bad) is True, repr(bad)
    for good in GOOD_LINES:
        assert cli.pane_text_problem(good) is False, repr(good)
    assert post("text", {"text": "/compact", "extra": 1}).status_code == 400
    # the next view starts read-only again; other sessions and agent keys cannot tap or send
    w.owner(f"{base}/close")
    again = w.owner(OPEN).json()["lease"]
    w.clock.now += 2
    assert post.__name__ and w.owner(f"{OPEN}/{again}/read").json()["input"] is False
    for key in (AGENT_KEY, KEY_A):
        assert w.other(f"{OPEN}/{again}/input", key).status_code == 403
        assert w.other(f"{OPEN}/{again}/key", key, {"key": "Enter"}).status_code == 403
    assert w.db.query_one("SELECT 1 FROM audit_entries WHERE action = 'terminal.input_on'")


class SendApi:
    """A host api that talks to the real routes of the test server with the host key."""

    def __init__(self, w: "World") -> None:
        self.w, self.host_id = w, w.a

    def request(self, method: str, path: str, body: Any = None, *a: Any, **k: Any) -> Any:
        w = self.w
        w.client.cookies.clear()
        got = w.client.request(
            method,
            path,
            json=body,
            headers={"authorization": f"Bearer {KEY_A}", "origin": w.origin},
        )
        assert got.status_code in (200, 204, 404, 409), (path, got.text)
        if got.status_code >= 400:
            raise load_crewhub().CliError("refused", 1, None, got.status_code)
        return got.json() if got.content else {}


def test_contract_the_send_items_and_the_hosts_answers_cross_the_wire_unchanged(
    world: World,
) -> None:
    """Server -> host: the real poll JSON of a key item and a text item (and the check with `?work=`) into the host's parser and runner.
    Host -> server: the host's real answer JSON (sent / refused / bad_values / not_agent) into the server's model. A renamed key fails."""
    cli = fake_host()
    w = world
    secret = "Secret-line-" + SECRET
    lease = w.owner(OPEN).json()["lease"]
    base = f"{OPEN}/{lease}"
    api = SendApi(w)
    # bind the instance with a real read, through the host's own poll loop (which sends its boot token)
    w.clock.now += 2
    w.owner(f"{base}/read")
    assert (
        cli.pane_poll_once(
            api,
            None,
            lambda a, i, **k: cli.run_pane_read(
                a,
                i,
                lambda s, p, t=3.0: ["x"],
                lambda s, a2: {"pane_id": "w1:p1"},
                k["received"],
                lambda: k["received"],
            ),
        )
        == 1
    )  # noqa: E501

    def post(path: str, body: Any) -> Any:
        w.client.cookies.clear()
        w.client.cookies.set(SESSION_COOKIE, SESSION)
        return w.client.post(f"{base}/{path}", json=body, headers={"origin": w.origin})

    assert post("input", {}).status_code == 204
    pressed: list[Any] = []

    def herdr(session: str, args: list[str], timeout: float = 30.0) -> None:
        pressed.append(args[1:])

    def send_one(path: str, body: Any, **change: Any) -> str:
        w.clock.now += 2
        assert post(path, body).status_code == 204
        [item] = w.poll(w.a, KEY_A)["items"]  # the route's own JSON
        assert cli.pane_item_ok(item, w.a) is True, item
        assert item["ttlMs"] == 10000 and item["instance"] == PID
        return str(
            cli.run_pane_send(
                api,
                item,
                lambda s, a: {"pane_id": "w1:p1"},
                0.0,
                lambda: 0.0,
                None,
                lambda *x: change.get("proof", PID),
                herdr,
                lambda s, p, t=3.0: ["a shell prompt"],
            )
        )

    assert send_one("key", {"key": "Escape"}) == "sent"
    assert send_one("text", {"text": secret}) == "sent"
    assert pressed == [
        ["send-keys", "w1:p1", "esc"],
        ["send-text", "w1:p1", secret],
        ["send-keys", "w1:p1", "Enter"],
    ]
    # the words that end the view cross the wire too
    assert send_one("key", {"key": "n"}, proof=None) == "not_agent"
    assert w.owner(f"{base}/read").status_code == 410
    rows = w.db.query(
        "SELECT action, outcome, evidence FROM audit_entries WHERE action IN ('terminal.key', 'terminal.text') ORDER BY id"
    )
    assert [(r["action"], r["outcome"]) for r in rows] == [
        ("terminal.key", "sent"),
        ("terminal.text", "sent"),
        ("terminal.key", "refused"),
    ]
    assert json.loads(rows[0]["evidence"]) == {"word": "Escape"} and json.loads(
        rows[1]["evidence"]
    ) == {"length": len(secret)}
    everything = json.dumps([dict(r) for r in w.db.query("SELECT * FROM audit_entries")])
    assert secret not in everything and SECRET not in everything  # a text line is in no audit row


def test_a_send_is_dropped_after_ten_seconds_cancelled_by_the_end_of_the_view_and_by_a_new_host_process(
    world: World,
) -> None:
    w = world
    lease = w.owner(OPEN).json()["lease"]
    chan = w.client.app.state.chl.services["pane_channel"]  # type: ignore[attr-defined]
    chan.leases[lease].instance = dict(PID)

    def post(path: str, body: Any) -> Any:
        w.client.cookies.clear()
        w.client.cookies.set(SESSION_COOKIE, SESSION)
        return w.client.post(f"{OPEN}/{lease}/{path}", json=body, headers={"origin": w.origin})

    def poll(boot: str) -> Any:
        w.client.cookies.clear()
        return w.client.post(
            f"/api/hosts/{w.a}/pane-work",
            json={"boot": boot},
            headers={"authorization": f"Bearer {KEY_A}"},
        ).json()

    post("input", {})
    assert post("key", {"key": "Enter"}).status_code == 204
    assert (
        post("key", {"key": "Enter"}).json()["error"]["code"] == "send_busy"
    )  # one open send per lease
    w.clock.now += 11  # past the 10 s: never run, never re-queued
    w.poll(w.a, KEY_A)
    assert chan.leases[lease].send is None and w.poll(w.a, KEY_A)["items"] == []
    # a claimed send: the check says ok only with input on and the item the lease's own; a foreign binding is dropped
    w.clock.now += 2
    poll("bootaaaaaaaa")
    assert post("key", {"key": "Up"}).status_code == 204
    [mine] = poll("bootaaaaaaaa")["items"]
    check = f"/api/hosts/{w.a}/pane-work/{lease}/check"
    chan.leases[lease].input = False
    assert w.other(check, KEY_A, {"work": mine["id"]}).json()["word"] == "ended"
    chan.leases[lease].input = True
    assert w.other(check, KEY_A, {"work": mine["id"]}).json()["word"] == "ok"
    assert w.other(check, KEY_A, {"work": "pw_" + "0" * 16}).json()["word"] == "ended"
    foreign = {
        k: mine[k] for k in ("lease", "agent", "host", "session", "pane", "revision", "instance")
    }
    foreign["pane"] = "w9:p9"
    answer = f"/api/hosts/{w.a}/pane-work/{mine['id']}/answer"
    assert w.other(answer, KEY_A, {"word": "sent", "binding": foreign}).status_code == 204
    assert chan.leases[lease].send is None and lease in chan.leases  # dropped, the view lives
    # claimed, then the host process restarts (a new boot token): the send is cancelled, an answer finds nothing
    w.clock.now += 2
    poll("bootaaaaaaaa")
    assert post("key", {"key": "Down"}).status_code == 204
    [item] = poll("bootaaaaaaaa")["items"]
    assert poll("bootbbbbbbbb")["items"] == [] and chan.leases[lease].send is None
    binding = {
        k: item[k] for k in ("lease", "agent", "host", "session", "pane", "revision", "instance")
    }
    gone = w.other(
        f"/api/hosts/{w.a}/pane-work/{item['id']}/answer",
        KEY_A,
        {"word": "sent", "binding": binding},
    )
    assert gone.status_code == 404
    # the end of the view cancels a queued send
    w.clock.now += 2
    assert post("key", {"key": "Up"}).status_code == 204
    w.owner(f"{OPEN}/{lease}/close")
    outcomes = [
        r["outcome"]
        for r in w.db.query(
            "SELECT outcome FROM audit_entries WHERE action = 'terminal.key' ORDER BY id"
        )
    ]
    assert outcomes == ["expired", "dropped", "cancelled", "cancelled"]


def test_a_read_goes_through_the_same_guard_as_a_press(world: World) -> None:
    cli = fake_host()
    seen: list[float] = []

    def visible(session: str, pane: str, timeout: float = 10.0) -> list[str]:
        seen.append(round(timeout, 2))
        return ["screen"]

    def read(w: SendWorld, age: int = 0) -> str:
        return cli.run_pane_read(
            w.api, send_item("read", "", ageMs=age, ttlMs=5000, instance=dict(PID)), visible, w.entry,
            0.0, lambda: w.now[0], None, lambda s, p, a, k: dict(PID),
        )  # fmt: skip

    w = SendWorld(cli)
    assert read(w) == "ok" and seen == [3.0]  # the read is bounded to min(3 s, what is left)
    assert [x[1] for x in w.log if x[0] == "check"] == [
        2.0,
        2.0,
    ]  # two checks, each with the 2 s timeout (not 30 s)
    # the lease check answers ok at ~4.5 s of the read's 5 s, the identity proof then takes 2 s: NOTHING is read
    seen.clear()
    w = SendWorld(cli)
    w.check_takes, w.identity_takes = 0.1, 2.0
    assert read(w, age=4400) == "dropped" and seen == [] and w.posted == []
    # a view closed (or signed out) during the identity proof: the FINAL check says ended, nothing is read
    w = SendWorld(cli)
    w.check_words = ["ok", "ended"]
    assert read(w) == "dropped" and seen == [] and w.posted == []
    # a short rest bounds the read
    w = SendWorld(cli)
    w.check_takes = 0.1
    assert read(w, age=4400) == "ok" and seen == [0.4]


def test_enable_input_is_on_only_after_its_audit_row_committed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = world
    lease = w.owner(OPEN).json()["lease"]
    chan = w.client.app.state.chl.services["pane_channel"]  # type: ignore[attr-defined]
    chan.leases[lease].instance = dict(PID)
    real = pane_service.write_tx
    calls = [0]

    def failing(db: Any, actor: Any) -> Any:
        calls[0] += 1
        if calls[0] == 1:
            raise RuntimeError("the audit write failed")
        return real(db, actor)

    def tap() -> Any:
        w.client.cookies.clear()
        w.client.cookies.set(SESSION_COOKIE, SESSION)
        return w.client.post(f"{OPEN}/{lease}/input", json={}, headers={"origin": w.origin})

    monkeypatch.setattr(pane_service, "write_tx", failing)
    with pytest.raises(RuntimeError):
        tap()
    assert chan.leases[lease].input is False  # no audit row, so input stays off
    w.clock.now += 2
    assert w.db.query_one("SELECT 1 FROM audit_entries WHERE action = 'terminal.input_on'") is None
    assert tap().status_code == 204  # a retry records it, and only then turns it on
    assert chan.leases[lease].input is True
    assert (
        w.db.query_one("SELECT 1 FROM audit_entries WHERE action = 'terminal.input_on'") is not None
    )


def test_a_failed_audit_commit_keeps_every_pending_record_for_the_next_flush(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = world
    state = w.client.app.state.chl  # type: ignore[attr-defined]
    lease = w.owner(OPEN).json()["lease"]
    chan = state.services["pane_channel"]
    chan.leases[lease].instance = dict(PID)
    chan.enable_input(chan.leases[lease])
    held = chan.leases[lease]
    # three finished sends and then the end of the view: four records, none committed yet
    for n, outcome in enumerate(("sent", "refused", "expired")):
        w.clock.now += 2
        chan.send(held, "key" if n < 2 else "text", "Enter" if n < 2 else "hello")
        chan._finish_send(held, outcome)
    chan.close(held)
    real = pane_service.write_tx
    calls = [0]

    def failing_once(db: Any, actor: Any) -> Any:
        calls[0] += 1
        if calls[0] == 2:  # the FIRST row commits, the second one fails
            raise RuntimeError("the audit write failed")
        return real(db, actor)

    monkeypatch.setattr(pane_service, "write_tx", failing_once)
    with pytest.raises(RuntimeError):
        pane_service._flush(state, chan)
    assert len(chan.pending_sends()) == 2 and len(chan.pending_ended()) == 1  # the rest is kept
    pane_service._flush(state, chan)  # the next flush finds the rest
    rows = w.db.query(
        "SELECT action, outcome, evidence FROM audit_entries WHERE action LIKE 'terminal.%' ORDER BY id"
    )
    got = [(r["action"], r["outcome"]) for r in rows if r["action"] != "terminal.open"]
    assert got == [
        ("terminal.key", "sent"),
        ("terminal.key", "refused"),
        ("terminal.text", "expired"),
        ("terminal.close", "closed"),
    ]  # every row, once
    assert chan.pending_sends() == [] and chan.pending_ended() == []
