"""CL-856: a reply after the acceptance that asks for more. A triager keeps it with the ticket, makes
it a request of its own or says no, once, and the requester always hears which. Over the real
routes."""

import json
from typing import Any

import pytest

from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import intake_erase, intake_service, project_access
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.plugin_intake_host import IntakeHost
from crewhub_loops.domain.tx import write_tx
from starting_point import StartingPoint
from test_intake_kept_check import LOOSE, Desk
from test_intake_kept_check import desk as desk
from test_intake_service import BOTH, PROJECT, REQUESTER, TRIAGER
from test_plugin_intake_host import app as app

MORE = "Also change the database\n\nAnd  keep these   spaces."

COUNTS = (
    "SELECT (SELECT count(*) FROM p_intake_history), (SELECT count(*) FROM p_intake_requests),"
    " (SELECT count(*) FROM p_intake_texts), (SELECT count(*) FROM events),"
    " (SELECT next_number FROM projects WHERE id = 'pr_1')"
)


ASKED = StartingPoint[None]()


@pytest.fixture
def asked(desk: Desk) -> Desk:
    """An accepted request about the texts, and a reply that asks for something else."""
    ASKED.reach(desk.app.db, lambda: _ask(desk))
    desk.published = 2  # the rules of `desk`, and the looser ones
    return desk


def _ask(desk: Desk) -> None:
    desk.publish(LOOSE)
    desk.submit()
    named = {"scope": desk.item()["scope"], "classes": ["copy"], "reason": "Read"}
    desk.ok(TRIAGER, "POST", "/clarifications", named)
    target = {"scope": desk.item()["scope"], "destination": "planned"}
    desk.ok(TRIAGER, "POST", "/acceptances", target)
    [own] = mine(desk)
    path = f"/requests/{own['requestId']}/reply"
    desk.ok(REQUESTER, "POST", path, {"revision": own["view"]["revision"], "body": MORE})
    heard(desk)


def mine(desk: Desk) -> Any:
    return desk.ok(REQUESTER, "GET", "/requests")["requests"]


def heard(desk: Desk, who: Principal = REQUESTER) -> list[tuple[str, str]]:
    """What this person was told since the last time, with the number of the request."""
    db = desk.app.db
    rows = db.query("SELECT payload FROM events WHERE type = 'intake.notice' ORDER BY seq")
    with db.write() as conn:
        conn.execute("UPDATE events SET type = 'seen' WHERE type = 'intake.notice'")
    said = [json.loads(r["payload"]) for r in rows]
    return [(n["what"], n["key"]) for n in said if n["recipientId"] == who.id]


def outcomes(request: Any) -> dict[int, dict[str, object]]:
    """Per reply what was chosen, and that each says when."""
    found = {m["revision"]: m["outcome"] for m in request["messages"] if m["outcome"]}
    assert all(o.pop("at") for o in found.values())
    return found


def choice(desk: Desk, **more: object) -> dict[str, object]:
    item = desk.item()
    [reply] = item["waitingModeration"]
    return {"scope": item["scope"], "replyRevision": reply, **more}


def test_a_no_has_a_reason_that_the_requester_reads_and_nothing_goes_on_the_ticket(
    asked: Desk,
) -> None:
    body = choice(asked, reason="Not in this project")
    [closed] = asked.ok(TRIAGER, "GET", "/inbox?closed=true")["requests"]
    asked.ok(TRIAGER, "POST", "/followups/refuse", body)
    assert asked.ok(TRIAGER, "GET", "/inbox")["requests"] == []  # it waits for nobody any more
    [own] = mine(asked)
    assert outcomes(own) == {
        body["replyRevision"]: {
            "kind": "refused",
            "key": None,
            "reason": "Not in this project",
            "by": None,
            "byMe": False,
        }
    }
    assert own["view"]["outcome"] == closed["request"]["view"]["outcome"]
    assert own["ticket"]["followups"] == []
    assert heard(asked) == [("reply_refused", "AL-1")]
    [team] = asked.ok(TRIAGER, "GET", "/inbox?closed=true")["requests"]
    assert [o["by"] for o in outcomes(team["request"]).values()] == ["Jo"]


