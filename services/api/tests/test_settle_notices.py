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


def write(client: TestClient, sql: str, *params: object) -> None:
    with client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute(sql, params)


def later() -> str:
    """A moment after everything that was just made (the comparison is strict, in milliseconds)."""
    now = now_iso()
    while now_iso() == now:
        pass
    return now_iso()


def settle(client: TestClient, before: str, seen: Any = None, who: str = "press-lead") -> Any:
    """Count, or confirm what an earlier answer `seen` said."""
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: OWNER
    body: dict[str, Any] = {"recipientId": who, "before": before}
    if seen is not None:
        body["confirm"] = {"count": seen["count"], "code": seen["code"]}
    return client.post("/api/deliveries/settle", json=body)


def test_only_the_counted_ordinary_comments_are_settled_and_nothing_says_delivered(
    client: TestClient,
) -> None:
    key = ticket(client)  # its `new_ticket` notice
    old = {comment(client, key), comment(client, key, "And @press-lead too.")}
    comment(client, ticket(client, "catalog-lead"))
    held = comment(client, key)  # one is in the postman's hands
    write(client, "UPDATE deliveries SET state = 'claimed' WHERE comment_id = ?", held)
    asked_to = comment(client, key)  # an automation asks for work with a comment
    write(
        client,
        "UPDATE events SET payload = json_set(payload, '$.automation', json('{\"name\": \"n\"}'))"
        " WHERE seq = (SELECT event_seq FROM deliveries WHERE comment_id = ?)",
        asked_to,
    )
    write(  # an alert of an earlier try of one of them
        client,
        "INSERT INTO notifications (id, delivery_id, recipient_id, code, created_at, dedupe_key)"
        " SELECT 'nt_old', id, recipient_id, 'uncertain', created_at, 'k' FROM deliveries"
        " WHERE comment_id = ?",
        min(old),
    )
    on_you = ticket(client)
    comment(client, on_you, "Your turn.")
    write(client, "UPDATE tickets SET waiting_on_id = 'press-lead' WHERE key = ?", on_you)
    before = later()
    newer = comment(client, key)
    start = waiting(client)

    seen = settle(client, before).json()
    assert (seen["count"], seen["settled"]) == (2, False)
    assert seen["left"] == {
        "new_ticket": 2,
        "newer": 1,
        "being_delivered": 1,
        "automation": 1,
        "waits_on_agent": 1,
    }
    refused = settle(client, before, {**seen, "count": 3})
    assert refused.status_code == 409
    assert refused.json()["error"]["detail"] == {"count": 2}
    assert waiting(client).keys() == start.keys()  # neither the count nor the refusal did anything

    assert settle(client, before, seen).json()["settled"] is True
    gone = start.keys() - waiting(client).keys()
    assert {str(start[i]["comment_id"]) for i in gone} == old
    assert newer in {r["comment_id"] for r in waiting(client).values()}
    db = client.app.state.chl.db  # type: ignore[attr-defined]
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


def test_the_same_count_of_other_notices_and_more_than_the_limit_are_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = ticket(client)
    one, two = comment(client, key), comment(client, key)
    state = "UPDATE deliveries SET state = ?, next_attempt_at = ? WHERE comment_id = ?"
    write(client, state, "claimed", None, two)
    before = later()
    seen = settle(client, before).json()
    write(client, state, "claimed", None, one)  # the postman takes the counted one ...
    write(client, state, "pending", "2099-01-01T00:00:00.000Z", two)  # ... and gives the other back
    assert settle(client, before).json()["count"] == seen["count"] == 1
    assert settle(client, before, seen).status_code == 409
    write(client, state, "pending", None, one)
    monkeypatch.setattr(deliveries, "SETTLE_LIMIT", 1)
    many = settle(client, before).json()
    assert (many["count"], many["limit"]) == (2, 1)
    assert settle(client, before, many).status_code == 409
    assert {one, two} <= {r["comment_id"] for r in waiting(client).values()}


def test_a_comment_edited_after_the_count_or_a_notice_that_came_back_is_not_what_was_counted(
    client: TestClient,
) -> None:
    key = ticket(client)
    note = comment(client, key)
    before = later()
    seen = settle(client, before).json()
    changed = {"bodyMarkdown": "Please stop the release."}
    call(client, OWNER, "PATCH", f"/comments/{note}", changed)
    assert settle(client, before, seen).status_code == 409
    seen = settle(client, before).json()
    write(client, "UPDATE deliveries SET attempts = 1 WHERE comment_id = ?", note)
    assert settle(client, before, seen).status_code == 409
    assert note in {r["comment_id"] for r in waiting(client).values()}
    assert settle(client, "0999-01-01T00:00:00Z").status_code == 400


