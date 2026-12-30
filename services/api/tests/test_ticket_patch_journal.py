"""One ticket edit may need several actions, including for its single version bump."""

import sqlite3
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features, milestone_members, milestones, release_actions
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.labels import AWAITING_DEPLOY_ID as READY
from crewhub_loops.domain.labels import ticket_label_rows
from crewhub_loops.domain.ticket_write import change_ticket
from crewhub_loops.domain.tickets import create_ticket, get_ticket, plain_doc, update_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from test_park_kept_every_writer import draft_release, history, park, world


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch, strict_on: None) -> Iterator[Database]:
    monkeypatch.delenv(wj.ENV, raising=False)
    database, _ = world()
    yield database
    database.close()


@pytest.fixture
def updates(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[wj.Scope | None]]:
    """Inspect the scopes that actually covered a row, including updates from triggers."""
    seen: list[wj.Scope | None] = []
    judge = wj._covered

    def capture(scope: wj.Scope | None, table: str, op: str, *args: Any) -> bool:
        covered = judge(scope, table, op, *args)
        if table == "tickets" and op == "update":
            seen.append(scope if covered else None)
        return covered

    monkeypatch.setattr(wj, "_covered", capture)
    yield seen
    assert wj.enabled()


def expected(ticket: sqlite3.Row, columns: str, *actions: str) -> wj.Scope:
    entry = wj.Entry(
        "tickets",
        "update",
        ticket["id"],
        columns=frozenset(columns.split()),
        value=ticket["status"],
        required_actions=actions,
    )
    return wj.Scope(actions, (entry,))


def patch(db: Database, ticket: sqlite3.Row, actor: str = "nick", **changes: Any) -> sqlite3.Row:
    return update_ticket(
        db, None, ticket["key"], actor_id=actor, version=ticket["version"], changes=changes
    )


def test_text_and_priority_in_one_edit_require_both_actions(
    db: Database, updates: list[wj.Scope | None]
) -> None:
    ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Original")
    changed = patch(db, ticket, title="Edited", priority="high", assignee_id=None)
    assert changed["version"] == ticket["version"] + 1
    assert changed["title"] == "Edited" and changed["priority"] == "high"
    actions = ("ticket.edit_text", "ticket.set_fields")
    assert updates == [
        expected(ticket, group, *actions) for group in ("text fields", "bookkeeping")
    ]
    for scope, group in zip(tuple(updates), ("text,fields", "bookkeeping"), strict=True):
        assert scope is not None
        for action in actions:
            assert not wj._covered(
                replace(scope, actions=(action,)),
                "tickets",
                "update",
                ticket["id"],
                "",
                group,
                ticket["status"],
            )


def test_only_changed_fields_count_and_an_identical_patch_writes_nothing(
    db: Database, updates: list[wj.Scope | None]
) -> None:
    ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Same")
    changed = patch(db, ticket, title="Same", priority="high")
    again = patch(db, changed, title="Same", priority="high")
    assert again["version"] == ticket["version"] + 1
    assert updates == [
        expected(ticket, group, "ticket.set_fields") for group in ("fields", "bookkeeping")
    ]


FIVE = {
    "title": "T",
    "body_json": "{}",
    "body_text": "B",
    "kind": "bug",
    "grill": 1,
    "priority": "high",
}
TEXT, FIELDS = {"title", "body_json", "body_text"}, {"kind", "grill", "priority"}


