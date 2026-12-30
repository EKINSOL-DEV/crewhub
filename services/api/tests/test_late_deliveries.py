"""CL-925: the alarm goes by what waits and was not delivered, never by who was woken, and comes back as long as it lasts."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from crewhub_loops.auth.deps import Principal
from crewhub_loops.timeutil import to_iso
from delivery_host import (  # noqa: F401  (`client` and `world` are fixtures)
    LEAD,
    OTHER,
    OWNER,
    World,
    call,
    client,
    lead,
    world,
)

# ruff: noqa: F811


def alarms(world: World) -> list[str]:
    return [line for who, line in world.typed if who == world.boss and "NOT DELIVERED" in line]


def late(world: World) -> list[Any]:
    found = call(world.client, OWNER, "GET", "/api/deliveries/late")["late"]
    return [(one["agent"], one["count"], one["why"]) for one in found]


def test_the_alarm_comes_back_while_nothing_is_delivered_also_when_it_was_not_typed(
    world: World,
) -> None:
    world.obeys = False  # it is woken, and refuses
    world.comments(3, to=LEAD)
    world.check()
    world.check(after=29)
    assert (late(world), alarms(world)) == ([], [])
    world.herdr_types = False  # the first alarm does not arrive
    world.check(after=2)
    world.herdr_types = True
    world.typed.clear()
    assert call(world.client, OWNER, "GET", "/api/deliveries/late")["coordinator"] == "not_told"
    world.check(after=29)
    assert alarms(world) == []
    world.check(after=1)
    world.check(after=30)
    assert len(alarms(world)) == 2
    assert call(world.client, OWNER, "GET", "/api/deliveries/late")["coordinator"] == "told"
    assert late(world) == [(LEAD, 3, "not_picked_up")]
    world.now += timedelta(minutes=7)
    assert late(world) == [(LEAD, 3, "watcher_silent")]  # nobody asks for work any more


def test_what_stands_still_on_purpose_is_no_alarm(world: World) -> None:
    world.obeys = False
    world.comments(2, to=LEAD)
    switch = "UPDATE agents SET disabled = ? WHERE principal_id = ?"
    try:
        with world.db.write() as conn:
            conn.execute(switch, (1, LEAD))
        world.check(after=31)
        page = call(world.client, OWNER, "GET", "/api/deliveries/late")
        assert (page["late"], page["coordinator"], alarms(world)) == ([], "nobody", [])
        assert [(one["agent"], one["count"], one["why"]) for one in page["apart"]] == [
            (LEAD, 2, "off")
        ]
    finally:
        with world.db.write() as conn:
            conn.execute(switch, (0, LEAD))


def test_what_others_get_does_not_hide_the_one_that_gets_nothing(world: World) -> None:
    world.comments(1, to=OTHER)
    world.check()  # delivered
    world.obeys = False
    world.comments(2, to=LEAD)
    world.comments(1, to=OTHER)
    world.check(after=31)
    assert len(alarms(world)) == 1
    assert "2 for press-lead (last delivered never)" in alarms(world)[0]
    assert "1 for loop-lead (last delivered 2026-12-21 17:11)" in alarms(world)[0]


def chat_among(world: World, *ids: str) -> None:
    """These waiting comments become chat messages, without the rows a real one has."""
    with world.db.write() as conn:
        conn.execute("PRAGMA ignore_check_constraints = 1")
        for one in ids:
            conn.execute("UPDATE deliveries SET reason = 'dm' WHERE id = ?", (one,))
        conn.execute("PRAGMA ignore_check_constraints = 0")


AGENT = replace(lead(OTHER), operator=True)


@pytest.mark.parametrize(("who", "sees"), [(AGENT, []), (OWNER, [(LEAD, 2)])])
def test_only_chat_waits_and_an_agent_hears_nothing_of_it(
    world: World, who: Principal, sees: list[Any]
) -> None:
    world.obeys = False
    world.comments(2, to=LEAD)
    chat_among(world, *world.pending())
    world.now += timedelta(minutes=31)
    page = call(world.client, who, "GET", "/api/deliveries/late")
    world.drain()
    assert [(one["agent"], one["count"]) for one in page["late"]] == sees
    if who is AGENT:
        assert (page["late"], page["apart"], page["coordinator"]) == ([], [], "nobody")
    assert "2 chat" in alarms(world)[0]  # the alarm counts it, and names nobody
    assert LEAD not in alarms(world)[0]


@pytest.mark.parametrize(("who", "count", "since"), [(AGENT, 2, "17:31"), (OWNER, 3, "17:11")])
def test_beside_ticket_notices_an_agent_hears_neither_number_nor_age_of_chat(
    world: World, who: Principal, count: int, since: str
) -> None:
    world.obeys = False
    world.comments(1, to=LEAD)
    chat_among(world, *world.pending())
    world.now += timedelta(minutes=20)
    world.comments(2, to=LEAD)
    world.now += timedelta(minutes=31)
    (one,) = call(world.client, who, "GET", "/api/deliveries/late")["late"]
    assert (one["count"], one["since"][11:16]) == (count, since)


@pytest.mark.parametrize("chat", [False, True])
def test_a_full_field_is_said_with_a_name_only_where_it_may_be(world: World, chat: bool) -> None:
    world.box[LEAD] = "typed"
    world.comments(9, to=LEAD)
    world.check(after=1)  # tried, and nothing typed
    if chat:
        chat_among(world, *world.pending())
    world.obeys = False
    world.now += timedelta(minutes=31)
    (one,) = call(world.client, OWNER, "GET", "/api/deliveries/late")["late"]
    world.drain()
    assert (one["agent"], one["inTheWay"]) == (LEAD, "input")
    said = "9 chat (a receiver's input field is full)"
    named = f"9 for {LEAD} (input field full, last delivered never)"
    assert (said if chat else named) in alarms(world)[0]
    assert (LEAD in alarms(world)[0]) is not chat


def test_the_postman_is_named_only_where_there_is_one(world: World) -> None:
    world.obeys = False
    world.comments(1, to=LEAD)
    with world.db.write() as conn:  # the next test's host puts it back
        conn.execute("DELETE FROM agent_lanes WHERE agent_id = 'postman'")
    world.check(after=31)
    assert late(world) == [(LEAD, 1, "not_arriving")]
    assert alarms(world)[0].endswith("Look first at the receiver's input field.")


def test_a_silent_watcher_is_said_within_thirty_minutes_also_when_nothing_waits(
    world: World,
) -> None:
    def silent() -> Any:
        return call(world.client, OWNER, "GET", "/api/deliveries/late")["watcherSilentSince"]

    world.comments(1, to=LEAD)
    world.check(after=1)
    assert late(world) == [] and silent() is None
    stopped = world.client.app.state.chl.watcher_asked_at  # type: ignore[attr-defined]
    world.now = stopped + timedelta(minutes=14)
    assert silent() is None  # a restart of the computer or a slow hand-out is no reason yet
    world.now += timedelta(minutes=1)
    assert late(world) == [] and silent() == to_iso(stopped)
    leads = "UPDATE agents SET disabled = ? WHERE role = 'lead' AND disabled != ?"
    try:
        with world.db.write() as conn:
            conn.execute(leads, (1, 1))
        assert silent() is None  # nobody to deliver to
    finally:
        with world.db.write() as conn:
            conn.execute(leads, (0, 0))
    old = world.db.query("SELECT attempted_session, id FROM deliveries")
    with world.db.write() as conn:
        conn.execute("UPDATE deliveries SET attempted_session = NULL")
    assert silent() is None  # nothing was ever handed out: this installation has no watcher
    with world.db.write() as conn:
        for row in old:
            conn.execute("UPDATE deliveries SET attempted_session = ? WHERE id = ?", tuple(row))
    world.check(after=1)
    assert silent() is None


def test_what_does_not_wait_for_the_postman_is_not_late(world: World) -> None:
    world.obeys = False
    world.comments(5, to=LEAD)
    world.comments(1, to=OTHER)
    ids = [r["id"] for r in world.db.query("SELECT id FROM deliveries WHERE state = 'pending'")]
    world.now += timedelta(minutes=31)
    write = "UPDATE deliveries SET {} WHERE id = ?"
    with world.db.write() as conn:
        conn.execute("PRAGMA ignore_check_constraints = 1")  # a run and a wake without own rows
        for one, change in zip(ids, ("reason = 'scheduled'", "reason = 'lane'"), strict=False):
            conn.execute(write.format(change), (one,))
        conn.execute("PRAGMA ignore_check_constraints = 0")
        conn.execute(write.format("attempt_started_at = 'x'"), (ids[2],))

    def counts() -> dict[str, int]:
        return {agent: n for agent, n, _ in late(world)}

    assert counts() == {LEAD: 2, OTHER: 1}
    with world.db.write() as conn:
        conn.execute("INSERT INTO agent_login_state (agent_id, since) VALUES (?, 'x')", (LEAD,))
    assert counts() == {OTHER: 1}  # an expired login has its own notice
    with world.db.write() as conn:
        conn.execute("DELETE FROM agent_login_state")
        conn.execute("INSERT INTO meta VALUES ('dispatch_paused', '1', 'x')")
    page = call(world.client, OWNER, "GET", "/api/deliveries/late")
    assert (page["late"], {one["why"] for one in page["apart"]}) == ([], {"paused"})
    with world.db.write() as conn:
        conn.execute("DELETE FROM meta WHERE key = 'dispatch_paused'")
        conn.execute("UPDATE deliveries SET attempted_session = NULL")
    assert counts() == {}  # nothing was ever handed out: this installation has no watcher


def test_an_agent_that_is_switched_off_is_not_late_but_a_renamed_one_is(world: World) -> None:
    world.obeys = False
    world.comments(2, to=LEAD)
    world.comments(1, to=OTHER)
    world.now += timedelta(minutes=31)
    switch = "UPDATE agents SET disabled = ?, successor_id = ? WHERE principal_id = ?"
    try:
        for successor, left in ((None, 1), (OTHER, 3)):
            with world.db.write() as conn:
                conn.execute(switch, (1, successor, LEAD))
            assert [(agent, n) for agent, n, _ in late(world)] == [(OTHER, left)]
    finally:
        with world.db.write() as conn:
            conn.execute(switch, (0, None, LEAD))


def test_only_an_operator_sees_it_and_an_agent_that_fetches_its_own_is_not_late(
    real_door: Any,
) -> None:
    door = real_door
    refused = {
        "member": door.session("bob", "member"),
        "lead": door.key("some-lead", "lead"),
        "external": door.key("some-bot", "reader"),
    }
    for who, one in refused.items():
        assert one.get("/api/deliveries/late").status_code == 403, who
    owner = door.session(OWNER.id, "admin")
    assert owner.get("/api/deliveries/late").json()["late"] == []
    body = {"project": "acme-press", "title": "T", "assigneeId": "some-lead"}
    headers = {"origin": door.state.settings.public_url}
    made = owner.post("/api/tickets", json=body, headers=headers)
    assert made.status_code == 201, made.text
    with door.db.write() as conn:
        old = "created_at = '2026-01-01T00:00:00.000Z', attempted_session = 's'"
        conn.execute(f"UPDATE deliveries SET {old}")  # noqa: S608 - a constant
    assert [one["agent"] for one in owner.get("/api/deliveries/late").json()["late"]] == [
        "some-lead"
    ]
    with door.db.write() as conn:
        conn.execute("UPDATE deliveries SET recipient_id = 'some-bot'")
    assert owner.get("/api/deliveries/late").json()["late"] == []
