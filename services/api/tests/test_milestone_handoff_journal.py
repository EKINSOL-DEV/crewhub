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
from test_park_kept_every_writer import world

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


def test_the_handoff_covers_only_its_own_ticket_fields_and_not_the_board_move(
    batch: Batch, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, ms, (held, assigned) = batch
    scopes: list[wj.Scope | None] = []
    covered = wj._covered

    def observe(scope: wj.Scope | None, *row: Any) -> bool:
        scopes.append(scope)
        return covered(scope, *row)

    monkeypatch.setattr(wj, "_covered", observe)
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
