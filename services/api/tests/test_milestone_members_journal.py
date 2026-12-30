"""Bulk membership changes cover one ticket update per changed ticket."""

import sqlite3
from collections.abc import Iterator, Sequence

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features, milestones
from crewhub_loops.domain import milestone_members as members
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.ticket_write import TicketChange
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from crewhub_loops.domain.tx import Tx
from test_park_kept_every_writer import world


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Database]:
    monkeypatch.delenv(wj.ENV, raising=False)
    database, _ = world()
    features.set_feature(
        database, None, "demo", features.MILESTONES, True, revision=0, actor_id="nick"
    )
    yield database
    database.close()


def milestone(db: Database, owner: str) -> sqlite3.Row:
    return milestones.create_milestone(
        db, None, "demo", actor_id="nick", title=owner, owner_id=owner
    )


def ticket(db: Database, title: str) -> sqlite3.Row:
    return create_ticket(db, None, actor_id="nick", project="demo", title=title)


def attach(
    db: Database, target: sqlite3.Row, *rows: sqlite3.Row, actor: str = "lead"
) -> tuple[list[sqlite3.Row], list[tuple[sqlite3.Row, sqlite3.Row]]]:
    return members.attach_tickets(
        db,
        None,
        target["id"],
        actor_id=actor,
        revision=target["revision"],
        tickets=[(r["id"], r["version"]) for r in rows],
    )


def test_attach_transfer_and_detach_bump_once_each_and_repeating_an_attach_does_nothing(
    db: Database,
) -> None:
    source, target = milestone(db, "a1"), milestone(db, "a2")
    first, second = ticket(db, "first"), ticket(db, "second")
    wj.reset_process_state()
    (added,), moved = attach(db, source, first, actor="a1")
    assert not moved and added["version"] == first["version"] + 1
    assert attach(db, source, added) == ([], [])
    (joined,), ((transferred, previous),) = attach(db, target, added, second)
    assert previous["id"] == source["id"]
    assert joined["milestone_id"] == transferred["milestone_id"] == target["id"]
    assert transferred["version"] == added["version"] + 1
    assert joined["version"] == second["version"] + 1
    (removed,) = members.detach_tickets(
        db,
        None,
        target["id"],
        actor_id="a2",
        revision=target["revision"],
        tickets=[(first["id"], transferred["version"])],
        reason="finished",
    )
    assert removed["milestone_id"] is None
    assert removed["version"] == transferred["version"] + 1
    log = db.query(
        "SELECT milestone_id, op FROM milestone_members_log WHERE ticket_id = ? ORDER BY history_id",
        (first["id"],),
    )
    assert [tuple(row) for row in log] == [
        (source["id"], "attach"),
        (source["id"], "detach"),
        (target["id"], "attach"),
        (target["id"], "detach"),
    ]
    assert wj.counts() == {("tickets", "update", "covered"): 4}


def test_a_transfer_refused_by_the_source_rolls_back_the_previous_ticket(db: Database) -> None:
    source, target = milestone(db, "a1"), milestone(db, "a2")
    first = ticket(db, "allowed")
    (second,), _ = attach(db, source, ticket(db, "protected"))
    wj.reset_process_state()
    # The target owner can attach the first ticket. The second requires both milestones.
    with pytest.raises(ApiError) as error:
        attach(db, target, first, second, actor="a2")
    assert error.value.code == "forbidden"
    for row in (first, second):
        assert get_ticket(db, row["id"]) == row
    assert not db.query(
        "SELECT 1 FROM milestone_members_log WHERE milestone_id = ?", (target["id"],)
    )
    assert not db.query(
        "SELECT 1 FROM events WHERE ticket_id = ? AND type = 'ticket.updated'", (first["id"],)
    )
    assert wj.counts() == {}


def test_the_membership_scope_excludes_another_ticket_position_and_later_writes(
    db: Database, monkeypatch: pytest.MonkeyPatch, strict_on: None
) -> None:
    target = milestone(db, "a1")
    row, other = ticket(db, "member"), ticket(db, "other")
    change, record = members.change_ticket, members.record
    scopes: list[wj.Scope] = []

    def extra(tx: Tx, tid: str, sets: dict[str, object], *, now: str, intent: TicketChange) -> None:
        change(tx, tid, sets, now=now, intent=intent)
        scopes.extend(tx.write_scopes.values())
        change(tx, other["id"])
        change(tx, tid, {"position": 42})

    def late(tx: Tx, tid: str, actor: str, ops: Sequence[members.Op]) -> None:
        record(tx, tid, actor, ops)
        change(tx, tid)

    monkeypatch.setattr(members, "change_ticket", extra)
    monkeypatch.setattr(members, "record", late)
    wj.reset_process_state()
    wj.sandbox(db)  # Only this transaction contains deliberately unrelated writes.
    attach(db, target, row)
    assert wj.counts() == {
        ("tickets", "update", "covered"): 1,
        ("tickets", "update", "uncovered"): 3,
    }
    (scope,) = scopes
    (entry,) = scope.footprint
    assert scope.actions == entry.actions == ("milestone.members",)
    assert entry.object_id == row["id"]
    assert entry.columns == frozenset({"structure", "bookkeeping"})
