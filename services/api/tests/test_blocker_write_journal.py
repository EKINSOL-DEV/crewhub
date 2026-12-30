"""CL-853: changing a blocker covers one version bump per side, even across projects."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import relations
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.projects import create_project
from crewhub_loops.domain.ticket_write import TicketChange
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from crewhub_loops.domain.tx import Tx
from test_park_kept_every_writer import history, world


def test_link_and_unlink_bump_each_side_once_and_reject_a_repeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _ = world()
    create_project(db, slug="other", key="OT", name="Other", lead_id="lead2")
    blocked = create_ticket(db, None, actor_id="nick", project="demo", title="Waiting")
    blocker = create_ticket(db, None, actor_id="nick", project="other", title="First")
    scopes: list[wj.Scope] = []
    observe = wj.observe

    def capture(tx: Tx) -> None:
        scopes.extend(tx.write_scopes.values())
        observe(tx)

    monkeypatch.setattr(wj, "observe", capture)
    actions = ("ticket.link",)
    for step, (change, error) in enumerate(
        ((relations.add_block, "relation_exists"), (relations.remove_block, "not_found")), 1
    ):
        scopes.clear()
        wj.reset_process_state()
        change(db, None, blocked["key"], blocker_ref=blocker["key"], actor_id="nick")
        with pytest.raises(ApiError) as repeated:
            change(db, None, blocked["key"], blocker_ref=blocker["key"], actor_id="nick")
        assert repeated.value.code == error
        assert relations.is_blocked(db, blocked["id"]) is (step == 1)
        assert len(scopes) == 2
        for ticket in (blocked, blocker):
            tid = ticket["id"]
            assert get_ticket(db, tid)["version"] == ticket["version"] + step
            assert len(history(db, tid, "relation")) == step
            entry = wj.Entry(
                "tickets", "update", tid, columns=frozenset({"bookkeeping"}), actions=actions
            )
            assert wj.Scope(actions, (entry,)) in scopes
        assert wj.counts() == {("tickets", "update", "covered"): 2}


def test_each_scope_excludes_the_other_ticket_and_text_edits(
    monkeypatch: pytest.MonkeyPatch, strict_on: None
) -> None:
    db, _ = world()
    blocked = create_ticket(db, None, actor_id="nick", project="demo", title="Waiting")["id"]
    blocker = create_ticket(db, None, actor_id="nick", project="demo", title="First")["id"]
    wj.reset_process_state()
    wj.sandbox(db)
    bump = relations.change_ticket

    def also_edit(tx: Tx, ticket_id: str, *, now: str, intent: TicketChange) -> None:
        bump(tx, ticket_id, now=now, intent=intent)
        if ticket_id == blocked:
            # Even the other side's version bump belongs to a separate scope.
            bump(tx, blocker, now=now)
            tx.execute("UPDATE tickets SET title = 'unrelated' WHERE id = ?", (blocked,))

    monkeypatch.setattr(relations, "change_ticket", also_edit)
    relations.add_block(db, None, blocked, blocker_ref=blocker, actor_id="nick")
    rows, off = wj.sandbox_take()
    assert not off
    assert sorted(obj for _, _, obj, _ in rows) == sorted([blocker, blocked])
    assert wj.counts()[("tickets", "update", "covered")] == 2
