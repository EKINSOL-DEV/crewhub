"""CL-853: archive actions cover only their own ticket updates, including each subtask."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import archive, features, releases, tutorial
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.ticket_write import TicketChange
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from test_park_kept_every_writer import world


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Database]:
    monkeypatch.delenv(wj.ENV, raising=False)
    database, _ = world()
    yield database
    database.close()


def family(db: Database) -> tuple[str, str]:
    parent = create_ticket(db, None, actor_id="nick", project="demo", title="parent")
    child = create_ticket(
        db, None, actor_id="nick", project="demo", title="child", parent=parent["id"], status="done"
    )
    with db.write() as conn:
        conn.execute(
            "UPDATE tickets SET status = 'done', closed_at = created_at,"
            " waiting_on_id = 'nick', waiting_asker_id = 'lead' WHERE id = ?",
            (parent["id"],),
        )
    return str(parent["id"]), str(child["id"])


@pytest.fixture
def actions(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    observed: list[tuple[str, ...]] = []
    observe = wj.observe

    def capture(tx: Tx) -> None:
        observed.extend(scope.actions for scope in tx.write_scopes.values())
        observe(tx)

    monkeypatch.setattr(wj, "observe", capture)
    return observed


@pytest.mark.parametrize("bulk", [False, True])
def test_archiving_and_restoring_cover_each_ticket_and_clear_the_wait(
    db: Database, actions: list[tuple[str, ...]], bulk: bool
) -> None:
    parent, child = family(db)
    other = create_ticket(db, None, actor_id="nick", project="demo", title="other", status="done")
    version = get_ticket(db, parent)["version"]
    actions.clear()
    wj.reset_process_state()
    if bulk:
        snapshot = [(parent, version), (other["id"], other["version"])]
        count, _ = archive.archive_done(db, None, "demo", actor_id="nick", snapshot=snapshot)
        assert count == 2
    else:
        archive.archive_one(db, None, parent, actor_id="nick", version=version)
    archived = get_ticket(db, parent)
    assert archived["waiting_on_id"] is archived["waiting_asker_id"] is None
    assert archived["version"] == version + 1
    assert archived["archived_at"] and get_ticket(db, child)["archived_at"]
    assert (get_ticket(db, other["id"])["archived_at"] is not None) is bulk
    assert actions == [("ticket.archive",)] * (3 if bulk else 2)
    # One additional UPDATE from the trigger clearing the asker on the parent.
    assert wj.counts() == {("tickets", "update", "covered"): len(actions) + 1}

    actions.clear()
    wj.reset_process_state()
    restored = archive.unarchive(db, None, parent, actor_id="lead", version=version + 1)
    assert restored["archived_at"] is get_ticket(db, child)["archived_at"] is None
    assert restored["version"] == version + 2
    assert actions == [("ticket.unarchive",)] * 2
    assert wj.counts() == {("tickets", "update", "covered"): 2}


@pytest.mark.parametrize(
    ("restore", "unexpected"),
    [
        (False, {"position": 42}),
        (False, {"waiting_on_id": "nick"}),
        (True, {"waiting_on_id": "nick"}),
    ],
)
def test_archive_scope_excludes_another_ticket_other_columns_and_the_event(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    strict_on: None,
    restore: bool,
    unexpected: dict[str, object],
) -> None:
    ticket, other = [
        create_ticket(db, None, actor_id="nick", project="demo", title=name, status="done")
        for name in ("target", "other")
    ]
    tid = str(ticket["id"])
    if restore:
        ticket = archive.archive_one(db, None, tid, actor_id="nick", version=ticket["version"])
    change = archive.change_ticket
    emit = Tx.emit

    def additional_writes(
        tx: Tx, ticket_id: str, sets: dict[str, Any], *, now: str, intent: TicketChange
    ) -> None:
        change(tx, ticket_id, sets, now=now, intent=intent)
        change(tx, other["id"])
        # A ticket without a wait has nothing to clear, even during archive.
        change(tx, ticket_id, unexpected)

    def at_event(tx: Tx, event: str, **kwargs: Any) -> int:
        change(tx, tid)  # even a version bump on the right ticket is outside the scope here
        return emit(tx, event, **kwargs)

    wj.reset_process_state()
    wj.sandbox(db)  # only this transaction has deliberately planted unrelated writes
    monkeypatch.setattr(archive, "change_ticket", additional_writes)
    monkeypatch.setattr(Tx, "emit", at_event)
    operation = archive.unarchive if restore else archive.archive_one
    operation(db, None, tid, actor_id="nick", version=ticket["version"])
    rows, off = wj.sandbox_take()
    assert not off
    assert [obj for _, _, obj, _ in rows] == [other["id"], tid, tid]
    assert wj.counts()[("tickets", "update", "covered")] == 1


def test_draft_members_and_their_children_do_not_borrow_ticket_archive_actions(
    db: Database, actions: list[tuple[str, ...]]
) -> None:
    features.set_feature(db, None, "demo", features.RELEASES, True, revision=0, actor_id="nick")
    parent, child = family(db)
    actions.clear()
    draft = releases.create_release(
        db,
        None,
        "demo",
        actor_id="nick",
        snapshot=[(parent, get_ticket(db, parent)["version"])],
        public_url="https://example.invalid",
    )
    assert get_ticket(db, child)["archived_at"]
    releases.delete_release(
        db, None, draft["id"], actor_id="nick", is_admin=True, revision=draft["revision"]
    )
    assert get_ticket(db, child)["archived_at"] is None
    assert {"ticket.archive", "ticket.unarchive"}.isdisjoint(a for group in actions for a in group)


def test_tutorial_cleanup_does_not_borrow_the_ticket_archive_action(
    db: Database, actions: list[tuple[str, ...]], strict_on: None
) -> None:
    parent, child = family(db)
    actions.clear()
    # Simulate the cleanup caller without opening a tutorial. Unlike a release, it has no
    # release ID. Judge the synthetic transaction's unscoped writes here.
    wj.sandbox(db)
    with write_tx(db) as tx:
        archive.archive_ticket_tx(tx, get_ticket(tx, parent), "nick", reason="tutorial_removed")
    assert get_ticket(db, parent)["archived_at"] and get_ticket(db, child)["archived_at"]
    assert not any("ticket.archive" in group for group in actions)
    rows, off = wj.sandbox_take()
    assert not off
    # The parent's wait also triggers the asker reset.
    assert sorted(obj for _, _, obj, _ in rows) == sorted([parent, parent, child])


def open_tutorial(db: Database, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(tutorial, "_lead_id", lambda tx: "lead")
    sample = tutorial.SampleTicket(title="Example", seedId="demo")
    monkeypatch.setattr(tutorial, "load_sample", lambda path: [sample])
    started = tutorial.start(db, None, actor_id="nick", config_dir=Path("unused"))
    return dict(started["run"])


def test_removing_an_open_tutorial_covers_only_its_tickets_and_wait_reset(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = open_tutorial(db, monkeypatch)
    parent = get_ticket(db, run["sampleKey"])
    child = create_ticket(
        db,
        None,
        project=run["projectSlug"],
        actor_id="nick",
        title="Try it",
        parent=parent["id"],
        waiting_on_id="nick",
    )
    outside = create_ticket(db, None, project="demo", actor_id="nick", title="Keep")
    with db.write() as conn:
        conn.execute("UPDATE tickets SET waiting_asker_id = 'nick' WHERE id = ?", (child["id"],))
    scopes: list[wj.Scope] = []
    observe = wj.observe

    def capture(tx: Tx) -> None:
        scopes.extend(tx.write_scopes.values())
        observe(tx)

    monkeypatch.setattr(wj, "observe", capture)
    wj.reset_process_state()
    removed = tutorial.remove(db, None, actor_id="nick")["run"]
    assert removed["id"] == run["id"] and removed["removedAt"]
    for before in (parent, child):
        after = get_ticket(db, before["id"])
        assert after["archived_at"] and after["version"] == before["version"] + 1
        assert after["waiting_on_id"] is after["waiting_asker_id"] is None
    assert get_ticket(db, outside["id"]) == outside
    with pytest.raises(ApiError) as refused:
        tutorial.remove(db, None, actor_id="nick")
    assert refused.value.code == "not_found"
    assert wj.counts() == {("tickets", "update", "covered"): 3}
    assert len(scopes) == 2
    for scope, ticket in zip(scopes, (parent, child), strict=True):
        assert scope.own_state and not scope.actions
        groups = {"structure", "bookkeeping"}
        if ticket["waiting_on_id"] is not None:
            groups.add("wait")
        assert scope.footprint == (
            wj.Entry(
                "tickets", "update", ticket["id"], columns=frozenset(groups), value=ticket["status"]
            ),
        )


@pytest.mark.parametrize("rollback", [False, True])
def test_failed_removal_evidence_never_covers_or_continues_after_rollback(
    db: Database, monkeypatch: pytest.MonkeyPatch, strict_on: None, rollback: bool
) -> None:
    run = open_tutorial(db, monkeypatch)
    ticket = get_ticket(db, run["sampleKey"])
    other = create_ticket(db, None, project="demo", actor_id="nick", title="Outside")
    query = Tx.query

    def failed(tx: Tx, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        if sql.startswith("SELECT t.id FROM tutorial_runs r"):
            if rollback:
                tx.conn.rollback()
            raise sqlite3.OperationalError("membership lookup unavailable")
        return query(tx, sql, params)

    monkeypatch.setattr(Tx, "query", failed)
    wj.reset_process_state()
    if rollback:
        with pytest.raises(sqlite3.OperationalError, match="membership lookup unavailable"):
            tutorial.remove(db, None, actor_id="nick")
        assert get_ticket(db, ticket["id"]) == ticket
        assert tutorial.view(db)["run"] == run
        assert wj.counts() == {}
    else:
        wj.sandbox(db)  # Deliberately unavailable evidence must leave the update uncovered.
        assert tutorial.remove(db, None, actor_id="nick")["run"]["removedAt"]
        assert get_ticket(db, ticket["id"])["archived_at"]
        assert wj.counts() == {("tickets", "update", "uncovered"): 1}
    assert get_ticket(db, other["id"]) == other


def test_refused_removal_leaves_no_archives_or_evidence(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = open_tutorial(db, monkeypatch)
    ticket = get_ticket(db, run["sampleKey"])

    def busy(tx: Tx, project_id: str) -> dict[str, str]:
        assert get_ticket(tx, ticket["id"])["archived_at"]
        return {"draftRelease": "open"}

    monkeypatch.setattr(tutorial, "project_busy", busy)
    wj.reset_process_state()
    with pytest.raises(ApiError) as refused:
        tutorial.remove(db, None, actor_id="nick")
    assert refused.value.code == "project_busy"
    assert get_ticket(db, ticket["id"]) == ticket
    assert tutorial.view(db)["run"] == run
    assert wj.counts() == {}


def test_tutorial_membership_is_bound_to_the_run_actor_transaction_and_ticket(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = open_tutorial(db, monkeypatch)
    ticket = get_ticket(db, run["sampleKey"])
    other = create_ticket(db, None, project="demo", actor_id="nick", title="Outside")
    project = ticket["project_id"]
    with write_tx(db) as tx:
        old = archive.TutorialRemoval(tx, "nick", run["id"], project)
    with write_tx(db) as tx:
        assert not old.take(tx, ticket, "nick")
        for actor, run_id, pid in (
            ("lead", run["id"], project),
            ("nick", "other", project),
            ("nick", run["id"], other["project_id"]),
        ):
            assert not archive.TutorialRemoval(tx, actor, run_id, pid).take(tx, ticket, actor)
        current = archive.TutorialRemoval(tx, "nick", run["id"], project)
        assert not current.take(tx, other, "nick")
        assert not current.take(tx, ticket, "lead")
        assert current.take(tx, ticket, "nick")
        assert not current.take(tx, ticket, "nick")


def test_a_callback_cannot_claim_tutorial_ownership(db: Database, strict_on: None) -> None:
    ticket = create_ticket(db, None, project="demo", actor_id="nick", title="Outside")

    def always(*args: object) -> bool:
        return True

    generic: Any = always
    wj.reset_process_state()
    wj.sandbox(db)
    with write_tx(db) as tx:
        with wj.authorize(tx, ("ticket.archive",), (wj.Entry("tickets", "update", ticket["id"]),)):
            archive.archive_ticket_tx(
                tx, ticket, "nick", reason="tutorial_removed", tutorial_removal=generic
            )
    assert wj.counts() == {("tickets", "update", "uncovered"): 1}
