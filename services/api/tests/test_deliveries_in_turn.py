"""CL-925: on 21/12 hundreds waited for one agent, and nobody else got a ticket notice for two days."""

import pytest

from delivery_host import (  # noqa: F401  (`client` and `world` are fixtures)
    LEAD,
    OTHER,
    World,
    client,
    world,
)

# ruff: noqa: F811


@pytest.mark.parametrize("mode", ["lane", "direct"])
@pytest.mark.parametrize("field", ["empty", "typed"])
def test_many_for_one_keep_nobody_else_waiting(world: World, mode: str, field: str) -> None:
    world.box[LEAD] = field
    world.start(mode)
    world.obeys = False
    world.comments(400, to=LEAD)
    if mode == "lane":
        world.check()  # the postman was woken for the oldest, and did nothing
    world.obeys = True
    world.comments(1, to=OTHER)
    world.check(after=1)
    first = [who for who, _ in world.typed[:5]]  # one round of `deliver next`
    assert (first.count(OTHER), first.count(LEAD)) == (1, 4 if field == "empty" else 0)