@pytest.mark.parametrize(
    ("edit", "may"),
    [
        ("release", TEXT),
        ({"title": "Edited"}, TEXT),
        ({"priority": "high"}, FIELDS),
        ({"title": "Edited", "priority": "high"}, TEXT | FIELDS),
    ],
    ids=["release.edit", "ticket.edit_text", "ticket.set_fields", "both"],
)
def test_each_action_covers_its_own_fields_and_not_one_more(
    db: Database, updates: list[wj.Scope | None], edit: Any, may: set[str]
) -> None:
    """The approval of the real edit, with a planted writer inside it: it writes what the action
    may, or that and one field too many."""
    if edit == "release":
        made, ticket_id = draft_release(db)
        updates.clear()
        release_actions.patch_release(
            db, None, made["id"], actor_id="nick", is_admin=True, revision=made["revision"],
            title="Edited",
        )  # fmt: skip
    else:
        ticket_id = create_ticket(db, None, actor_id="nick", project="demo", title="First")["id"]
        patch(db, get_ticket(db, ticket_id), **edit)
    scope = updates[0]
    assert scope is not None
    wj.sandbox(db)  # The planted writer is on purpose.
    for extra in (set(), *({name} for name in FIVE.keys() - may)):
        columns = sorted(may | extra)
        with write_tx(db) as tx:
            tx.execute(
                "UPDATE tickets SET title='Old', body_json='[]', body_text='', kind='task',"
                " grill=0, priority='low' WHERE id=?",
                (ticket_id,),
            )
        updates.clear()
        with write_tx(db) as tx, wj.authorize(tx, scope.actions, scope.footprint):
            tx.execute(
                f"UPDATE tickets SET {', '.join(f'{name}=?' for name in columns)} WHERE id=?",
                (*(FIVE[name] for name in columns), ticket_id),
            )
        assert updates == [None if extra else scope], extra
    wj.sandbox_take()  # leave nothing of it for a later test


@pytest.mark.parametrize(
    ("before", "after", "actions"),
    [
        ([], [READY], ("ticket.mark_ready",)),
        ([READY], [READY, "lb_smoke"], ("ticket.set_fields",)),
        (["lb_smoke", READY], ["lb_smoke"], ("ticket.mark_ready",)),
        ([READY], ["lb_smoke"], ("ticket.mark_ready", "ticket.set_fields")),
    ],
)
def test_label_only_version_uses_the_difference(
    db: Database,
    updates: list[wj.Scope | None],
    before: list[str],
    after: list[str],
    actions: tuple[str, ...],
) -> None:
    ticket = create_ticket(
        db, None, actor_id="nick", project="demo", title="Labels", label_ids=before
    )
    changed = patch(db, ticket, labels=after)
    assert changed["version"] == ticket["version"] + 1
    assert {row["id"] for row in ticket_label_rows(db, ticket["id"])} == set(after)
    assert updates == [expected(ticket, "bookkeeping", *actions)]


def test_a_ready_change_belongs_to_the_version_but_not_the_title_write(
    db: Database, updates: list[wj.Scope | None]
) -> None:
    ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Draft")
    patch(db, ticket, title="Finished", labels=[READY])
    assert updates == [
        expected(ticket, "text", "ticket.edit_text"),
        expected(ticket, "bookkeeping", "ticket.edit_text", "ticket.mark_ready"),
    ]


def test_explicit_subtask_assignment_needs_both_actions_on_the_child_only(
    db: Database, updates: list[wj.Scope | None]
) -> None:
    parent = create_ticket(db, None, actor_id="nick", project="demo", title="Parent")
    child = create_ticket(
        db, None, actor_id="nick", project="demo", title="Child", parent=parent["id"]
    )
    assert patch(db, child, assignee_id="a1")["assignee_id"] == "a1"
    assert get_ticket(db, parent["id"])["version"] == parent["version"]
    assert updates == [
        expected(child, group, "ticket.assign", "ticket.subtask")
        for group in ("assign", "bookkeeping")
    ]