def test_only_who_said_no_reads_that_they_did_also_beside_somebody_of_the_same_name(
    asked: Desk,
) -> None:
    with asked.app.db.write() as conn:
        conn.execute("UPDATE principals SET display_name = 'Jo' WHERE id = ?", (BOTH.id,))
    asked.ok(TRIAGER, "POST", "/followups/refuse", choice(asked, reason="No"))
    said = {}
    for who in (TRIAGER, BOTH):
        [team] = asked.ok(who, "GET", "/inbox?closed=true")["requests"]
        said[who.id] = [(o["by"], o["byMe"]) for o in outcomes(team["request"]).values()]
    said[REQUESTER.id] = [(o["by"], o["byMe"]) for o in outcomes(mine(asked)[0]).values()]
    assert said == {TRIAGER.id: [("Jo", True)], BOTH.id: [("Jo", False)], REQUESTER.id: [(None, False)]}  # fmt: skip


def test_the_requester_also_hears_that_a_reply_went_with_the_ticket(asked: Desk) -> None:
    asked.ok(TRIAGER, "POST", "/followups", choice(asked))
    [own] = mine(asked)
    assert [(o["kind"], o["reason"]) for o in outcomes(own).values()] == [("kept", None)]
    assert [m["body"] for m in own["ticket"]["followups"]] == [MORE]
    assert heard(asked) == [("reply_kept", "AL-1")]


@pytest.mark.parametrize("first", ["/followups", "/followups/new", "/followups/refuse"])
@pytest.mark.parametrize("second", ["/followups", "/followups/new", "/followups/refuse"])
def test_a_reply_gets_one_choice(asked: Desk, first: str, second: str) -> None:
    more = {"/followups/refuse": {"reason": "No"}}
    body = choice(asked)
    asked.ok(TRIAGER, "POST", first, body | more.get(first, {}))
    for scope in (body["scope"], body["scope"] | {"revision": body["scope"]["revision"] + 1}):  # type: ignore[index,operator]
        late = body | more.get(second, {}) | {"scope": scope}
        for who in (TRIAGER, BOTH):  # the same person again, and somebody else who had it open
            assert asked.call(who, "POST", second, late).status_code == 409
    [old] = [own for own in mine(asked) if own["view"]["key"] == "AL-1"]
    assert len(outcomes(old)) == 1
    made = asked.app.db.query("SELECT 1 FROM p_intake_requests")
    assert len(made) == (2 if first == "/followups/new" else 1)


def test_an_erase_takes_the_reason_of_a_no_and_says_that_all_is_gone(asked: Desk) -> None:
    asked.ok(TRIAGER, "POST", "/followups/refuse", choice(asked, reason="Wreden"))
    [own] = mine(asked)
    db = asked.app.db
    with write_tx(db) as tx:
        intake_erase.erase(tx, PROJECT, own["requestId"], own["view"]["revision"], "ada")
        assert intake_erase.stayed(tx, PROJECT, own["requestId"]) == intake_erase.Stayed()
    assert not db.query("SELECT 1 FROM p_intake_texts WHERE trim(text, ' ') != ''")
    assert [o["reason"] for o in outcomes(mine(asked)[0]).values()] == [""]


def test_a_new_request_has_the_text_unchanged_and_nothing_of_the_old_one(asked: Desk) -> None:
    body = choice(asked)
    for more in ({"body": "Better words"}, {"title": "T"}, {"attachmentIds": []}):
        assert asked.call(TRIAGER, "POST", "/followups/new", body | more).status_code == 400
    asked.ok(TRIAGER, "POST", "/followups/new", body)
    new, old = sorted(mine(asked), key=lambda own: own["view"]["key"], reverse=True)
    assert new["body"] == MORE
    assert new["view"] == {
        "version": 1,
        "key": "AL-2",
        "revision": 1,
        "title": "Also change the database",
        "outcome": {"status": "intake"},
    }
    assert (new["messages"], new["files"], new["ticket"], new["reason"]) == ([], [], None, None)
    assert (new["comesFrom"]["key"], new["comesFrom"]["by"]) == ("AL-1", None)
    assert old["comesFrom"] is None and old["ticket"]["followups"] == []
    [said] = outcomes(old).values()
    assert said == {"kind": "new", "key": "AL-2", "reason": None, "by": None, "byMe": False}
    item = asked.item()  # the only one that waits: judged from the start
    assert item["request"]["view"]["key"] == "AL-2"
    assert (item["classes"], item["notes"], item["accepted"]) == ([], [], None)
    assert not asked.accept()


