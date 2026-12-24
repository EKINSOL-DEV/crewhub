"""CL-929: more than ten ordinary comments that wait for one agent are typed as one line, and none is lost with it. The app, the watcher and
`deliver next` are the real ones, in memory (`World`); the lanes and the typing are fakes."""

import argparse
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, get_args

import crewhub as cli
import pytest

from crewhub_loops import timeutil
from crewhub_loops.contracts.common import DeliveryReason
from crewhub_loops.domain import deliveries
from test_recipient_wait import (  # noqa: F401  (`client` and `world` are fixtures)
    LEAD,
    OTHER,
    OWNER,
    POSTMAN,
    Principal,
    World,
    call,
    client,
    world,
)

# ruff: noqa: F811

AGENT = Principal(id=LEAD, kind="agent", display_name=LEAD, via="key", agent_role="lead")


def lines(world: World) -> list[str]:
    return [line for agent, line in world.typed if agent == LEAD]


def claim(world: World) -> Any:
    return call(world.client, POSTMAN, "POST", "/api/deliveries/claim")


def report(world: World, got: Any, *what: str) -> None:
    for name in what:
        body = {"attemptId": got["attemptId"]} | (
            {"code": "timeout"} if name == "uncertain" else {}
        )
        call(world.client, POSTMAN, "POST", f"/api/deliveries/{got['delivery']['id']}/{name}", body)


def test_a_pile_behind_a_full_field_comes_as_one_line_that_can_be_listed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.comments(30)
    world.comments(11, to=OTHER)
    world.box[LEAD] = "typed"
    world.watch(1)
    world.box = {}
    world.watch(8)
    assert world.states() == {"forwarded": 41}
    assert (len(lines(world)), world.got(OTHER)) == (1, 1)
    assert "] 30 comments on 1 ticket wait for you." in lines(world)[0]
    events = world.db.query_one(
        "SELECT count(DISTINCT json_extract(payload, '$.deliveryId')) AS n FROM events"
        " WHERE type = 'delivery.updated' AND json_extract(payload, '$.state') = 'forwarded'"
        " AND json_extract(payload, '$.deliveryId') IN (SELECT id FROM deliveries"
        " WHERE state = 'forwarded' AND recipient_id = ?)",
        (LEAD,),
    )
    assert events["n"] == 30  # each its own place in the history

    shown: list[str] = []
    monkeypatch.setattr(cli, "emit", lambda _args, _data, text: shown.append(text))
    command = lines(world)[0].split("crewhub queue --line ")[1]
    api = SimpleNamespace(request=lambda method, path: call(world.client, AGENT, method, path))
    cli.cmd_queue(api, argparse.Namespace(line=int(command)))
    ticket = shown[0].split("crewhub ticket comments ")[1].split()[0]
    assert shown[0].startswith("30 on one ticket: ") and " --since 20" in shown[0]
    assert call(world.client, AGENT, "GET", f"/api/tickets/{ticket}/comments")
    with (
        world.db.write() as conn
    ):  # the record is of the last line only: an older one is still known
        conn.execute("DELETE FROM meta WHERE key LIKE 'delivery_summary:%'")
    cli.cmd_queue(api, argparse.Namespace(line=int(command)))
    assert shown[1] == shown[0]
    api = SimpleNamespace(
        request=lambda method, path: call(
            world.client, Principal(**(AGENT.__dict__ | {"id": OTHER})), method, path
        )
    )
    with pytest.raises(cli.CliError, match="not_found"):  # somebody else's line
        cli.cmd_queue(api, argparse.Namespace(line=int(command)))


