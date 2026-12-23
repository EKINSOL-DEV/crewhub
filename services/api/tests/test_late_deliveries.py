"""CL-925: the alarm goes by what waits and was not delivered, never by who was woken, and comes back as long as it lasts."""

from datetime import timedelta
from typing import Any

from delivery_host import (  # noqa: F401  (`client` and `world` are fixtures)
    LEAD,
    OTHER,
    OWNER,
    World,
    call,
    client,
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