def test_both_requests_say_who_made_it_one_and_when(asked: Desk) -> None:
    asked.ok(TRIAGER, "POST", "/followups/new", choice(asked))
    rows = asked.app.db.query(
        "SELECT kind, actor_id, payload, created_at FROM p_intake_history"
        " WHERE kind = 'submit' OR json_extract(payload, '$.audience') = 'new_request'"
        " ORDER BY created_at, kind DESC"
    )
    made = [r for r in rows if r["kind"] == "submit" and "from" in json.loads(r["payload"])]
    [chosen] = [r for r in rows if r["kind"] == "ask"]
    assert (made[0]["actor_id"], json.loads(made[0]["payload"])["from"]["by"]) == ("kim", "jo")
    assert chosen["actor_id"] == "jo" and chosen["created_at"] and made[0]["created_at"]
    assert asked.item()["request"]["comesFrom"]["by"] == "Jo"
    [old] = asked.ok(TRIAGER, "GET", "/inbox?closed=true")["requests"]
    assert [o["by"] for o in outcomes(old["request"]).values()] == ["Jo"]


def test_the_requester_and_the_other_triagers_hear_of_the_new_request(asked: Desk) -> None:
    asked.ok(TRIAGER, "POST", "/followups/new", choice(asked))
    db = asked.app.db
    rows = db.query("SELECT payload FROM events WHERE type = 'intake.notice' ORDER BY seq")
    said = [json.loads(r["payload"]) for r in rows]
    assert {(n["recipientId"], n["what"], n["key"]) for n in said} == {
        (BOTH.id, "request", "AL-2"),
        (REQUESTER.id, "reply_new", "AL-1"),
    }


@pytest.mark.parametrize("breaks", ["append", "submit"])
def test_the_new_request_and_the_choice_are_both_there_or_neither(
    asked: Desk, monkeypatch: pytest.MonkeyPatch, breaks: str
) -> None:
    body = choice(asked)
    before = tuple(asked.app.db.query(COUNTS)[0])
    real = getattr(store, breaks)

    def halfway(*args: Any, **more: Any) -> int:
        real(*args, **more)
        raise RuntimeError("stopped halfway")

    with monkeypatch.context() as patch:
        patch.setattr(store, breaks, halfway)
        assert asked.call(TRIAGER, "POST", "/followups/new", body).status_code == 500
    assert tuple(asked.app.db.query(COUNTS)[0]) == before
    asked.ok(TRIAGER, "POST", "/followups/new", body)


@pytest.mark.parametrize("gone", ["the role", "the account"])
def test_nothing_is_written_in_the_name_of_who_can_send_nothing_any_more(
    asked: Desk, gone: str
) -> None:
    body = choice(asked)
    if gone == "the role":
        asked.roles(REQUESTER)
    else:
        with asked.app.db.write() as conn:
            conn.execute("UPDATE users SET disabled = 1 WHERE principal_id = 'kim'")
    answer = asked.call(TRIAGER, "POST", "/followups/new", body)
    assert answer.status_code == 403
    error = answer.json()["error"]
    assert error["detail"]["reason"] == "cannot_ask"  # the page shows the sentence only then
    assert error["message"] == (
        "This person can send no requests here any more."
        " You can keep the reply with the ticket, or say no."
    )
    assert len(asked.app.db.query("SELECT 1 FROM p_intake_requests")) == 1
    asked.ok(TRIAGER, "POST", "/followups/refuse", body | {"reason": "No"})


def test_with_the_roles_on_it_asks_the_right_of_the_requester_not_of_the_triager(
    asked: Desk,
) -> None:
    db = asked.app.db
    with db.reading() as reader:
        assert project_access.access_state(reader) == "active"
    own = {"title": "T", "body": "B"}
    assert asked.call(TRIAGER, "POST", "/requests", own).status_code == 403  # may send none
    body = choice(asked)
    asked.roles(REQUESTER)
    before = tuple(db.query(COUNTS)[0])
    refused = asked.call(TRIAGER, "POST", "/followups/new", body)
    assert refused.status_code == 403
    assert refused.json()["error"]["message"] == intake_service.CANNOT_ASK
    assert tuple(db.query(COUNTS)[0]) == before
    asked.roles(REQUESTER, "intake")
    asked.ok(TRIAGER, "POST", "/followups/new", body)
    [new] = [own for own in mine(asked) if own["view"]["key"] == "AL-2"]
    assert new["body"] == MORE


