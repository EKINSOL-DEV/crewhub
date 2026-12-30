"""A membership removal accounts for each reassignment, before its events fire."""

from typing import Any

import pytest

from crewhub_loops.domain import agents
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from crewhub_loops.domain.tx import Tx
from test_park_kept_every_writer import history, parked_ticket, world


@pytest.mark.parametrize("with_lead", [False, True])
def test_removing_a_member_updates_only_their_open_tickets(
    monkeypatch: pytest.MonkeyPatch, with_lead: bool
) -> None:
    db, _ = world()
    parked = parked_ticket(db)
    ordinary = create_ticket(
        db, None, actor_id="nick", project="demo", title="Open", assignee_id="a1"
    )
    done = create_ticket(
        db, None, actor_id="nick", project="demo", title="Closed", assignee_id="a1", status="done"
    )
    other = parked_ticket(db, assignee="a2")
    if not with_lead:
        with db.write() as conn:
            conn.execute("UPDATE agents SET disabled = 1 WHERE principal_id = 'lead'")
    observed: list[wj.Scope] = []
    judge, emit = wj.observe, Tx.emit

    def capture(tx: Tx) -> None:
        observed.extend(tx.write_scopes.values())
        judge(tx)

    def at_event(tx: Tx, event: str, **kwargs: Any) -> int:
        if event == "ticket.updated":
            assert not tx.query("SELECT scope_id FROM temp.write_scope_open")
        return emit(tx, event, **kwargs)

    monkeypatch.setattr(wj, "observe", capture)
    monkeypatch.setattr(Tx, "emit", at_event)
    wj.reset_process_state()
    for changed in (True, False):
        assert (
            agents.set_membership(
                db, None, "a1", "demo", member=False, actor_id="nick", owner_user_id="nick"
            )
            is changed
        )
    action = ("project.members_remove",)
    expected = []
    for tid, groups in [
        (parked, {"assign", "bookkeeping", "park"}),
        (ordinary["id"], {"assign", "bookkeeping"}),
    ]:
        expected.append(
            wj.Scope(
                action,
                (wj.Entry("tickets", "update", tid, columns=frozenset(groups), actions=action),),
            )
        )
        assert history(db, tid, "assignee")[-1] == ("nick", "a1", "lead" if with_lead else None)
    assert observed == expected
    assert wj.counts() == {("tickets", "update", "covered"): 2}
    assert get_ticket(db, other)["assignee_id"] == "a2"
    assert get_ticket(db, done["id"])["assignee_id"] == "a1"
    db.close()
