"""CL-925: an agent declares what it has read on one ticket, up to and including one comment. The rule it shares with settling is proved in
test_settle_notices.py; here are its own exceptions, its limit and whose notices they are. In memory; every notice is made by the product."""

import argparse
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import crewhub as cli
import pytest
from fastapi.testclient import TestClient

from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import delivery_wait, late_deliveries, needs_login
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import utcnow
from door_checks import PROJECT_LEAD, half_door, new_ticket
from test_settle_notices import (  # noqa: F401  (`client` and `empty_queue` are fixtures)
    LEAD,
    OWNER,
    POSTMAN,
    call,
    client,
    comment,
    empty_queue,
    later,
    settle,
    ticket,
    waiting,
    write,
)

# ruff: noqa: F811


def read(client: TestClient, key: str, through: str, seen: Any = None) -> Any:
    """Count, or confirm what an earlier answer `seen` said, as press-lead."""
    client.app.dependency_overrides[current_principal] = lambda: LEAD  # type: ignore[attr-defined]
    body: dict[str, Any] = {"ticket": key, "through": through}
    if seen is not None:
        body["confirm"] = {"count": seen["count"], "code": seen["code"]}
    return client.post("/api/deliveries/have-read", json=body)


def left(client: TestClient) -> set[str]:
    return {str(r["comment_id"] or r["reason"]) for r in waiting(client).values()}


def test_a_read_ticket_ends_up_to_the_comment_and_its_wait_stays(client: TestClient) -> None:
    key = ticket(client)  # its `new_ticket` notice
    call(client, LEAD, "POST", f"/tickets/{key}/progress", {"text": "Which?", "kind": "question"})
    write(client, "UPDATE tickets SET waiting_on_id = 'press-lead' WHERE key = ?", key)
    comment(client, key, "@press-lead look.")
    last = comment(client, key, "Blue, please.")
    newer = comment(client, key)
    other = comment(client, ticket(client))
    start = waiting(client)

    seen = read(client, key, last).json()
    assert (seen["count"], seen["settled"], seen["left"]) == (3, False, {"newer": 1})
    assert sum(seen["kinds"].values()) == 3
    assert seen["kinds"]["new_ticket"] == 1
    assert read(client, key, last, {**seen, "count": 2}).status_code == 409
    assert waiting(client).keys() == start.keys()
    assert read(client, key, last, seen).json()["settled"] is True
    assert left(client) == {newer, other, "new_ticket"}  # that one is the other ticket's
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    for i in start.keys() - waiting(client).keys():
        row = db.query_one("SELECT * FROM deliveries WHERE id = ?", (i,))
        assert (row["state"], row["last_error"]) == ("obsolete", "read_by_recipient")
        event = db.query_one(
            "SELECT actor_id, json_extract(payload, '$.code') AS code FROM events WHERE type = 'delivery.updated'"
            " AND json_extract(payload, '$.deliveryId') = ?",
            (i,),
        )
        assert (event["actor_id"], event["code"]) == ("press-lead", "read_by_recipient")
    waits = db.query_one("SELECT waiting_on_id AS who FROM tickets WHERE key = ?", (key,))
    assert waits["who"] == "press-lead"


def test_an_answer_a_card_an_automation_an_assignment_and_a_notice_in_hand_stay(
    client: TestClient,
) -> None:
    key = ticket(client, "catalog-lead")
    call(client, OWNER, "PATCH", f"/tickets/{key}", {"assigneeId": "press-lead", "version": 1})
    asked = comment(client, key, "Please do this.")
    write(
        client,
        "UPDATE events SET payload = json_set(payload, '$.automation', json('{\"name\": \"n\"}'))"
        " WHERE seq = (SELECT event_seq FROM deliveries WHERE comment_id = ?)",
        asked,
    )
    call(client, LEAD, "POST", f"/tickets/{key}/grill", {"questions": ["Which one?"]})
    call(client, OWNER, "POST", f"/tickets/{key}/grill/1/answer", {"text": "The first."})
    held = comment(client, key)
    last = comment(client, key)
    write(client, "UPDATE deliveries SET state = 'claimed' WHERE comment_id = ?", held)
    seen = read(client, key, last).json()
    assert seen["kinds"] == {"comment": 1}
    assert seen["left"] == {
        "assigned": 1,
        "automation": 1,
        "question_or_answer": 1,
        "being_delivered": 1,
    }
    fresh = ticket(client)
    write(client, "UPDATE deliveries SET state = 'claimed' WHERE reason = 'new_ticket'")
    assert read(client, fresh, comment(client, fresh)).json()["left"] == {"being_delivered": 1}