def test_it_counts_for_the_day_and_is_never_refused_for_it(
    asked: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(intake_service, "REQUESTS_A_DAY", 2)
    asked.ok(TRIAGER, "POST", "/followups/new", choice(asked))
    own = {"title": "T", "body": "B"}
    assert asked.call(REQUESTER, "POST", "/requests", own).status_code == 429
    monkeypatch.setattr(intake_service, "REQUESTS_A_DAY", 1)
    [old] = [r for r in mine(asked) if r["view"]["key"] == "AL-1"]
    again = {"revision": old["view"]["revision"], "body": "And more"}
    asked.ok(REQUESTER, "POST", f"/requests/{old['requestId']}/reply", again)
    [item] = [i for i in asked.ok(TRIAGER, "GET", "/inbox")["requests"] if i["waitingModeration"]]
    body = {"scope": item["scope"], "replyRevision": item["waitingModeration"][0]}
    asked.ok(TRIAGER, "POST", "/followups/new", body)


def test_erasing_the_old_one_names_the_new_one_until_that_is_erased_too(asked: Desk) -> None:
    asked.roles(TRIAGER, "triager", "project_admin")
    asked.ok(TRIAGER, "POST", "/followups/new", choice(asked))
    new = asked.item()

    def closed() -> Any:
        [item] = asked.ok(TRIAGER, "GET", "/inbox?closed=true")["requests"]
        return item

    old = closed()
    assert (old["erase"]["became"], new["erase"]["became"]) == (["AL-2"], [])
    db = asked.app.db
    with write_tx(db) as tx:
        at = old["erase"]
        intake_erase.erase(tx, PROJECT, at["requestId"], at["revision"], "ada")
        assert intake_erase.stayed(tx, PROJECT, at["requestId"]) == intake_erase.Stayed()
    assert asked.item()["request"]["body"] == MORE  # each is erased by itself
    assert closed()["erase"]["became"] == ["AL-2"]
    with write_tx(db) as tx:
        intake_erase.erase(tx, PROJECT, new["erase"]["requestId"], 1, "ada")
    assert closed()["erase"]["became"] == []


def test_erasing_the_new_one_names_the_old_one_while_the_reply_stands_there(asked: Desk) -> None:
    asked.roles(BOTH, "project_admin")  # no triager any more: they only erase
    asked.ok(TRIAGER, "POST", "/followups/new", choice(asked))
    db = asked.app.db

    def new() -> Any:
        return asked.item(BOTH)["erase"]

    assert asked.item(BOTH)["eraseOnly"] and new()["cameFrom"] == "AL-1"
    request = new()["requestId"]
    with write_tx(db) as tx:
        intake_erase.erase(tx, PROJECT, request, 1, "ada")
    assert new()["cameFrom"] == "AL-1"  # it still stands there
    [old] = [r for r in mine(asked) if r["view"]["key"] == "AL-1"]
    with write_tx(db) as tx:
        intake_erase.erase(tx, PROJECT, old["requestId"], old["view"]["revision"], "ada")
    assert new()["cameFrom"] is None


def test_no_request_is_made_where_the_project_takes_none(
    asked: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, real = choice(asked), IntakeHost.permits

    def no_new_ones(*args: Any, **more: Any) -> bool:
        return "intake.submit" not in args and real(*args, **more)

    monkeypatch.setattr(IntakeHost, "permits", no_new_ones)
    before = tuple(asked.app.db.query(COUNTS)[0])
    assert asked.call(TRIAGER, "POST", "/followups/new", body).status_code == 403
    assert tuple(asked.app.db.query(COUNTS)[0]) == before  # and nothing was written
    asked.ok(TRIAGER, "POST", "/followups", body)


def test_a_reply_without_its_text_becomes_no_request(asked: Desk) -> None:
    body = choice(asked)
    [own] = mine(asked)
    with write_tx(asked.app.db) as tx:
        intake_erase.erase(tx, PROJECT, own["requestId"], own["view"]["revision"], "ada")
    assert asked.call(TRIAGER, "POST", "/followups/new", body).status_code == 409
    assert len(asked.app.db.query("SELECT 1 FROM p_intake_requests")) == 1
