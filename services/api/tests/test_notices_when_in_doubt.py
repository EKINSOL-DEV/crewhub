"""CL-932: a wrong clock keeps no notice waiting, text of a person wins, and wake-ups go in turn."""

import argparse
import json
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops import timeutil
from crewhub_loops.domain import deliveries
from delivery_host import (  # noqa: F401  (`client` and `world` are fixtures)
    LEAD,
    OTHER,
    World,
    cli,  # not `import crewhub`: another test file loads that a second time
    client,
    watch,
    world,
)

# ruff: noqa: F811

FLUSH = cli.flush_receipts  # the real one: the host replaces it


def claim(world: World, reason: str = "") -> Any:
    return world.request("POST", f"/api/deliveries/claim{reason}")


def states(world: World) -> list[str]:
    rows = world.db.query("SELECT state FROM deliveries WHERE state != 'obsolete' ORDER BY rowid")
    return [str(r["state"]) for r in rows]


def test_a_notice_taken_by_a_wrong_clock_goes_out_again(world: World) -> None:
    world.comments(1, to=LEAD)
    world.now += timedelta(days=1)
    first = claim(world)  # and its client stops
    world.now -= timedelta(days=1)
    world.deliver_next(None)
    assert (world.got(LEAD), states(world)) == (1, ["forwarded"])
    late = f"/api/deliveries/{first['delivery']['id']}/started"
    refused = world.client.request("POST", late, json={"attemptId": first["attemptId"]})
    assert refused.status_code == 409  # the first client comes back: it types nothing


def test_a_notice_put_off_by_a_wrong_clock_goes_out_again(world: World) -> None:
    world.comments(1, to=LEAD)
    world.now += timedelta(days=1)
    first = claim(world)
    later = {"attemptId": first["attemptId"], "code": "recipient_busy"}
    world.request("POST", f"/api/deliveries/{first['delivery']['id']}/retry-later", later)
    world.now -= timedelta(days=1)
    world.deliver_next(None)
    assert (world.got(LEAD), states(world)) == (1, ["forwarded"])


def test_a_notice_that_is_put_off_as_it_should_still_waits(world: World) -> None:
    world.comments(1, to=LEAD)
    first = claim(world)
    later = {"attemptId": first["attemptId"], "code": "recipient_busy"}
    world.request("POST", f"/api/deliveries/{first['delivery']['id']}/retry-later", later)
    world.deliver_next(None)
    assert (world.got(LEAD), states(world)) == (0, ["pending"])


def test_many_old_lines_for_one_do_not_hide_a_new_one_for_another(world: World) -> None:
    with deliveries.write_tx(world.db, None) as tx:
        for n in range(30):
            deliveries.notify_coordinator(tx, code="x", dedupe_key=f"x{n}", subject=f"old {n}")
        first = tx.query_one("SELECT recipient_id FROM notifications LIMIT 1")
        assert first is not None
        other = OTHER if first["recipient_id"] != OTHER else LEAD
        tx.execute(
            "INSERT INTO notifications (id, recipient_id, code, dedupe_key, subject, created_at)"
            " VALUES ('nt_new', ?, 'x', 'new', 'new', ?)",
            (other, timeutil.to_iso(world.now)),
        )
    shown = [row["id"] for row in deliveries.list_notifications(world.db, kinds="all")]
    assert "nt_new" in shown[:2]


def test_a_send_that_started_by_a_wrong_clock_is_not_repeated(world: World) -> None:
    world.comments(1, to=LEAD)
    world.now += timedelta(days=1)
    first = claim(world)
    path = f"/api/deliveries/{first['delivery']['id']}/started"
    world.request("POST", path, {"attemptId": first["attemptId"]})
    world.now -= timedelta(days=1)
    world.deliver_next(None)
    assert (world.typed, states(world)) == ([], ["uncertain"])


def test_a_line_for_the_coordinator_taken_by_a_wrong_clock_is_closed(world: World) -> None:
    with deliveries.write_tx(world.db, None) as tx:
        note = deliveries.notify_coordinator(tx, code="x", dedupe_key="x", subject="x")
    world.now += timedelta(days=1)
    world.request("POST", f"/api/notifications/{note}/claim")
    world.now -= timedelta(days=1)
    world.request("GET", "/api/deliveries/dm-due")
    found = world.db.query_one("SELECT outcome FROM notifications WHERE id = ?", (note,))
    assert found["outcome"] == "uncertain"


