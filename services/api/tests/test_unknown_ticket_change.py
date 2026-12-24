"""CL-853: with the roles on, a change of a ticket whose right nobody knows is refused, and nothing of it stays. In memory."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from typing import Any

import pytest

from agent_table_recorder import WORDS
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    features,
    milestone_members,
    milestones,
    project_access,
    role_asks,
    tickets,
)
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tickets import create_ticket, get_ticket, plain_doc, update_ticket
from crewhub_loops.domain.tx import write_tx
from test_park_kept_every_writer import park, world

EDIT = {"title": "After", "priority": "high", "labels": ["lb_smoke"]}


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch, strict_on: None) -> Iterator[Database]:
    monkeypatch.delenv(wj.ENV, raising=False)
    with closing(world()[0]) as made:
        wj.sandbox(made)  # some writes here are uncovered on purpose
        yield made
        wj.sandbox_take()


@pytest.fixture
def ticket(db: Database) -> sqlite3.Row:
    return create_ticket(db, None, actor_id="nick", project="demo", title="Before")


def stand(monkeypatch: pytest.MonkeyPatch, position: str) -> None:
    monkeypatch.setattr(project_access, "position", lambda _: position)


def patch(db: Database, ticket: sqlite3.Row, actor: str = "nick", **changes: Any) -> sqlite3.Row:
    return update_ticket(
        db, None, ticket["id"], actor_id=actor, version=ticket["version"], changes=changes
    )


def all_of(db: Database, ticket: sqlite3.Row) -> list[list[tuple[Any, ...]]]:
    """The ticket, its labels, its history and its events."""
    return [
        [tuple(row) for row in db.query(f"SELECT * FROM {table} WHERE {key} = ?", (ticket["id"],))]
        for table, key in (
            ("tickets", "id"),
            ("ticket_labels", "ticket_id"),
            ("ticket_history", "ticket_id"),
            ("events", "ticket_id"),
        )
    ]


@pytest.mark.parametrize("journal", ["on", "off"])
def test_a_change_nobody_knows_is_refused_and_the_ticket_stays_as_it_was(
    db: Database, ticket: sqlite3.Row, monkeypatch: pytest.MonkeyPatch, journal: str
) -> None:
    stand(monkeypatch, "on")
    monkeypatch.setenv(wj.ENV, journal)
    before = all_of(db, ticket)
    with monkeypatch.context() as forgotten:
        forgotten.delitem(tickets._PATCH_FIELDS, "priority")
        with pytest.raises(RuntimeError, match="priority"):
            patch(db, ticket, **EDIT)
    assert all_of(db, ticket) == before
    assert patch(db, ticket, **EDIT)["priority"] == "high"  # the same change, once it is known


@pytest.mark.parametrize("position", ["off", "log"])
def test_off_and_log_let_it_through_and_the_journal_shows_it(
    db: Database, ticket: sqlite3.Row, monkeypatch: pytest.MonkeyPatch, position: str
) -> None:
    stand(monkeypatch, position)
    monkeypatch.delitem(tickets._PATCH_FIELDS, "priority")
    wj.sandbox_take()
    assert patch(db, ticket, **EDIT)["priority"] == "high"
    rows, off = wj.sandbox_take()
    assert not off and any(row[0] == "tickets" for row in rows)


def test_what_crewhub_writes_itself_goes_on(
    db: Database, ticket: sqlite3.Row, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An automation and a plugin write as `system` too."""
    stand(monkeypatch, "on")
    changed = patch(db, ticket, role_asks.SYSTEM, **EDIT)
    assert (changed["title"], changed["priority"]) == ("After", "high")


def test_an_account_that_cannot_be_looked_up_is_refused(
    db: Database, ticket: sqlite3.Row, monkeypatch: pytest.MonkeyPatch
) -> None:
    stand(monkeypatch, "on")
    monkeypatch.setattr(tickets, "_ticket_actor_kind", lambda *_: None)
    before = all_of(db, ticket)
    with pytest.raises(RuntimeError, match="title"):
        patch(db, ticket, title="After")
    assert all_of(db, ticket) == before


@pytest.mark.parametrize("journal", ["on", "off"])
@pytest.mark.parametrize("parker", [None, "nick", "a2"])
def test_every_change_of_today_is_known(
    db: Database,
    ticket: sqlite3.Row,
    monkeypatch: pytest.MonkeyPatch,
    parker: str | None,
    journal: str,
) -> None:
    if parker is not None:
        park(db, ticket["id"], by=parker, assignee="a1")
    stand(monkeypatch, "on")
    monkeypatch.setenv(wj.ENV, journal)
    fields: list[dict[str, Any]] = [
        {"title": "T"},
        {"body": plain_doc("B"), "body_text": "B"},
        {"kind": "bug"},
        {"priority": "high"},
        {"assignee_id": "a2"},
        {"waiting_on_id": "lead"},
    ]
    together = {name: value for one in fields for name, value in one.items()}
    for one in (*fields, {"assignee_id": None, "waiting_on_id": None}):
        now = get_ticket(db, ticket["id"])
        assert patch(db, now, **one)["version"] == now["version"] + 1, one
    fresh = create_ticket(db, None, actor_id="nick", project="demo", title="Draft")
    if parker is not None:
        park(db, fresh["id"], by=parker, assignee="a1")
    assert patch(db, get_ticket(db, fresh["id"]), **together)["title"] == "T"