def test_later_is_the_order_of_writing_and_a_later_edit_stays(client: TestClient) -> None:
    key = ticket(client)
    call(client, LEAD, "POST", f"/tickets/{key}/progress", {"text": "Which?", "kind": "question"})
    write(client, "UPDATE tickets SET waiting_on_id = NULL WHERE key = ?", key)  # no wait
    old = comment(client, key)
    last = comment(client, key)
    reply = {"bodyMarkdown": "In the old thread.", "parentId": old}
    call(client, OWNER, "POST", f"/tickets/{key}/comments", reply)
    write(client, "UPDATE deliveries SET created_at = '2026-01-01T00:00:00.000Z'")  # no clock
    seen = read(client, key, last).json()
    assert (seen["count"], seen["left"]) == (3, {"newer": 1})
    call(client, OWNER, "PATCH", f"/comments/{old}", {"bodyMarkdown": "Stop the release."})
    assert read(client, key, last, seen).status_code == 409
    seen = read(client, key, last).json()
    assert (seen["count"], seen["left"]) == (2, {"newer": 1, "edited": 1})
    came = comment(client, key)  # between the count and the confirmation: not in it, no obstacle
    assert read(client, key, last, seen).status_code == 200
    assert {old, came} <= left(client)
    assert last not in left(client)


def test_a_changed_description_keeps_the_new_ticket_notice(client: TestClient) -> None:
    """The coordinator's example: count, the owner changes the description, confirm."""
    key = ticket(client)
    last = comment(client, key)
    start = waiting(client).keys()
    seen = read(client, key, last).json()
    assert seen["kinds"] == {"new_ticket": 1, "comment": 1}

    def change(**what: Any) -> None:
        version = call(client, OWNER, "GET", f"/tickets/{key}")["ticket"]["version"]
        call(client, OWNER, "PATCH", f"/tickets/{key}", {**what, "version": version})

    change(priority="high")  # no text: no obstacle
    assert read(client, key, last).json()["code"] == seen["code"]
    change(bodyMarkdown="Do NOT deploy.")
    refused = read(client, key, last, seen)
    assert refused.status_code == 409
    assert "nothing was changed now. Run it again without --confirm" in refused.text
    assert waiting(client).keys() == start
    seen = read(client, key, last).json()  # the change came before this count
    assert (seen["kinds"], seen["left"]) == ({"comment": 1}, {"edited": 1})
    mine = call(client, LEAD, "POST", f"/tickets/{key}/comments", {"bodyMarkdown": "Read it."})
    own = mine["comment"]["id"]
    assert read(client, key, own).json()["count"] == 2  # written after the change
    change(title="Another title")
    assert read(client, key, own).json()["left"] == {"edited": 1}


def test_a_card_opened_and_answered_after_the_count_stays(client: TestClient) -> None:
    key = ticket(client)
    last = comment(client, key)
    seen = read(client, key, last).json()
    call(client, LEAD, "POST", f"/tickets/{key}/grill", {"questions": ["Which one?"]})
    call(client, OWNER, "POST", f"/tickets/{key}/grill/1/answer", {"text": "The first."})
    done = read(client, key, last, seen).json()
    assert (done["count"], done["left"]) == (2, {"question_or_answer": 1})
    assert len(waiting(client)) == 1


