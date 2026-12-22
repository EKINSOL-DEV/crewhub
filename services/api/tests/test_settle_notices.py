"""CL-925: an operator settles the waiting ordinary comments and mentions of one agent without delivery, and a postman lane beside a watcher
in direct mode never delivers one notice twice. The real app in memory (one for the module), every notice made by the product's own routes;
the watcher and `deliver next` are the real code, only herdr (the typing) is a fake."""

import argparse
from collections.abc import Callable, Iterator
from datetime import timedelta
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import crewhub as cli
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import deliveries
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso, utcnow
from owner_id import OWNER_ID

ROOT = Path(__file__).resolve().parents[3]
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
LEAD = Principal(
    id="press-lead", kind="agent", display_name="press-lead", via="key", agent_role="lead"
)
POSTMAN = Principal(
    id="postman", kind="agent", display_name="postman", via="key", agent_role="router"
)


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    tmp = tmp_path_factory.mktemp("settle")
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
        yield c


@pytest.fixture(autouse=True)
def empty_queue(client: TestClient) -> None:
    """Each test starts with nothing waiting (the app is the module's)."""
    with client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE deliveries SET state = 'forwarded'")


def call(client: TestClient, who: Principal, method: str, path: str, body: Any = None) -> Any:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who
    got = client.request(method, f"/api{path}", json=body)
    assert got.status_code < 300, (path, got.status_code, got.text[:300])
    return got.json() if got.content else None


def ticket(client: TestClient, assignee: str = "press-lead") -> str:
    made = call(
        client,
        OWNER,
        "POST",
        "/tickets",
        {"project": "acme-press", "title": "T", "assigneeId": assignee},
    )
    return str(made["ticket"]["key"])


def comment(client: TestClient, key: str, text: str = "Plain words.") -> str:
    made = call(client, OWNER, "POST", f"/tickets/{key}/comments", {"bodyMarkdown": text})
    return str(made.get("comment", made)["id"])


def waiting(client: TestClient) -> dict[str, Any]:
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    return {
        str(r["id"]): r
        for r in db.query("SELECT * FROM deliveries WHERE state IN ('pending', 'claimed')")
    }


def settle(client: TestClient, before: str, expect: int | None = None) -> Any:
    body = {"recipientId": "press-lead", "before": before}
    return client.post(
        "/api/deliveries/settle", json=body if expect is None else {**body, "expect": expect}
    )


def test_only_the_counted_ordinary_comments_are_settled_and_nothing_says_delivered(
    client: TestClient,
) -> None:
    key = ticket(client)  # its `new_ticket` notice
    old = {comment(client, key), comment(client, key, "And @press-lead too.")}
    other = ticket(client, "catalog-lead")
    comment(client, other)
    held = comment(client, key)
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    with db.write() as conn:  # one comment is in the postman's hands
        conn.execute("UPDATE deliveries SET state = 'claimed' WHERE comment_id = ?", (held,))
    before = now_iso()
    while now_iso() == before:
        pass
    newer = comment(client, key)
    start = waiting(client)

    counted = settle(client, before).json()
    assert (counted["count"], counted["settled"]) == (2, False)
    assert counted["left"] == {"new_ticket": 1, "newer": 1, "being_delivered": 1}
    assert waiting(client).keys() == start.keys()

    refused = settle(client, before, 3)
    assert refused.status_code == 409
    assert refused.json()["error"]["detail"] == {"count": 2}
    assert waiting(client).keys() == start.keys()

    assert settle(client, before, 2).json()["settled"] is True
    gone = start.keys() - waiting(client).keys()
    assert {str(start[i]["comment_id"]) for i in gone} == old
    assert newer in {r["comment_id"] for r in waiting(client).values()}
    for i in gone:
        row = db.query_one("SELECT * FROM deliveries WHERE id = ?", (i,))
        assert (row["state"], row["last_error"], row["seen_at"]) == (
            "obsolete",
            "settled_without_delivery",
            None,
        )
        events = db.query(
            "SELECT actor_id, json_extract(payload, '$.code') AS code FROM events"
            " WHERE type = 'delivery.updated' AND json_extract(payload, '$.deliveryId') = ?",
            (i,),
        )
        assert [(e["actor_id"], e["code"]) for e in events] == [
            (OWNER_ID, "settled_without_delivery")
        ]
        assert not db.query("SELECT 1 FROM notifications WHERE delivery_id = ?", (i,))