@pytest.mark.parametrize(
    ("road", "question"),
    [("progress", {"text": "Which?", "kind": "question"}), ("grill", {"questions": ["Which?"]})],
)
def test_what_a_person_writes_after_a_question_of_this_agent_stays_without_a_wait(
    client: TestClient, road: str, question: dict[str, Any]
) -> None:
    key = ticket(client)
    earlier = comment(client, key)
    later()
    call(client, LEAD, "POST", f"/tickets/{key}/{road}", question)
    write(client, "UPDATE tickets SET waiting_on_id = NULL WHERE key = ?", key)
    comment(client, key, "Blue.")
    before = later()
    seen = settle(client, before).json()
    assert (seen["count"], seen["left"]) == (1, {"new_ticket": 1, "after_question": 1})
    assert settle(client, before, seen).status_code == 200
    assert earlier not in {r["comment_id"] for r in waiting(client).values()}


def test_an_answer_stays_whatever_kind_of_question_it_answers(client: TestClient) -> None:
    key = ticket(client, "catalog-lead")
    call(client, OWNER, "PATCH", f"/tickets/{key}", {"assigneeId": "press-lead", "version": 1})
    for _ in range(2):
        call(client, LEAD, "POST", f"/tickets/{key}/grill", {"questions": ["Which one?"]})
    thread = call(client, OWNER, "GET", f"/tickets/{key}/grill")["grill"]["questions"][0]
    for text in ("The first, I think.", "Yes, the first."):  # by hand; the first ends the wait
        reply = {"bodyMarkdown": text, "parentId": thread["questionCommentId"]}
        call(client, OWNER, "POST", f"/tickets/{key}/comments", reply)
    call(client, OWNER, "POST", f"/tickets/{key}/grill/1/answer", {"text": "The first."})
    call(client, OWNER, "POST", f"/tickets/{key}/grill/rounds/2/withdraw")
    for status in ("in_progress", "review"):  # answers written beside the card, or without a card
        asked = ticket(client)
        call(
            client,
            LEAD,
            "POST",
            f"/tickets/{asked}/progress",
            {"text": f"Which {status}?", "kind": "question"},
        )
        write(client, "UPDATE tickets SET status = ? WHERE key = ?", status, asked)
        comment(client, asked, "Do the first.")
    kinds = [r for r in waiting(client).values() if r["reason"] in ("comment", "mention")]
    assert len(kinds) == 6  # two under it, the summary, the withdrawal note, two beside a card
    for note in ("Round 2 withdrawn: x", "Never mind."):  # the note, and the note after an edit
        write(
            client,
            "UPDATE comments SET body_text = ?, edited_at = created_at"
            " WHERE body_text LIKE 'Round 2 withdrawn%'",
            note,
        )
        got = settle(client, later()).json()
        assert (got["count"], got["left"]["question_or_answer"]) == (0, 6)


def test_an_old_name_is_refused_and_shown_and_right_after_a_login_notices_can_be_settled(
    client: TestClient,
) -> None:
    comment(client, ticket(client))
    comment(client, ticket(client, "catalog-lead"))
    before = later()
    rename = "UPDATE agents SET disabled = ?, successor_id = ? WHERE principal_id = 'catalog-lead'"
    write(client, rename, 1, "press-lead")
    write(
        client,
        "INSERT INTO agent_login_state (agent_id, since, cleared_at) VALUES ('press-lead', ?, ?)",
        before,
        before,
    )
    try:
        old = settle(client, before, who="catalog-lead")
        assert (old.status_code, "use press-lead" in old.text) == (409, True)
        seen = settle(client, before).json()
        assert (seen["count"], seen["oldNames"]) == (1, {"catalog-lead": 2})
        done = settle(client, before, seen)  # CL-930: no wait of ten minutes after a login
        assert (done.status_code, done.json()["settled"]) == (200, True)
        assert settle(client, before).json()["count"] == 0
    finally:
        write(client, "DELETE FROM agent_login_state")
        write(client, rename, 0, None)


# -- a postman lane beside a watcher in direct mode -----------------------------------------------


@pytest.fixture(scope="module")
def watch() -> Any:
    loader = SourceFileLoader("postman_watch_cl925", str(ROOT / "scripts" / "postman-watch"))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.mark.parametrize("moment", ["claimed", "claim expired", "typing", "typing, claim over"])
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
    by_watcher: list[str] = []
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
        cut_in(("typing", "typing, claim over"))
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
        if moment in ("claim expired", "typing, claim over"):
            later = utcnow() + timedelta(seconds=deliveries.LEASE_SECONDS + 1)
            monkeypatch.setattr(deliveries, "utcnow", lambda: later)
        before = len(typed)
        direct.tick(0.0)
        by_watcher.extend(typed[before:])

    interrupt.append(watcher_runs)
    deliver_next()  # the lane, woken by hand
    # it did take part, in the middle of the lane's work; while the lane has one in hand it gets none (the order stays)
    assert bool(by_watcher) == (moment in ("claim expired", "typing, claim over"))
    assert len(typed) == len(set(typed)) == 4
    assert not waiting(client)