def test_the_comment_must_be_on_that_ticket_and_a_settle_code_is_not_a_read_code(
    client: TestClient,
) -> None:
    key = ticket(client)
    gone, last = comment(client, key), comment(client, key)
    call(client, OWNER, "DELETE", f"/comments/{gone}")
    for wrong in (gone, comment(client, ticket(client)), "cm_NONE"):
        said = read(client, key, wrong)
        assert (said.status_code, said.text) == (404, read(client, "AP-99999", wrong).text)
    write(client, "UPDATE deliveries SET state = 'forwarded' WHERE comment_id IS NOT ?", last)
    code = settle(client, later()).json()
    assert code["count"] == read(client, key, last).json()["count"] == 1
    assert read(client, key, last, code).status_code == 409


def test_a_reminder_about_a_quiet_ticket_stays(client: TestClient) -> None:
    """One reminder can sit on ticket A and speak only about B by now; `have-read A` leaves it."""
    key, quiet = ticket(client), ticket(client)
    last = comment(client, key)  # written after the first reminder, and before the second
    write(
        client,
        "UPDATE deliveries SET reason = 'stalled' WHERE comment_id = ?",
        comment(client, key),
    )
    of_key = "ticket_id = (SELECT id FROM tickets WHERE key = ?)"
    write(
        client,
        f"UPDATE deliveries SET reason = 'stalled' WHERE reason = 'new_ticket' AND {of_key}",  # noqa: S608
        key,
    )
    write(
        client,
        "INSERT INTO ticket_watch (ticket_id, state, delivery_id, updated_at) SELECT t.id, 'stalled', d.id, d.created_at"
        " FROM tickets t, deliveries d WHERE t.key = ? AND d.comment_id IS NULL"
        " AND d.ticket_id = (SELECT id FROM tickets WHERE key = ?)",
        quiet,
        key,
    )
    seen = read(client, key, last).json()
    assert (seen["kinds"], seen["left"]) == ({"comment": 1}, {"stalled": 2})


def test_a_held_recipient_and_the_alarm_about_it_are_never_ended(client: TestClient) -> None:
    """The recipient's field is full: its notices wait, and after half an hour the coordinator is told. `have-read` ends a held notice like
    any other, and nothing else: not the hold, and not the alarm, whoever declares."""
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    write(client, "DELETE FROM notifications")
    key, other = ticket(client), ticket(client)
    last = comment(client, key)
    before = read(client, key, last).json()
    got = call(client, POSTMAN, "POST", "/deliveries/claim")["delivery"]
    assert read(client, key, last).json()["left"] == {"being_delivered": 1}
    body = {"attemptId": got["attemptId"], "code": "input_obstructed"}
    call(client, POSTMAN, "POST", f"/deliveries/{got['id']}/retry-later", body)
    assert read(client, key, last, before).status_code == 409  # it was tried since the count
    now = utcnow()
    with write_tx(db) as tx:
        for minutes in (9, 18, 27):  # still full at every look
            at = now + timedelta(minutes=minutes)
            delivery_wait.hold(tx, "press-lead", "input_obstructed", at)
    late = now + timedelta(minutes=31)
    late_deliveries.check(db, late)

    def kept() -> list[Any]:
        # (the line of the alarm says how many there are now, so its words may change)
        rows = db.query("SELECT id, code, sent_at FROM notifications") + db.query(
            "SELECT * FROM meta WHERE key = 'delivery_wait:press-lead'"
        )
        return [tuple(r) for r in rows]

    start = kept()
    alarm = db.query_one("SELECT * FROM notifications")
    assert (alarm["code"], len(start)) == ("deliveries_late", 2)
    seen = read(client, key, last).json()
    assert (seen["kinds"], seen["left"]) == ({"new_ticket": 1, "comment": 1}, {})
    assert read(client, key, last, seen).status_code == 200
    assert kept() == start
    boss = Principal(
        id=alarm["recipient_id"], kind="agent", display_name="b", via="key", agent_role="lead"
    )
    about = {"ticket": other, "through": comment(client, other)}
    assert call(client, boss, "POST", "/deliveries/have-read", about)["count"] == 0
    late_deliveries.check(db, late)
    assert kept() == start  # the other ticket still waits, so the alarm is still true
    assert read(
        client, other, about["through"], read(client, other, about["through"]).json()
    ).json()["settled"]
    late_deliveries.check(db, late)
    delivery_wait.check(db, late)
    assert kept() == []  # nothing waits any more: the alarm goes, and the hold too