def test_every_comment_of_a_question_card_stays(client: TestClient) -> None:
    key = ticket(client, "catalog-lead")
    call(client, OWNER, "PATCH", f"/tickets/{key}", {"assigneeId": "press-lead", "version": 1})
    for _ in range(2):
        call(client, LEAD, "POST", f"/tickets/{key}/grill", {"questions": ["Which one?"]})
    thread = call(client, OWNER, "GET", f"/tickets/{key}/grill")["grill"]["questions"][0]
    reply = {"bodyMarkdown": "The first, I think.", "parentId": thread["questionCommentId"]}
    call(client, OWNER, "POST", f"/tickets/{key}/comments", reply)  # an answer written by hand
    call(client, OWNER, "POST", f"/tickets/{key}/grill/1/answer", {"text": "The first."})
    call(client, OWNER, "POST", f"/tickets/{key}/grill/rounds/2/withdraw")
    kinds = [r for r in waiting(client).values() if r["reason"] in ("comment", "mention")]
    assert len(kinds) == 3  # the hand-written answer, the summary and the withdrawal note
    got = settle(client, now_iso()).json()
    assert (got["count"], got["left"]["question_card"]) == (0, len(kinds))


# -- a postman lane beside a watcher in direct mode -----------------------------------------------


@pytest.fixture(scope="module")
def watch() -> Any:
    loader = SourceFileLoader("postman_watch_cl925", str(ROOT / "scripts" / "postman-watch"))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.mark.parametrize("moment", ["claimed", "claim expired", "typing"])
def test_a_lane_and_a_direct_watcher_never_deliver_one_notice_twice(
    client: TestClient,
    watch: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    moment: str,
) -> None:
    """The watcher runs whole while the lane holds its first notice. The recipient lock always says yes here: it is a file on one host, and the
    promise must hold on the server's claim alone."""
    key = ticket(client)
    for _ in range(3):
        comment(client, key)
    assert len(waiting(client)) == 4
    typed: list[str] = []
    attempts: dict[str, str] = {}
    interrupt: list[Callable[[], None]] = []

    def cut_in(at: tuple[str, ...]) -> None:
        if moment in at and interrupt:
            interrupt.pop()()

    def status(_session: str, _agent: str) -> str:
        cut_in(("claimed", "claim expired"))
        return "idle"

    def herdr(argv: list[str], *_a: Any, **_k: Any) -> Any:
        typed.append(argv[-1])
        cut_in(("typing",))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def request(method: str, path: str, body: Any = None, **_k: Any) -> Any:
        client.app.dependency_overrides[current_principal] = lambda: POSTMAN  # type: ignore[attr-defined]
        got = client.request(method, path, json=body)
        if got.status_code >= 400:
            error = got.json()["error"]
            raise cli.CliError(f"{error['code']}: {error['message']}", 1, None, got.status_code)
        if path.startswith("/api/deliveries/claim") and got.content:
            now = got.json()
            old = attempts.setdefault(now["delivery"]["id"], now["attemptId"])
            if old != now["attemptId"]:  # taken over: from here on the first holder may not type it
                late = client.post(
                    f"/api/deliveries/{now['delivery']['id']}/started", json={"attemptId": old}
                )
                assert late.status_code == 409
        return got.json() if got.content else None

    api = SimpleNamespace(request=request)
    out: list[Any] = []
    monkeypatch.setattr(cli, "emit", lambda _args, data, _text: out.append(data))
    for name, fake in {
        "herdr_agent_status": status,
        "run_herdr": herdr,
        "read_box": lambda *_: SimpleNamespace(state="empty"),
        "acquire_recipient_lock": lambda *_: 0,
        "release_recipient_lock": lambda _: None,
        "mark_forwarded": lambda *_: None,
        "flush_receipts": lambda _: (0, 0),
        "write_receipt": lambda *_: SimpleNamespace(unlink=lambda **_: None),
        "drain_notifications": lambda _: 0,
        "receipts_dir": lambda: tmp_path / "none",
    }.items():
        monkeypatch.setattr(cli, name, fake)
    monkeypatch.setenv("POSTMAN_WATCH_STATE", str(tmp_path / "state.json"))

    def deliver_next(reason: str | None = None) -> list[dict[str, str]]:
        cli.cmd_deliver_next(api, argparse.Namespace(limit=5, reason=reason, no_drain=False))
        return list(out[-1]["results"])

    direct = watch.Nudger(cli, api, "s", watch.MODE_DIRECT)
    monkeypatch.setattr(direct, "_run_delivery", deliver_next)

    def watcher_runs() -> None:
        if moment == "claim expired":
            later = utcnow() + timedelta(seconds=deliveries.LEASE_SECONDS + 1)
            monkeypatch.setattr(deliveries, "utcnow", lambda: later)
        direct.tick(0.0)

    interrupt.append(watcher_runs)
    deliver_next()  # the lane, woken by hand
    assert not interrupt  # the watcher did run in the middle of it
    assert len(typed) == len(set(typed)) == 4
    assert not waiting(client)