@pytest.mark.parametrize(
    ("text", "woken"), [("half a sentence", False), (watch.PROMPT, True), ("", True)]
)
def test_the_postman_is_not_woken_over_text_of_a_person(
    world: World, monkeypatch: pytest.MonkeyPatch, text: str, woken: bool
) -> None:
    stands = SimpleNamespace(state="typed" if text else "empty", text=text)
    free = SimpleNamespace(state="empty", text="")
    monkeypatch.setattr(cli, "read_box", lambda _, who: stands if who == watch.POSTMAN else free)
    world.comments(1, to=LEAD)
    world.check()
    assert world.got(LEAD) == int(woken)
    stands.state, stands.text = "empty", ""
    world.check(after=1)
    assert world.got(LEAD) == 1  # it only waited


@pytest.mark.parametrize(("field", "typed"), [("typed", 0), ("unknown", 0), ("empty", 1)])
def test_the_field_decides_when_the_status_is_not_known(
    world: World, monkeypatch: pytest.MonkeyPatch, field: str, typed: int
) -> None:
    monkeypatch.setattr(cli, "herdr_agent_status", lambda *_: "unknown")
    world.box[LEAD] = field
    world.comments(1, to=LEAD)
    world.deliver_next(None)
    assert world.got(LEAD) == typed


def test_a_receipt_is_confirmed_also_when_nothing_is_due(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    world.comments(1, to=LEAD)
    got = claim(world)
    ids = {"deliveryId": got["delivery"]["id"], "attemptId": got["attemptId"]}
    world.request(
        "POST", f"/api/deliveries/{ids['deliveryId']}/started", {"attemptId": ids["attemptId"]}
    )
    (tmp_path / "receipts").mkdir()
    (tmp_path / "receipts" / f"{ids['attemptId']}.json").write_text(json.dumps(ids))
    monkeypatch.setattr(cli, "flush_receipts", FLUSH)
    world.check()
    assert (states(world), world.typed) == (["forwarded"], [])
    assert list((tmp_path / "receipts").iterdir()) == []


def test_the_list_shows_the_newest_first(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.comments(25, to=OTHER)
    world.comments(1, to=LEAD)
    newest = world.pending()[-1]
    said: list[Any] = []
    monkeypatch.setattr(cli, "emit", lambda _args, data, _text: said.append(data["deliveries"]))
    cli.cmd_deliveries_list(world, argparse.Namespace(limit=20, state=None, due=False))
    assert said[0][0]["id"] == newest


def test_wake_ups_of_leads_go_in_turn(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.comments(2, to=LEAD)
    world.comments(1, to=OTHER)
    now = timeutil.to_iso(world.now)
    with world.db.write() as conn:
        rows = conn.execute(
            "SELECT id, recipient_id FROM deliveries WHERE state = 'pending' ORDER BY rowid"
        ).fetchall()
        for n, row in enumerate(rows):
            conn.execute(
                "INSERT INTO lane_alerts (id, display_seq, host, session, name, pane, agent_session,"
                " episode_seq, kind, category, state, lead_id, ticket_basis, evidence, opened_at)"
                " VALUES (?, ?, 'h', 's', ?, 'p', 'a', 1, 'blocked', 'blocked', 'open', ?, 'none',"
                " '{}', ?)",
                (f"lv_{n}", 9100 + n, f"dev{n}", row["recipient_id"], now),
            )
            conn.execute(
                "UPDATE deliveries SET reason = 'lane', ticket_id = NULL, comment_id = NULL,"
                " lane_alert_id = ? WHERE id = ?",
                (f"lv_{n}", row["id"]),
            )
        for lead in (LEAD, OTHER):
            conn.execute(
                "INSERT INTO lane_observations (host, session, name, pane, status, state_class,"
                " episode_seq, seq, observed_at, received_at, status_since, appeared_at, jobs_state)"
                " SELECT 'h', herdr_session, principal_id, 'p', 'idle', 'quiet', 1, 1, :now, :now,"
                " :now, :now, 'unknown' FROM agents WHERE principal_id = :lead",
                {"now": now, "lead": lead},
            )
    rules = {"lanes": "[]", "leads": json.dumps([LEAD, OTHER]), "all_lanes": 1, "all_leads": 0}
    monkeypatch.setattr(deliveries, "_mode_is_nudge", lambda _: True)
    monkeypatch.setattr(deliveries, "_nudge_params", lambda: rules)
    order = []
    for _ in range(3):
        world.now += timedelta(seconds=1)
        got = claim(world, "?reason=lane")
        order.append(got["delivery"]["recipientId"])
        base, body = f"/api/deliveries/{got['delivery']['id']}", {"attemptId": got["attemptId"]}
        world.request("POST", f"{base}/started", body)
        world.request("POST", f"{base}/forwarded", body)
    assert order == [LEAD, OTHER, LEAD]