def test_right_after_a_login_it_works_and_the_number_that_was_waiting_stays(
    client: TestClient,
) -> None:
    key = ticket(client)
    last = comment(client, key)
    seen, back = read(client, key, last).json(), later()
    row = "INSERT INTO agent_login_state (agent_id, since, cleared_at, held) VALUES ('press-lead', ?, ?, 7)"
    write(client, row, back, back)
    try:
        done = read(client, key, last, seen)
        assert (done.status_code, done.json()["settled"], waiting(client)) == (200, True, {})
        said = needs_login.notice(client.app.state.chl.db)["back"]  # type: ignore[attr-defined]
        assert said == [{"agent": "press-lead", "at": back, "held": 7}]  # "7 messages were waiting"
    finally:
        write(client, "DELETE FROM agent_login_state")


def test_whose_notices_they_are_comes_from_the_key(real_door: Any) -> None:
    owner, origin, _ = half_door(real_door, "owner")
    made = new_ticket(owner, origin, "Read me", assigneeId=PROJECT_LEAD)
    said = owner.post(
        f"/api/tickets/{made['key']}/comments", json={"bodyMarkdown": "Hi."}, headers=origin
    )
    road, body = (
        "/api/deliveries/have-read",
        {"ticket": made["key"], "through": said.json()["comment"]["id"]},
    )
    lead, other = real_door.key(PROJECT_LEAD, "lead"), real_door.key("postman", "lead")
    seen = lead.post(road, json=body, headers=origin).json()
    assert seen["count"] == 2
    sure = {**body, "confirm": {"count": 2, "code": seen["code"]}}
    assert other.post(road, json=body, headers=origin).json()["count"] == 0
    assert other.post(road, json=sure, headers=origin).status_code == 409
    named = {**body, "recipientId": PROJECT_LEAD}
    assert other.post(road, json=named, headers=origin).status_code == 400
    assert owner.post(road, json=sure, headers=origin).status_code == 403  # a person, an admin too
    assert lead.post(road, json=sure, headers=origin).json()["settled"] is True


def test_the_command_shows_the_count_first_and_never_says_delivered(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    said: list[str] = []
    monkeypatch.setattr(cli, "emit", lambda _args, _data, text: said.append(text))
    got = {
        "count": 2,
        "kinds": {"comment": 2},
        "code": "0123456789abcdef",
        "settled": False,
        "left": {"edited": 1},
        "limit": 500,
        "oldNames": {"old-lead": 3},
    }
    row = {"id": "dl_1", "state": "obsolete", "reason": "comment", "recipientId": "a"}
    listed = {"deliveries": [{**row, "attempts": 0, "lastError": "read_by_recipient"}]}
    api = SimpleNamespace(request=lambda method, *_: got if method == "POST" else listed)
    args = argparse.Namespace(ref="AP-1", through="cm_1", confirm=None, code=None)
    cli.cmd_ticket_have_read(api, args)
    assert "nothing changed: 2 comment" in said[0]
    assert "--through cm_1 --confirm 2 --code 0123456789abcdef" in said[0]
    assert "1 edited after that comment was written" in said[0]
    assert "3 more wait under your old name old-lead" in said[0]
    cli.cmd_deliveries_list(api, argparse.Namespace(limit=20, state=None, due=False))
    assert "(declared as read)" in said[1]
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["ticket", "have-read", "--help"])
    told = " ".join(capsys.readouterr().out.split())
    assert "Only if you have really read them" in told
    assert "cannot be undone" in told
    with pytest.raises(cli.CliError):
        cli.cmd_ticket_have_read(api, argparse.Namespace(**{**vars(args), "confirm": 2}))
