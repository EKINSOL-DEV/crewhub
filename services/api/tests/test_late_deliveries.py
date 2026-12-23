"""CL-925: the alarm goes by what waits and was not delivered, never by who was woken, and comes back as long as it lasts."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import crewhub as cli
import pytest

from crewhub_loops.auth.deps import Principal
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
    cli.drain_notifications(world)  # the alarm alone
    assert [(one["agent"], one["count"]) for one in page["late"]] == sees
    if who is AGENT:
        assert page == {"late": [], "apart": [], "coordinator": "nobody"}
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
    cli.drain_notifications(world)  # the alarm alone
    assert (one["agent"], one["fieldFull"]) == (LEAD, True)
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
