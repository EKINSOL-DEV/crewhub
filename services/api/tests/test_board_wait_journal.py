"""CL-853: a board move and its explicit wait are separate actions in one transaction."""

from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import automation_run, waits
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.board import move_ticket
from crewhub_loops.domain.labels import AWAITING_DEPLOY_ID
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from crewhub_loops.domain.tx import Tx
from test_park_kept_every_writer import history, world


def test_the_move_bumps_once_and_only_the_explicit_wait_and_asker_get_the_wait_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _ = world()
    ticket = create_ticket(
        db,
        None,
        actor_id="nick",
        project="demo",
        title="Ready",
        status="in_progress",
        assignee_id="a1",
    )
    tid = ticket["id"]
    with db.write() as conn:
        conn.execute(
            "INSERT INTO ticket_labels (ticket_id, label_id) VALUES (?, ?)",
            (tid, AWAITING_DEPLOY_ID),
        )
    scopes: list[wj.Scope | None] = []
    covered = wj._covered

    def observe(scope: wj.Scope | None, *row: Any) -> bool:
        scopes.append(scope)
        return covered(scope, *row)

    monkeypatch.setattr(wj, "_covered", observe)
    actions = ("ticket.set_wait",)
    entry = wj.Entry("tickets", "update", tid, columns=frozenset({"wait"}), actions=actions)
    wait = wj.Scope(actions, (entry,))
    version = ticket["version"]
    for status, target, move_action, updates in (
        ("review", "nick", "ticket.move_work", 2),  # wait and record_asker
        ("review", "nick", "ticket.reorder", 0),  # same wait
        ("planned", None, "ticket.move_plan", 2),  # wait and the trigger clearing the asker
    ):
        scopes.clear()
        wj.reset_process_state()
        row = move_ticket(
            db,
            None,
            tid,
            actor_id="a1",
            version=version,
            status=status,
            after_id=None,
            waiting_on_id=target,
        )
        version += 1
        assert row["version"] == version
        assert row["waiting_on_id"] == target
        assert row["waiting_asker_id"] == ("a1" if target else None)
        move = scopes[0]
        assert move and move.actions == (move_action,)
        expected = {("tickets", "update", "covered"): 1 + updates}
        if move_action == "ticket.move_work":
            expected[("ticket_labels", "delete", "covered")] = 1
            assert scopes == [move, move, wait, wait]
        else:
            assert scopes == [move] + [wait] * updates
        assert wj.counts() == expected
    assert history(db, tid, "waiting_on") == [("a1", None, "nick"), ("a1", "nick", None)]


def test_a_refused_wait_leaves_the_move_and_version_untouched() -> None:
    db, _ = world()
    ticket = create_ticket(
        db, None, actor_id="nick", project="demo", title="Waiting", assignee_id="a1"
    )
    wj.reset_process_state()
    with pytest.raises(ApiError) as refused:
        move_ticket(
            db,
            None,
            ticket["id"],
            actor_id="a2",
            version=ticket["version"],
            status="review",
            after_id=None,
            waiting_on_id="nick",
        )
    assert refused.value.code == "forbidden"
    assert get_ticket(db, ticket["id"]) == ticket
    assert wj.counts() == {}


def test_the_wait_scope_ends_before_events_and_does_not_cover_an_implicit_wait(
    strict_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _ = world()
    ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Waiting")
    tid = ticket["id"]
    emit = Tx.emit

    def at_event(tx: Tx, event: str, **kwargs: Any) -> int:
        if event == "ticket.updated":
            assert not tx.query("SELECT scope_id FROM temp.write_scope_open")
        return emit(tx, event, **kwargs)

    def after_move(tx: Tx) -> None:
        # A later caller using the same helper without opting in, as Grill does.
        waits.set_wait(tx, get_ticket(tx, tid), "nick", "a2", False)

    wj.sandbox(db)  # intentionally inject a later, unscoped write
    monkeypatch.setattr(Tx, "emit", at_event)
    monkeypatch.setattr(automation_run, "run", after_move)
    move_ticket(
        db,
        None,
        tid,
        actor_id="nick",
        version=ticket["version"],
        status="planned",
        after_id=None,
        waiting_on_id="a1",
    )
    rows, off = wj.sandbox_take()
    assert not off
    assert [(table, op, obj) for table, op, obj, _ in rows] == [("tickets", "update", tid)]