@pytest.mark.parametrize("parker", [None, "lead", "a2"])
def test_a_lead_that_takes_a_ticket_by_setting_a_wait_is_known(
    db: Database, ticket: sqlite3.Row, monkeypatch: pytest.MonkeyPatch, parker: str | None
) -> None:
    if parker is not None:
        park(db, ticket["id"], by=parker, assignee=None)
    stand(monkeypatch, "on")
    monkeypatch.setattr(role_asks, "ask", lambda *_, **__: None)  # the roles are not the question
    changed = patch(db, get_ticket(db, ticket["id"]), "lead", waiting_on_id="nick")
    assert (changed["assignee_id"], changed["waiting_on_id"]) == ("lead", "nick")


def test_assigning_a_subtask_is_known(
    db: Database, ticket: sqlite3.Row, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = create_ticket(
        db, None, actor_id="nick", project="demo", title="Child", parent=ticket["id"]
    )
    stand(monkeypatch, "on")
    assert patch(db, child, assignee_id="a1")["assignee_id"] == "a1"


def test_a_milestone_and_a_release_are_known(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    features.set_feature(db, None, "demo", features.MILESTONES, True, revision=0, actor_id="nick")
    ms = milestones.create_milestone(db, None, "demo", actor_id="nick", title="Next")
    held = milestone_members.create_held_ticket(
        db, None, ms["id"], actor_id="nick", title="Prepared"
    )
    stand(monkeypatch, "on")
    changed = patch(db, held, milestone_id=None, held=False)
    assert changed["milestone_id"] is None and changed["held_at"] is None


def test_each_field_asks_the_right_that_it_names(
    db: Database, ticket: sqlite3.Row, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two lists say what a field needs: one for the journal and one for the roles."""
    asked: list[str] = []
    monkeypatch.setattr(role_asks, "ask", lambda tx, who, action, *_, **__: asked.append(action))
    written_with = {"body_text": "body", "body_json": "body"}  # the text and its plain copy
    with write_tx(db) as tx:
        for column, (_, action) in tickets._PATCH_FIELDS.items():
            if column == "grill":  # always written with `kind`
                continue
            asked.clear()
            changed = {written_with.get(column, column)}
            tickets._ask_update(tx, "nick", ticket, changed, claimed=False)
            assert asked == [action], column


def _who_decides_problems(words: list[str], sentences: list[str]) -> list[str]:
    proven = [line.split(" | ")[0] for line in words if line.split(" | ")[1:2] == ["proven"]]
    told, found = [], []
    for line in (s for s in sentences if s and not s.startswith("#")):
        table, by, sentence = [*line.split(" | ", 2), "", ""][:3]
        told.append(table)
        if by not in ("roles", "check") or len(sentence.split()) < 2 or not sentence.endswith("."):
            found.append(f"{table}: no word or no sentence")
    found += [f"{t}: no sentence" for t in proven if t not in told]
    found += [f"{t}: not a table marked proven" for t in told if t not in proven]
    return found + [f"{t}: twice" for t in sorted(set(told)) if told.count(t) > 1]


def test_every_table_that_waits_for_its_proof_says_who_decides() -> None:
    """Also after the line of `roles_open` has left: a new table needs its sentence."""
    words = WORDS.read_text(encoding="utf-8").splitlines()
    sentences = WORDS.with_name("who-decides.txt").read_text(encoding="utf-8").splitlines()
    assert _who_decides_problems(words, sentences) == []


def test_a_table_without_a_sentence_and_a_sentence_without_a_table_are_seen() -> None:
    words = ["a | proven | x", "b | old-check | x"]
    good = ["# why", "a | roles | An admin decides."]
    assert _who_decides_problems(words, good) == []
    assert _who_decides_problems([*words, "new | proven | x"], good) == ["new: no sentence"]
    gone = [*good, "gone | check | The owner decides."]
    assert _who_decides_problems(words, gone) == ["gone: not a table marked proven"]
    other = [*good, "b | check | The owner decides."]
    assert _who_decides_problems(words, other) == ["b: not a table marked proven"]
    assert _who_decides_problems(words, [*good, good[1]]) == ["a: twice"]
    for line in ("a", "a | roles", "a | roles | ", "a | nobody | An admin decides."):
        assert _who_decides_problems(words, [line]) == ["a: no word or no sentence"], line
