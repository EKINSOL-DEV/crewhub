"""CL-853: a milestone handoff, its board move and its withdrawal have separate scopes."""

import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features, milestone_handoff, milestone_members, milestones
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from test_park_kept_every_writer import history, world

Batch = tuple[Database, sqlite3.Row, list[sqlite3.Row]]


@pytest.fixture
def batch(monkeypatch: pytest.MonkeyPatch) -> Iterator[Batch]:
    monkeypatch.delenv(wj.ENV, raising=False)
    db, _ = world()
    features.set_feature(db, None, "demo", features.MILESTONES, True, revision=0, actor_id="nick")
    ms = milestones.create_milestone(db, None, "demo", actor_id="nick", title="Next")
    held = milestone_members.create_held_ticket(db, None, ms["id"], actor_id="nick", title="Held")
    assigned = create_ticket(
        db, None, project="demo", actor_id="nick", title="Assigned", assignee_id="lead"
    )
    attached, _ = milestone_members.attach_tickets(
        db,
        None,
        ms["id"],
        actor_id="nick",
        revision=ms["revision"],
        tickets=[(assigned["id"], assigned["version"])],
    )
    wj.reset_process_state()
    yield db, ms, [held, *attached]
    db.close()


def hand_off(batch: Batch) -> tuple[dict[str, Any], bool]:
    db, ms, tickets = batch
    return milestone_handoff.hand_off(
        db,
        None,
        ms["id"],
        actor_id="nick",
        revision=ms["revision"],
        tickets=[(t["id"], t["version"]) for t in tickets],
        request_id="first-batch",
    )


def test_handoff_retry_and_withdraw_change_each_ticket_once_per_direction(batch: Batch) -> None:
    db, ms, tickets = batch
    result, made = hand_off(batch)
    assert made and result["count"] == 2
    assert hand_off(batch) == (result, False)
    for before in tickets:
        current = get_ticket(db, before["id"])
        assert current["version"] == before["version"] + 1
        assert current["status"] == "planned" and current["assignee_id"] == "lead"
        assert current["held_at"] is None
    assert wj.counts() == {("tickets", "update", "covered"): 4}

    restored = milestone_handoff.withdraw(
        db, None, ms["id"], result["id"], actor_id="nick", revision=ms["revision"] + 1
    )
    assert [t.delivery_state for t in restored.tickets] == ["obsolete", "obsolete"]
    for before in tickets:
        current = get_ticket(db, before["id"])
        assert current["version"] == before["version"] + 2
        for field in ("status", "position", "assignee_id", "held_at"):
            assert current[field] == before[field]
    with pytest.raises(ApiError) as repeated:
        milestone_handoff.withdraw(
            db, None, ms["id"], result["id"], actor_id="nick", revision=ms["revision"] + 2
        )
    assert repeated.value.code == "conflict"
    assert wj.counts() == {("tickets", "update", "covered"): 6}


def test_another_recipient_cannot_take_a_batch_containing_an_assigned_ticket(batch: Batch) -> None:
    db, ms, tickets = batch
    held, assigned = tickets
    with pytest.raises(ApiError) as refused:
        milestone_handoff.hand_off(
            db,
            None,
            ms["id"],
            actor_id="nick",
            recipient_id="lead2",
            revision=ms["revision"],
            tickets=[(t["id"], t["version"]) for t in tickets],
            request_id="other-recipient",
        )
    assert refused.value.code == "snapshot_stale"
    assert refused.value.detail["reasons"] == {assigned["id"]: "assigned_other"}
    for before in tickets:
        assert dict(get_ticket(db, before["id"])) == dict(before)
    assert not history(db, held["id"], "assignee")
    assert not db.query("SELECT id FROM milestone_handoffs")
    assert not wj.counts()


def observe_scopes(monkeypatch: pytest.MonkeyPatch) -> list[wj.Scope | None]:
    scopes: list[wj.Scope | None] = []
    covered = wj._covered

    def observe(scope: wj.Scope | None, *row: Any) -> bool:
        scopes.append(scope)
        return covered(scope, *row)

    monkeypatch.setattr(wj, "_covered", observe)
    return scopes


def test_unheld_ticket_only_gains_the_chosen_assignee_before_the_board_move(
    batch: Batch, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, ms, _ = batch
    ticket = create_ticket(db, None, project="demo", actor_id="nick", title="Unassigned")
    tid = ticket["id"]
    attached, _ = milestone_members.attach_tickets(
        db,
        None,
        ms["id"],
        actor_id="nick",
        revision=ms["revision"],
        tickets=[(tid, ticket["version"])],
    )
    covered = wj._covered
    scopes = observe_scopes(monkeypatch)
    milestone_handoff.hand_off(
        db,
        None,
        ms["id"],
        actor_id="nick",
        recipient_id="lead2",
        revision=ms["revision"],
        tickets=[(tid, attached[0]["version"])],
        request_id="chosen-recipient",
    )
    claim, move = scopes
    assert claim and claim.actions == ("milestone.handoff",)
    assert covered(claim, "tickets", "update", tid, None, "assign", "backlog")
    assert not covered(claim, "tickets", "update", tid, None, "structure", "backlog")
    assert move and move.actions == ("ticket.move_plan",)
    assert history(db, tid, "assignee") == [("nick", None, "lead2")]
    assert not history(db, tid, "held")
    assert get_ticket(db, tid)["version"] == attached[0]["version"] + 1
    deliveries = db.query(
        "SELECT recipient_id, reason FROM deliveries WHERE ticket_id = ? ORDER BY event_seq", (tid,)
    )
    assert [tuple(row) for row in deliveries] == [("lead", "new_ticket"), ("lead2", "planned")]


def test_the_handoff_covers_only_its_own_ticket_fields_and_not_the_board_move(
    batch: Batch, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, ms, (held, assigned) = batch
    covered = wj._covered
    scopes = observe_scopes(monkeypatch)
    result, _ = hand_off(batch)
    milestone_handoff.withdraw(
        db, None, ms["id"], result["id"], actor_id="nick", revision=ms["revision"] + 1
    )
    restore = {"bookkeeping", "move", "position"}
    first, move1, second, move2, undo1, undo2 = scopes
    assert move1 and move2 and move1.actions == move2.actions == ("ticket.move_plan",)
    for scope, ticket, groups in (
        (first, held, {"assign", "structure"}),
        (second, assigned, set()),
        (undo1, held, restore | {"assign", "structure"}),
        (undo2, assigned, restore),
    ):
        assert scope is not None and scope.actions == ("milestone.handoff",)
        (entry,) = scope.footprint
        assert entry.columns == groups
        tid = ticket["id"]
        assert not covered(scope, "tickets", "update", "other", None, "", "backlog")
        assert not covered(scope, "tickets", "update", tid, None, "text", "backlog")
        assert not covered(scope, "tickets", "update", tid, None, "", "planned")
        wrong = replace(scope, actions=("ticket.move_plan",))
        assert not covered(wrong, "tickets", "update", tid, None, "", "backlog")