@pytest.mark.parametrize(
    ("fields", "assignee", "actions"),
    [
        ({}, "lead", ("ticket.set_wait",)),
        ({"assignee_id": "lead"}, "lead", ("ticket.assign", "ticket.set_wait")),
        ({"assignee_id": None}, None, ("ticket.set_wait",)),
    ],
)
def test_the_leads_implicit_claim_is_part_of_the_wait(
    db: Database,
    updates: list[wj.Scope | None],
    fields: dict[str, str | None],
    assignee: str | None,
    actions: tuple[str, ...],
) -> None:
    ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Question")
    changed = patch(db, ticket, "lead", waiting_on_id="nick", **fields)
    assert changed["assignee_id"] == assignee and changed["waiting_asker_id"] == "lead"
    asker = wj.Entry(
        "tickets", "update", ticket["id"], columns=frozenset({"wait"}), actions=("ticket.set_wait",)
    )
    assert updates == [
        expected(ticket, "assign wait" if assignee else "wait", *actions),
        wj.Scope(("ticket.set_wait",), (asker,)),
        expected(ticket, "bookkeeping", *actions),
    ]


def test_return_to_parker_covers_the_trigger_even_after_the_park_expired(
    db: Database, updates: list[wj.Scope | None]
) -> None:
    ticket = create_ticket(
        db, None, actor_id="nick", project="demo", title="Deferred", status="in_progress"
    )
    with db.write() as conn:
        conn.execute(
            "UPDATE tickets SET parked_at = '2020-01-01', parked_until = '2020-01-02',"
            " parked_by = 'lead', parked_reason = 'deferred' WHERE id = ?",
            (ticket["id"],),
        )
    changed = patch(db, ticket, assignee_id="lead")
    assert changed["assignee_id"] == "lead" and changed["parked_until"] is None
    assign = expected(ticket, "assign park", "ticket.assign")
    assert updates == [assign, assign, expected(ticket, "bookkeeping", "ticket.assign")]


def test_late_refusal_rolls_back_text_labels_and_version_before_a_new_assignment(
    db: Database, updates: list[wj.Scope | None]
) -> None:
    ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Original")

    def refuse(_: Collection[str]) -> None:
        raise ApiError("validation_error", "Text refused")

    with pytest.raises(ApiError, match="Text refused"):
        update_ticket(
            db,
            None,
            ticket["id"],
            actor_id="nick",
            version=ticket["version"],
            changes={"title": "Rejected", "labels": [READY]},
            check_typed=refuse,
        )
    assert dict(get_ticket(db, ticket["id"])) == dict(ticket)
    assert not ticket_label_rows(db, ticket["id"]) and not history(db, ticket["id"], "title")
    assert not updates
    patch(db, ticket, assignee_id="a1")
    assert updates == [
        expected(ticket, group, "ticket.assign") for group in ("assign", "bookkeeping")
    ]


def test_releasing_a_held_ticket_and_detaching_it_are_separate_actions(
    db: Database, updates: list[wj.Scope | None]
) -> None:
    features.set_feature(db, None, "demo", features.MILESTONES, True, revision=0, actor_id="nick")
    ms = milestones.create_milestone(db, None, "demo", actor_id="nick", title="Next")
    ticket = milestone_members.create_held_ticket(
        db, None, ms["id"], actor_id="nick", title="Prepared"
    )
    changed = patch(db, ticket, milestone_id=None, held=False)
    assert changed["milestone_id"] is None and changed["held_at"] is None
    assert updates == [
        expected(ticket, group, "ticket.milestone", "ticket.release_held")
        for group in ("structure", "bookkeeping")
    ]


