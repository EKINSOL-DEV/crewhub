"""The park and unpark actions cover their own ticket update in the write journal."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.park import park, unpark
from crewhub_loops.domain.tickets import get_ticket
from crewhub_loops.timeutil import to_iso
from test_park_in_planned import T0, park_it, planned
from test_park_kept_every_writer import world


def test_park_replace_and_unpark_change_the_ticket_once_each() -> None:
    db, _ = world()
    tid = planned(db, "waiting")
    version = get_ticket(db, tid)["version"]
    wj.reset_process_state()
    for hours in (1, 2):
        until = T0 + timedelta(hours=hours)
        ticket = park(
            db, None, tid, actor_id="nick", version=version, until=until, reason="waiting", now=T0
        )
        version += 1
        assert ticket["version"] == version
        assert ticket["parked_until"] == to_iso(until)
    for _ in range(2):  # The assignee can clear the park. A repeat changes nothing.
        ticket = unpark(db, None, tid, actor_id="a1", version=ticket["version"])
        assert ticket["parked_until"] is None
        assert ticket["version"] == version + 1
    assert wj.counts() == {("tickets", "update", "covered"): 3}
    events = db.query(
        "SELECT seq FROM events WHERE ticket_id = ? AND type = 'ticket.updated'", (tid,)
    )
    assert len(events) == 3


@pytest.mark.parametrize("action", ["ticket.park", "ticket.unpark"])
def test_the_park_update_excludes_other_tickets_columns_and_actions(
    action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A previous test with a partial schema can leave the journal off outside strict mode.
    wj.revive()
    db, _ = world()
    tid = planned(db, "waiting")
    if action == "ticket.unpark":
        park_it(db, tid, at=T0, until=T0 + timedelta(hours=1))
    scopes: list[wj.Scope | None] = []
    covered = wj._covered

    def observe(scope: wj.Scope | None, *row: Any) -> bool:
        scopes.append(scope)
        return covered(scope, *row)

    # Capture the scope that the journal actually judges, then try three other writes.
    monkeypatch.setattr(wj, "_covered", observe)
    if action == "ticket.park":
        park_it(db, tid, at=T0, until=T0 + timedelta(hours=1))
    else:
        unpark(db, None, tid, actor_id="a1", version=get_ticket(db, tid)["version"])
    assert len(scopes) == 1, f"The journal must judge exactly one {action} update"
    (scope,) = scopes
    assert scope is not None and scope.actions == (action,)
    (entry,) = scope.footprint
    assert entry.columns == frozenset({"park", "bookkeeping"})
    assert not covered(scope, "tickets", "update", "other", None, "park,bookkeeping", None)
    assert not covered(scope, "tickets", "update", tid, None, "park,bookkeeping,text", None)
    other = "ticket.unpark" if action == "ticket.park" else "ticket.park"
    wrong = replace(scope, actions=(other,))
    assert not covered(wrong, "tickets", "update", tid, None, "park,bookkeeping", None)
