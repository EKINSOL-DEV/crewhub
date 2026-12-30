"""CL-853: distinguish a board move, a lead's claim and an explicit wait in one transaction."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import automation_run, features, ready_for_deploy, waits
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.board import move_ticket
from crewhub_loops.domain.labels import AWAITING_DEPLOY_ID, ReadyRemoval, clear_awaiting_deploy
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from test_park_in_planned import T0, park_it
from test_park_kept_every_writer import history, world


def observed_scopes(monkeypatch: pytest.MonkeyPatch) -> list[wj.Scope | None]:
    scopes: list[wj.Scope | None] = []
    covered = wj._covered

    def observe(scope: wj.Scope | None, *row: Any) -> bool:
        scopes.append(scope)
        return covered(scope, *row)

    monkeypatch.setattr(wj, "_covered", observe)
    return scopes


def ready_deletion(tid: str, action: str) -> wj.Scope:
    entry = wj.Entry("ticket_labels", "delete", tid, key=AWAITING_DEPLOY_ID, actions=(action,))
    return wj.Scope((action,), (entry,))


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
    covered = wj._covered
    scopes = observed_scopes(monkeypatch)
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
        assert not covered(move, "tickets", "update", tid, None, "wait", status)
        assert not covered(move, "tickets", "update", tid, None, "assign", status)
        expected = {("tickets", "update", "covered"): 1 + updates}
        if move_action == "ticket.move_work":
            expected[("ticket_labels", "delete", "covered")] = 1
            assert scopes == [move, ready_deletion(tid, move_action), wait, wait]
            assert not covered(move, "ticket_labels", "delete", tid, AWAITING_DEPLOY_ID, "*", None)
        else:
            assert scopes == [move] + [wait] * updates
        assert wj.counts() == expected
    assert history(db, tid, "waiting_on") == [("a1", None, "nick"), ("a1", "nick", None)]
    assert history(db, tid, "labels") == [("a1", ["awaiting-deploy"], [])]


@pytest.mark.parametrize(
    ("status", "rejected", "action"),
    [
        ("backlog", False, "ticket.move_plan"),
        ("planned", False, "ticket.move_plan"),
        ("review", False, "ticket.move_work"),
        ("done", False, "ticket.close"),
        ("done", True, "ticket.reject"),
    ],
)
def test_ready_survives_reordering_and_leaves_under_the_checked_move_only(
    monkeypatch: pytest.MonkeyPatch, status: str, rejected: bool, action: str
) -> None:
    db, _ = world()
    ticket = create_ticket(
        db,
        None,
        actor_id="nick",
        project="demo",
        title="Ready",
        status="in_progress",
        label_ids=[AWAITING_DEPLOY_ID, "lb_smoke"],
    )
    tid = ticket["id"]
    scopes = observed_scopes(monkeypatch)
    reordered = move_ticket(
        db,
        None,
        tid,
        actor_id="nick",
        version=ticket["version"],
        status="in_progress",
        after_id=None,
    )
    (reorder,) = scopes
    assert reorder and reorder.actions == ("ticket.reorder",)
    assert not history(db, tid, "labels")
    scopes.clear()
    moved = move_ticket(
        db,
        None,
        tid,
        actor_id="nick",
        version=reordered["version"],
        status=status,
        after_id=None,
        resolution="rejected" if rejected else None,
        reason="Duplicate" if rejected else None,
    )
    assert moved["status"] == status
    move, deletion = scopes
    assert move and move.actions == (action,) and len(move.footprint) == 1
    assert move.footprint[0].table == "tickets"
    assert deletion == ready_deletion(tid, action)
    assert history(db, tid, "labels") == [("nick", ["awaiting-deploy", "smoke"], ["smoke"])]


def test_an_explicit_unmark_and_its_version_bump_have_distinct_scopes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _ = world()
    features.set_feature(db, None, "demo", features.DEPLOY, True, revision=0, actor_id="nick")
    ticket = create_ticket(
        db,
        None,
        actor_id="nick",
        project="demo",
        title="Ready",
        status="in_progress",
        label_ids=[AWAITING_DEPLOY_ID],
    )
    tid = ticket["id"]
    scopes = observed_scopes(monkeypatch)
    for _ in range(2):
        ticket = ready_for_deploy.set_ready(
            db, None, tid, actor_id="lead", version=ticket["version"], ready=False
        )
    deletion, bump = scopes
    assert deletion == ready_deletion(tid, "ticket.mark_ready")
    assert bump and bump.actions == ("ticket.mark_ready",)
    (entry,) = bump.footprint
    assert entry.object_id == tid and entry.table == "tickets" and entry.columns == {"bookkeeping"}
    assert history(db, tid, "labels") == [("lead", ["awaiting-deploy"], [])]


@pytest.mark.parametrize(
    ("via", "actions"),
    [
        ("missing", None),
        ("other_ticket", ("ticket.mark_ready",)),
        ("unknown", ("ticket.mark_ready",)),
        ("publish", ("ticket.mark_ready",)),
        ("move:in_progress>in_progress:open", ("ticket.reorder",)),
        ("move:in_progress>done:plain", ("ticket.reject",)),
        ("move:in_progress>review:open", ("ticket.move_plan",)),
        ("move:in_progress>review:open", ()),
        ("move:in_progress>review:open", ("ticket.move_work", "ticket.mark_ready")),
        ("move:in_progress>review:open", ["ticket.move_work"]),
        ("move:in_progress>review:open", (["ticket.move_work"],)),
    ],
)
def test_invalid_ready_removal_cannot_inherit_an_outer_label_scope(
    via: str, actions: Any, strict_on: None
) -> None:
    db, _ = world()
    ticket = create_ticket(
        db,
        None,
        actor_id="nick",
        project="demo",
        title="Ready",
        status="in_progress",
        label_ids=[AWAITING_DEPLOY_ID],
    )
    tid = ticket["id"]
    removal = None if via == "missing" else ReadyRemoval(tid, via, actions)
    if via == "other_ticket":
        removal = ReadyRemoval("other", "unmark", actions)
    wj.sandbox(db)  # Deliberately pass invalid evidence under a matching outer scope.
    outer = ready_deletion(tid, "ticket.mark_ready")
    with write_tx(db) as tx, wj.authorize(tx, outer.actions, outer.footprint):
        assert clear_awaiting_deploy(tx, tid, "nick", removal=removal)
        assert not clear_awaiting_deploy(tx, tid, "nick", removal=removal)
    rows, off = wj.sandbox_take()
    assert not off
    assert [(table, op, obj) for table, op, obj, _ in rows] == [("ticket_labels", "delete", tid)]
    assert history(db, tid, "labels") == [("nick", ["awaiting-deploy"], [])]


def test_a_reorder_keeps_the_park_and_leaves_the_ticket_unclaimed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _ = world()
    tid = create_ticket(db, None, actor_id="nick", project="demo", title="Later", status="planned")[
        "id"
    ]
    park_it(db, tid, at=T0, until=T0 + timedelta(hours=1))
    before = get_ticket(db, tid)
    covered = wj._covered
    scopes = observed_scopes(monkeypatch)
    row = move_ticket(
        db, None, tid, actor_id="lead", version=before["version"], status="planned", after_id=None
    )
    assert row["parked_until"] == before["parked_until"] and row["assignee_id"] is None
    assert row["version"] == before["version"] + 1
    (reorder,) = scopes
    assert reorder and reorder.actions == ("ticket.reorder",)
    for column in ("assign", "wait", "park", "move"):
        assert not covered(reorder, "tickets", "update", tid, None, column, "planned")


def test_claim_after_a_move_has_no_second_version_bump_or_park_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _ = world()
    tid = create_ticket(db, None, actor_id="nick", project="demo", title="Start", status="planned")[
        "id"
    ]
    park_it(db, tid, at=T0, until=T0 + timedelta(hours=1))
    version = get_ticket(db, tid)["version"]
    covered = wj._covered
    scopes = observed_scopes(monkeypatch)
    row = move_ticket(
        db, None, tid, actor_id="lead", version=version, status="in_progress", after_id=None
    )
    assert row["parked_until"] is None and row["assignee_id"] == "lead"
    assert row["version"] == version + 1
    assert history(db, tid, "assignee") == [("lead", None, "lead")]
    move, trigger, claim = scopes
    assert move and claim and trigger == move
    assert move.actions == claim.actions == ("ticket.move_work",)
    assert covered(move, "tickets", "update", tid, None, "park", "in_progress")
    assert not covered(move, "tickets", "update", tid, None, "assign", "in_progress")
    assert covered(claim, "tickets", "update", tid, None, "assign", "in_progress")
    for column in ("bookkeeping", "position", "park", "wait", "move"):
        assert not covered(claim, "tickets", "update", tid, None, column, "in_progress")
    wrong = replace(claim, actions=("ticket.assign",))
    assert not covered(wrong, "tickets", "update", tid, None, "assign", "in_progress")
    assert not covered(claim, "tickets", "update", "other", None, "assign", "in_progress")
    assert not covered(claim, "tickets", "update", tid, None, "assign", "planned")


def test_done_clears_an_existing_wait_and_asker_but_a_new_resolution_cannot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _ = world()
    ticket = create_ticket(
        db, None, actor_id="nick", project="demo", title="Waiting", assignee_id="a1"
    )
    tid = ticket["id"]
    waiting = move_ticket(
        db,
        None,
        tid,
        actor_id="a1",
        version=ticket["version"],
        status="review",
        after_id=None,
        waiting_on_id="nick",
    )
    assert waiting["waiting_asker_id"] == "a1"
    covered = wj._covered
    scopes = observed_scopes(monkeypatch)
    done = move_ticket(
        db, None, tid, actor_id="nick", version=waiting["version"], status="done", after_id=None
    )
    assert done["waiting_on_id"] is done["waiting_asker_id"] is None
    close, trigger = scopes
    assert close and close.actions == ("ticket.close",) and close == trigger
    assert covered(close, "tickets", "update", tid, None, "wait", "done")
    scopes.clear()
    rejected = move_ticket(
        db,
        None,
        tid,
        actor_id="nick",
        version=done["version"],
        status="done",
        after_id=None,
        resolution="rejected",
        reason="Out of scope",
    )
    assert rejected["resolution"] == "rejected" and rejected["version"] == done["version"] + 1
    (reject,) = scopes
    assert reject and reject.actions == ("ticket.reject",)
    assert covered(reject, "tickets", "update", tid, None, "move", "done")
    assert not covered(reject, "tickets", "update", tid, None, "wait", "done")


def test_only_the_first_reorder_of_a_done_ticket_with_no_closing_time_repairs_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _ = world()
    row = create_ticket(db, None, actor_id="nick", project="demo", title="Old", status="done")
    tid = row["id"]
    with db.write() as conn:
        conn.execute("UPDATE tickets SET closed_at = NULL WHERE id = ?", (tid,))
    covered = wj._covered
    scopes = observed_scopes(monkeypatch)
    for repairs_time in (True, False):
        scopes.clear()
        row = move_ticket(
            db, None, tid, actor_id="nick", version=row["version"], status="done", after_id=None
        )
        assert row["closed_at"] is not None
        (reorder,) = scopes
        assert reorder and reorder.actions == ("ticket.reorder",)
        assert covered(reorder, "tickets", "update", tid, None, "move", "done") == repairs_time
        assert not covered(reorder, "tickets", "update", tid, None, "wait", "done")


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