def test_a_failed_actor_lookup_does_not_prevent_edits_or_claim_a_user_action(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Before")
    query = Tx.query_one

    def missing(tx: Tx, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        if sql.startswith("SELECT kind FROM principals WHERE id = ?"):
            raise sqlite3.OperationalError("diagnostic unavailable")
        return query(tx, sql, params)

    monkeypatch.setattr(Tx, "query_one", missing)
    wj.reset_process_state()
    wj.sandbox(db)
    changed = patch(db, ticket, title="After", labels=[READY])
    assert changed["title"] == "After" and changed["version"] == ticket["version"] + 1
    assert wj.counts() == {
        ("tickets", "update", "uncovered"): 2,
        ("ticket_labels", "insert", "uncovered"): 1,
    }


def test_an_extra_writer_cannot_reuse_the_version_scope(db: Database) -> None:
    ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Before")
    other = create_ticket(db, None, actor_id="nick", project="demo", title="Other")

    def later(tx: Tx, row: sqlite3.Row) -> None:
        change_ticket(tx, row["id"])
        change_ticket(tx, other["id"])

    wj.reset_process_state()
    wj.sandbox(db)
    update_ticket(
        db,
        None,
        ticket["id"],
        actor_id="nick",
        version=ticket["version"],
        changes={"title": "After"},
        extra=later,
    )
    assert wj.counts() == {
        ("tickets", "update", "covered"): 2,
        ("tickets", "update", "uncovered"): 2,
    }


def test_actor_lookup_that_loses_the_transaction_stops_before_the_update(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Before")
    query = Tx.query_one

    def rolled_back(tx: Tx, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        if sql.startswith("SELECT kind FROM principals WHERE id = ?"):
            tx.conn.rollback()
            raise sqlite3.OperationalError("lookup rolled back")
        return query(tx, sql, params)

    monkeypatch.setattr(Tx, "query_one", rolled_back)
    with pytest.raises(sqlite3.OperationalError, match="lookup rolled back"):
        patch(db, ticket, title="After", labels=[READY])
    assert dict(get_ticket(db, ticket["id"])) == dict(ticket)
    assert not ticket_label_rows(db, ticket["id"])
    assert not history(db, ticket["id"], "title")


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TEMP TABLE write_scope_open",
        "INSERT INTO temp.write_scope_open",
        "DELETE FROM temp.write_scope_open WHERE",
        "DELETE FROM temp.write_journal",
    ],
)
def test_a_journal_rollback_never_splits_a_ticket_edit(
    db: Database, monkeypatch: pytest.MonkeyPatch, statement: str
) -> None:
    ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Before")
    wj.sandbox(db)
    if statement.startswith("CREATE"):
        with db.write() as conn:
            wj._drop(conn)
            conn.execute("DROP TABLE temp.write_journal")
            conn.execute("DROP TABLE temp.write_scope_open")
    original = wj._journal_statement

    @contextmanager
    def fail(
        conn: sqlite3.Connection, sql: str, generated: frozenset[str] = frozenset()
    ) -> Iterator[None]:
        if sql.startswith(statement):
            conn.rollback()
            raise sqlite3.OperationalError("scope rolled back")
        with original(conn, sql, generated):
            yield

    monkeypatch.setattr(wj, "_journal_statement", fail)
    try:
        with pytest.raises(sqlite3.OperationalError, match="scope rolled back"):
            patch(db, ticket, title="After", labels=[READY])
        assert dict(get_ticket(db, ticket["id"])) == dict(ticket)
        assert not ticket_label_rows(db, ticket["id"])
        assert not history(db, ticket["id"], "title")
        assert wj.enabled()
    finally:
        wj.revive()


@pytest.mark.parametrize("parker", [None, "nick", "a2"])
def test_every_field_in_one_edit_names_its_actions_also_while_the_ticket_is_parked(
    db: Database, updates: list[wj.Scope | None], parker: str | None
) -> None:
    """Parked by somebody else the park stays, and back to the one who parked it the park ends."""
    ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Draft")
    if parker is not None:
        park(db, ticket["id"], by=parker, assignee="a1")
        ticket = get_ticket(db, ticket["id"])
    fields = {"title": "T", "body": plain_doc("B"), "body_text": "B", "kind": "bug"}
    fields |= {"priority": "high", "assignee_id": "a2", "waiting_on_id": "lead"}
    changed = patch(db, ticket, labels=["lb_smoke"], **fields)
    assert (changed["title"], changed["assignee_id"]) == ("T", "a2")
    assert (changed["parked_until"] is None) == (parker != "nick")
    parked = " park" if parker is not None else ""
    needs = ("ticket.assign", "ticket.edit_text", "ticket.set_fields", "ticket.set_wait")
    assert updates[0] == expected(ticket, f"text fields wait assign{parked}", *needs)
    assert updates and None not in updates
