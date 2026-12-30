"""A shared ticket UPDATE must account for its own effects under any surrounding scope."""

import sqlite3
from collections.abc import Iterator
from typing import Any

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import archive, membership_handoff, relations, waits
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.board import move_ticket
from crewhub_loops.domain.ticket_write import Assignment, change_assignee, change_ticket
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from test_park_kept_every_writer import history, parked_ticket, world


@pytest.fixture
def db(strict_on: None) -> Iterator[Database]:
    database, _ = world()
    yield database
    database.close()


def test_a_link_covers_only_one_bump_on_each_ticket(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    before, other = [
        create_ticket(db, None, project="demo", actor_id="nick", title=title)
        for title in ("Blocked", "First")
    ]
    tid = before["id"]

    def replay(tx: Tx, ticket_id: str, *, now: str, **evidence: Any) -> None:
        change_ticket(tx, ticket_id, now=now, **evidence)
        if ticket_id == tid:
            change_ticket(tx, tid, now=now)
            change_ticket(tx, tid, now=now, **evidence)

    monkeypatch.setattr(relations, "change_ticket", replay)
    wj.reset_process_state()
    wj.sandbox(db)
    relations.add_block(db, None, tid, blocker_ref=other["id"], actor_id="nick")
    # Observation leaves all three writes intact. The second and third have no evidence.
    assert get_ticket(db, tid)["version"] == before["version"] + 3
    assert get_ticket(db, other["id"])["version"] == other["version"] + 1
    rows, off = wj.sandbox_take()
    assert not off and [obj for _, _, obj, _ in rows] == [tid, tid]
    assert wj.counts()[("tickets", "update", "covered")] == 2


def waiting(db: Database) -> sqlite3.Row:
    row = create_ticket(
        db, None, project="demo", actor_id="nick", title="Question", assignee_id="a1"
    )
    ticket = move_ticket(
        db,
        None,
        row["id"],
        actor_id="a1",
        version=row["version"],
        status="review",
        after_id=None,
        waiting_on_id="nick",
    )
    assert ticket["waiting_asker_id"] == "a1"
    return ticket


@pytest.mark.parametrize("change", ["none", "target", "field", "value", "bump", "action"])
def test_withdrawal_covers_only_the_checked_clear_and_its_asker_trigger(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    ticket = waiting(db)
    target = waiting(db) if change == "target" else ticket

    def intercept(tx: Tx, tid: str, sets: dict[str, Any], **kwargs: Any) -> None:
        if change == "field":
            # Both fields belong to the same journal group.
            sets["waiting_asker_id"] = sets.pop("waiting_on_id")
        elif change == "value":
            sets["waiting_on_id"] = "lead"
        elif change == "bump":
            kwargs["bump"] = False
        change_ticket(tx, target["id"], sets, **kwargs)

    monkeypatch.setattr(waits, "change_ticket", intercept)
    wj.reset_process_state()
    if change != "none":
        wj.sandbox(db)
    with (
        write_tx(db) as tx,
        wj.authorize(tx, ("ticket.set_wait",), (wj.Entry("tickets", "update", None),)),
    ):
        if change == "action":
            invalid: Any = "ticket.assign"
            waits.clear_withdrawn(tx, ticket, "nick", action=invalid)
        else:
            waits.withdraw(tx, ticket["id"], "nick")
    after = get_ticket(db, target["id"])
    assert after["version"] == target["version"] + (change != "bump")
    assert after["waiting_asker_id"] is None
    assert after["waiting_on_id"] == {"field": "nick", "value": "lead"}.get(change)
    if change == "target":
        assert get_ticket(db, ticket["id"]) == ticket
    outcome = "covered" if change == "none" else "uncovered"
    assert wj.counts() == {("tickets", "update", outcome): 1 if change == "field" else 2}


def test_an_unused_withdrawal_cannot_be_carried_into_a_later_transaction(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket = waiting(db)
    captured: dict[str, Any] = {}

    def interrupt(tx: Tx, tid: str, sets: dict[str, Any], **kwargs: Any) -> None:
        captured.update(kwargs)
        raise ValueError("cancelled")

    monkeypatch.setattr(waits, "change_ticket", interrupt)
    with pytest.raises(ValueError, match="cancelled"), write_tx(db) as tx:
        waits.withdraw(tx, ticket["id"], "nick")
    assert get_ticket(db, ticket["id"]) == ticket
    wj.reset_process_state()
    wj.sandbox(db)
    with (
        write_tx(db) as tx,
        wj.authorize(tx, ("ticket.withdraw_wait",), (wj.Entry("tickets", "update", ticket["id"]),)),
    ):
        change_ticket(tx, ticket["id"], {"waiting_on_id": None}, **captured)
    assert get_ticket(db, ticket["id"])["waiting_asker_id"] is None
    assert wj.counts() == {("tickets", "update", "uncovered"): 2}


def test_an_unknown_action_cannot_cover_an_assignment_or_its_park_reset(db: Database) -> None:
    tid = parked_ticket(db, by="lead")
    wj.reset_process_state()
    wj.sandbox(db)
    with (
        write_tx(db) as tx,
        wj.authorize(tx, ("ticket.assign",), (wj.Entry("tickets", "update", tid),)),
    ):
        intent = Assignment(tx.write_identity, tid, "nick", "lead", ("ticket.typo",))
        change_assignee(tx, tid, "nick", "lead", assignment=intent)
    assert history(db, tid, "assignee")[-1] == ("nick", "a1", "lead")
    assert get_ticket(db, tid)["parked_until"] is None
    assert wj.counts() == {("tickets", "update", "uncovered"): 2}


def test_a_different_actor_cannot_use_the_handoff_for_assignment_or_park_reset(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid = parked_ticket(db, by="lead")
    project = get_ticket(db, tid)["project_id"]

    def substitute(tx: Tx, ticket_id: str, actor_id: str, lead: str, **kwargs: Any) -> None:
        assert actor_id == "nick"
        change_assignee(tx, ticket_id, "a2", lead, **kwargs)

    monkeypatch.setattr(membership_handoff, "change_assignee", substitute)
    wj.reset_process_state()
    wj.sandbox(db)
    with (
        write_tx(db) as tx,
        wj.authorize(tx, ("project.members_remove",), (wj.Entry("tickets", "update", tid),)),
    ):
        membership_handoff.reassign_open_tickets(tx, "nick", project, "a1")
    assert history(db, tid, "assignee")[-1] == ("a2", "a1", "lead")
    assert get_ticket(db, tid)["parked_until"] is None
    assert wj.counts() == {("tickets", "update", "uncovered"): 2}


@pytest.mark.parametrize(
    ("reason", "release_id", "action"),
    [
        ("single", "rl_000000000001", "release.draft"),
        ("release", "rl_000000000001", "release.delete"),
        ("release_deleted", "rl_000000000001", "release.edit"),
        ("release", "", "release.draft"),
    ],
)
def test_a_release_archive_needs_consistent_context(
    db: Database, reason: str, release_id: str, action: archive.ReleaseArchiveAction
) -> None:
    ticket = create_ticket(db, None, project="demo", actor_id="nick", title="Done", status="done")
    wj.reset_process_state()
    wj.sandbox(db)
    with write_tx(db) as tx:
        archive.archive_ticket_tx(
            tx,
            ticket,
            "nick",
            reason=reason,
            release_id=release_id,
            release_action=action,
        )
    assert get_ticket(db, ticket["id"])["archived_at"]
    assert wj.counts() == {("tickets", "update", "uncovered"): 1}
