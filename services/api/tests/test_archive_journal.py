"""CL-853: archive actions cover only their own ticket updates, including each subtask."""

from collections.abc import Iterator
from typing import Any

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import archive, features, releases
from crewhub_loops.domain import write_journal as wj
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


@pytest.mark.parametrize("restore", [False, True])
def test_archive_scope_excludes_another_ticket_other_columns_and_the_event(
    db: Database, monkeypatch: pytest.MonkeyPatch, strict_on: None, restore: bool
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

    def additional_writes(tx: Tx, ticket_id: str, sets: dict[str, Any], *, now: str) -> None:
        change(tx, ticket_id, sets, now=now)
        change(tx, other["id"])
        change(tx, ticket_id, {"waiting_on_id": "nick"} if restore else {"position": 42})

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
