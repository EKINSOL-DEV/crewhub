"""CL-925: a waiting comment or mention that its recipient marked as seen is closed, and only that."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import current_principal
from crewhub_loops.domain import deliveries
from crewhub_loops.domain.tx import write_tx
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


def test_what_was_marked_as_seen_before_is_closed_in_the_name_of_its_recipient(
    world: World,
) -> None:
    world.obeys = False
    world.comments(30, to=LEAD)
    with world.db.write() as conn:  # the version before this one wrote only the mark
        conn.execute("UPDATE deliveries SET seen_at = 'x' WHERE state = 'pending'")
    world.comments(1, to=LEAD)
    world.obeys = True
    world.check()
    assert world.got(LEAD) == 1
    closed = world.db.query(
        "SELECT d.last_error, e.actor_id, count(*) AS n FROM deliveries d JOIN events e"
        " ON json_extract(e.payload, '$.deliveryId') = d.id AND e.type = 'delivery.updated'"
        " WHERE d.seen_at = 'x' AND d.state = 'obsolete' GROUP BY 1, 2"
    )
    assert [tuple(r) for r in closed] == [("seen_by_recipient", LEAD, 30)]


def test_only_its_recipient_marks_a_notice_and_looking_marks_nothing(world: World) -> None:
    world.comments(2, to=LEAD)
    first, second = world.pending()
    key = world.client.app.state.keys[LEAD]  # type: ignore[attr-defined]
    with world.db.write() as conn:
        conn.execute("UPDATE tickets SET waiting_on_id = ? WHERE key = ?", (LEAD, key))
    call(world.client, lead(LEAD), "GET", "/api/agents/me/queue")
    call(world.client, OWNER, "GET", "/api/deliveries")
    call(world.client, OWNER, "GET", f"/api/deliveries/{first}")
    call(world.client, lead(LEAD), "GET", f"/api/tickets/{key}")
    for who in (lead(OTHER), OWNER):
        world.client.app.dependency_overrides[current_principal] = lambda who=who: who  # type: ignore[attr-defined]
        assert world.client.post(f"/api/deliveries/{first}/seen").status_code == 403
    assert world.pending() == [first, second]
    call(world.client, lead(LEAD), "POST", f"/api/deliveries/{first}/seen")
    assert world.pending() == [second]
    row = world.db.query_one("SELECT waiting_on_id FROM tickets WHERE key = ?", (key,))
    assert row["waiting_on_id"] == LEAD  # the ticket still waits for it


@pytest.mark.parametrize(
    ("change", "closes"),
    [
        ("reason = 'mention'", True),
        ("reason = 'dm'", False),
        ("reason = 'stalled'", False),
        ("reason = 'assigned'", False),
        ("state = 'claimed', lease_until = '2999'", False),  # it may be typed right now
    ],
)
def test_the_mark_closes_only_what_is_there_to_read(
    world: World, change: str, closes: bool
) -> None:
    world.comments(1, to=LEAD)
    one = world.pending()[0]
    with world.db.write() as conn:
        conn.execute("PRAGMA ignore_check_constraints = 1")  # a kind without its own rows
        conn.execute(f"UPDATE deliveries SET {change}, seen_at = 'x' WHERE id = ?", (one,))  # noqa: S608
        conn.execute("PRAGMA ignore_check_constraints = 0")
    with write_tx(world.db, None) as tx:
        assert deliveries.settle_seen(tx) == closes


def test_sending_a_marked_notice_again_says_why_not(world: World) -> None:
    world.comments(1, to=LEAD)
    one = world.pending()[0]
    with world.db.write() as conn:
        conn.execute(
            "UPDATE deliveries SET state = 'unroutable', seen_at = 'x' WHERE id = ?", (one,)
        )
    with pytest.raises(ApiError, match="marked this message as seen"):
        deliveries.requeue(world.db, None, one, OWNER.id)
    with world.db.write() as conn:
        conn.execute("UPDATE deliveries SET seen_at = NULL WHERE id = ?", (one,))
    deliveries.requeue(world.db, None, one, OWNER.id)
    assert world.pending() == [one]