def test_what_asks_for_something_keeps_its_own_line(world: World) -> None:
    world.comments(16)
    ids = [r["id"] for r in world.db.query("SELECT id FROM deliveries WHERE state = 'pending'")]
    key = world.client.app.state.keys[LEAD]  # type: ignore[attr-defined]
    with world.db.write() as conn:
        conn.execute("UPDATE tickets SET waiting_on_id = ? WHERE key = ?", (LEAD, key))
        for one, reason in zip(ids[1:], ("assigned", "new_ticket"), strict=False):
            conn.execute("UPDATE deliveries SET reason = ? WHERE id = ?", (reason, one))
        conn.execute(
            "UPDATE events SET payload = json_set(payload, '$.automation', json('{\"name\": \"n\"}'))"
            " WHERE seq = (SELECT event_seq FROM deliveries WHERE id = ?)",
            (ids[3],),
        )
    world.chat()
    world.watch(8)
    typed = lines(world)
    assert sum("] 13 comments on 1 ticket wait" in line for line in typed) == 1
    assert len(typed) == 5
    # a person writes after a question of this agent: that can be the answer
    asked = {"text": "Which?", "kind": "question"}
    call(world.client, AGENT, "POST", f"/api/tickets/{key}/progress", asked)
    with world.db.write() as conn:
        conn.execute("UPDATE ticket_progress SET created_at = '2026-01-01T00:00:00.000Z'")
        conn.execute("UPDATE tickets SET waiting_on_id = ? WHERE key = ?", (LEAD, key))
    world.comments(11)
    world.watch(4)
    with world.db.write() as conn:
        conn.execute("DELETE FROM ticket_progress")
        conn.execute("UPDATE tickets SET waiting_on_id = NULL WHERE key = ?", (key,))
    assert len(lines(world)) == 5 + 11


