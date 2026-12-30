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
from crewhub_loops.domain.board import move_ticket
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


def column(db: Database, status: str) -> list[tuple[str, float]]:
    """A column as the board shows it."""
    return [
        (str(r["id"]), float(r["position"]))
        for r in db.query(
            "SELECT id, position FROM tickets WHERE status = ? ORDER BY position, id", (status,)
        )
    ]


def copies(db: Database, ticket: sqlite3.Row, count: int, **changes: Any) -> None:
    """Many tickets at once, each like `ticket` with its own id, number and place."""
    with db.write() as conn:
        for n in range(count):
            row = dict(ticket) | changes | {"position": n * 1024.0}
            row |= {"id": f"tk_{changes['number'] + n:012}", "number": changes["number"] + n}
            row["key"] = f"DM-{row['number']}"
            names = ", ".join(row)
            marks = ", ".join("?" * len(row))
            conn.execute(f"INSERT INTO tickets ({names}) VALUES ({marks})", tuple(row.values()))  # noqa: S608


def test_a_hundred_tickets_go_on_top_of_a_full_planned_and_move_no_other_ticket(
    batch: Batch,
) -> None:
    db, ms, (held, _) = batch
    copies(db, held, 100, number=1000)
    copies(db, held, 30, number=2000, status="planned", held_at=None, milestone_id=None)
    backlog, planned = column(db, "backlog"), column(db, "planned")
    given = [f"tk_{n:012}" for n in range(1000, 1100)]

    result, _ = milestone_handoff.hand_off(
        db,
        None,
        ms["id"],
        actor_id="nick",
        revision=ms["revision"],
        tickets=[(i, held["version"]) for i in given],
        request_id="a-hundred",
    )
    after = column(db, "planned")
    assert [i for i, _ in after] == given + [i for i, _ in planned]
    assert after[100:] == planned  # nobody else's place was written
    assert [t["id"] for t in result["tickets"]] == given
    assert {t["version"] for t in result["tickets"]} == {held["version"] + 1}
    told = db.query("SELECT ticket_id FROM deliveries WHERE reason = 'planned' ORDER BY event_seq")
    assert [r["ticket_id"] for r in told] == given
    places = db.query(
        "SELECT json_extract(payload, '$.position') AS p, payload FROM events"
        " WHERE type = 'ticket.moved' ORDER BY seq"
    )
    assert [r["p"] for r in places] == [p for _, p in after[:100]]
    assert not any("renumbered" in r["payload"] for r in places)

    milestone_handoff.withdraw(
        db, None, ms["id"], result["id"], actor_id="nick", revision=ms["revision"] + 1
    )
    assert (column(db, "backlog"), column(db, "planned")) == (backlog, planned)


def test_far_below_zero_a_hand_over_and_an_ordinary_drop_keep_the_order(
    batch: Batch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every hand-over goes above the one before it, so the numbers only get lower."""
    db, ms, tickets = batch
    copies(db, tickets[0], 2, number=2000, status="planned", held_at=None)
    deep = -1024.0 * 1_000_000  # ten thousand hand-overs of a hundred tickets
    with db.write() as conn:
        conn.execute("UPDATE tickets SET position = position + ? WHERE status = 'planned'", (deep,))
    look, open_write = milestone_handoff.top_position, []

    def top(tx: Any, project_id: str, status: str) -> float:
        open_write.append(tx.conn.in_transaction)
        return look(tx, project_id, status)

    monkeypatch.setattr(milestone_handoff, "top_position", top)
    hand_off(batch)
    # the write is open before the places are chosen (BEGIN IMMEDIATE), and stays so until all have
    # moved: nobody can write in between
    assert open_write == [True]
    given = [str(t["id"]) for t in tickets]
    assert [i for i, _ in column(db, "planned")] == [*given, f"tk_{2000:012}", f"tk_{2001:012}"]

    # drop the last one between the two that were handed over, again and again
    order = given
    for ticket_id in (f"tk_{2001:012}", f"tk_{2000:012}"):
        version = get_ticket(db, ticket_id)["version"]
        move_ticket(
            db,
            None,
            ticket_id,
            actor_id="nick",
            version=version,
            status="planned",
            after_id=given[0],
        )
        order = [given[0], ticket_id, *order[1:]]
        assert [i for i, _ in column(db, "planned")][: len(order)] == order
    assert all(p < deep for _, p in column(db, "planned"))