def test_every_other_kind_of_notice_comes_one_by_one(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every kind on a ticket, also one that is added later. Chat, a wake-up, a comment on a report and a
    scheduled task have no ticket (a CHECK of the table), so the line cannot hold them."""
    alone = ("comment", "mention", "dm", "lane", "report_comment", "scheduled")
    others = [r for r in get_args(DeliveryReason) if r not in alone]
    assert {"new_ticket", "assigned", "planned", "stalled"} < set(others)
    # the made-up reminder here has no quiet ticket behind it, so the sweep would end it (CL-925)
    monkeypatch.setattr(deliveries, "stalls_over", lambda *_: [])
    world.comments(11 + len(others))
    ids = [r["id"] for r in world.db.query("SELECT id FROM deliveries WHERE state = 'pending'")]
    with world.db.write() as conn:
        for one, reason in zip(ids[11:], others, strict=True):
            conn.execute("UPDATE deliveries SET reason = ? WHERE id = ?", (reason, one))
    got = claim(world)
    assert "] 11 comments on" in got["route"]["message"]
    report(world, got, "started", "forwarded")
    left = world.db.query("SELECT reason FROM deliveries WHERE state = 'pending'")
    assert sorted(r["reason"] for r in left) == sorted(others)


def test_a_line_nobody_is_sure_of_costs_only_itself_and_a_late_receipt_ends_them(
    world: World,
) -> None:
    world.comments(14)
    first = claim(world)
    assert "] 14 comments on" in first["route"]["message"]
    assert claim(world) is None  # nothing else for this agent while it is in somebody's hands
    report(world, first, "started", "uncertain")
    assert world.states() == {"uncertain": 1, "pending": 13}
    second = claim(world)
    assert "] 13 comments on" in second["route"]["message"]
    assert second["delivery"]["eventSeq"] != first["delivery"]["eventSeq"]
    report(world, first, "forwarded")  # too late: the second line has them now
    assert world.states() == {"forwarded": 1, "claimed": 1, "pending": 12}
    world.comments(1)  # written after the line was made: not in it
    report(world, second, "started", "uncertain", "forwarded")
    assert world.states() == {"forwarded": 14, "pending": 1}


def test_a_line_that_was_not_typed_and_a_damaged_record_lose_nothing(world: World) -> None:
    world.comments(12)
    got = claim(world)
    code = {"attemptId": got["attemptId"], "code": "recipient_busy"}
    path = f"/api/deliveries/{got['delivery']['id']}/retry-later"
    call(world.client, POSTMAN, "POST", path, code)
    assert world.states() == {"pending": 12}
    with world.db.write() as conn:
        conn.execute("UPDATE deliveries SET next_attempt_at = NULL")
    got = claim(world)
    assert "] 12 comments on" in got["route"]["message"]
    with world.db.write() as conn:
        conn.execute("UPDATE meta SET value = '{' WHERE key LIKE 'delivery_summary:%'")
    report(world, got, "started", "forwarded")
    assert world.states() == {"forwarded": 1, "pending": 11}
    with world.db.write() as conn:
        conn.execute("UPDATE deliveries SET state = 'forwarded' WHERE state = 'pending'")
    assert deliveries.list_deliveries(world.db, due=True, transport=True) == []


def test_a_late_receipt_leaves_the_one_that_is_in_somebody_elses_hands(world: World) -> None:
    world.comments(11)
    first = claim(world)
    report(world, first, "started", "uncertain")
    second = claim(world)
    assert "comment on" in second["route"]["message"]  # ten are left: one by one again
    report(world, first, "forwarded")
    assert world.states() == {"forwarded": 10, "claimed": 1}
    report(world, second, "started", "forwarded")  # and that one still ends by its own attempt
    assert world.states() == {"forwarded": 11}


def test_what_the_claim_would_not_send_now_is_not_counted(world: World) -> None:
    world.comments(14)
    ids = [r["id"] for r in world.db.query("SELECT id FROM deliveries WHERE state = 'pending'")]
    slug = world.db.query_one("SELECT slug FROM projects WHERE slug != 'acme-press'")["slug"]
    body = {"project": slug, "title": "T"}
    away = call(world.client, OWNER, "POST", "/api/tickets", body)["ticket"]["id"]
    with world.db.write() as conn:
        conn.execute("UPDATE deliveries SET ticket_id = ? WHERE id = ?", (away, ids[3]))
        conn.execute("UPDATE projects SET archived_at = 'x' WHERE slug = ?", (slug,))
        put_off = timeutil.to_iso(world.now + timedelta(minutes=1))
        conn.execute("UPDATE deliveries SET next_attempt_at = ? WHERE id = ?", (put_off, ids[4]))
    got = claim(world)
    with world.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at = NULL WHERE slug = ?", (slug,))
    assert "] 12 comments on 1 ticket wait" in got["route"]["message"]
    report(world, got, "started", "forwarded")
    assert world.states() == {"forwarded": 12, "pending": 2}


def test_a_new_reply_in_an_old_thread_is_read_with_the_command_behind_the_line(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"project": "acme-press", "title": "T", "assigneeId": LEAD}
    ticket = call(world.client, OWNER, "POST", "/api/tickets", body)["ticket"]["key"]
    monkeypatch.setitem(world.client.app.state.keys, LEAD, ticket)  # type: ignore[attr-defined]
    path = f"/api/tickets/{ticket}/comments"
    old = call(world.client, OWNER, "POST", path, {"bodyMarkdown": "Old."})["comment"]["id"]
    with world.db.write() as conn:
        conn.execute("UPDATE deliveries SET state = 'obsolete'")
    world.now += timedelta(minutes=1)
    world.comments(11)
    world.now += timedelta(minutes=1)
    reply = {"bodyMarkdown": "A reply.", "parentId": old}
    call(world.client, OWNER, "POST", path, reply)
    with world.db.write() as conn:  # a notice is written after its comment
        conn.execute("UPDATE deliveries SET created_at = '2030' WHERE state = 'pending'")
    line = claim(world)["route"]["message"]
    assert "] 12 comments on 1 ticket wait" in line

    shown: list[Any] = []
    monkeypatch.setattr(cli, "COMMENT_PAGE", 1)  # the old thread is on an earlier page
    monkeypatch.setattr(cli, "emit", lambda _args, data, text: shown.append((data, text)))
    api = SimpleNamespace(request=lambda method, path: call(world.client, AGENT, method, path))
    cli.cmd_queue(api, argparse.Namespace(line=int(line.split("--line ")[1])))
    ref, since = shown[0][1].split("crewhub ticket comments ")[1].split(" --since ")
    cli.cmd_ticket_comments(api, argparse.Namespace(ref=ref, since=since, limit=None))
    assert [c["bodyMarkdown"] for c in shown[1][0]["comments"]] == ["A reply.", "W."]


def test_a_server_from_before_the_one_line_gets_one_sentence_and_no_traceback() -> None:
    """After a step back the line is still on the agent's screen; the older server ignores `line`."""
    old = SimpleNamespace(request=lambda *_: {"deliveries": [], "tickets": []})
    with pytest.raises(cli.CliError, match="crewhub ticket comments"):
        cli.cmd_queue(old, argparse.Namespace(line=7))
