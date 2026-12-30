"""CL-854: who may choose a plugin's word on the status a ticket has already, with the project roles
on: whoever may set that status and edit the fields. The order in the column is another right."""

import sqlite3
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import plugin_status
from crewhub_loops.domain.board import move_ticket
from crewhub_loops.domain.tickets import get_ticket
from test_plugin_status import manifest
from test_role_contents_changes import save
from test_role_giving import db as db
from test_status_rules import _in_force, _make
from test_status_rules_open import _give

ON = ("planned", "in_progress", "review")
WORK = "move:backlog>in_progress:open"


@pytest.fixture
def words(db: Database) -> Database:  # noqa: F811
    named = [(n, on) for on in ON for n in ("one", "two")] + [("one", "done")]
    plugin_status.declare(
        db,
        [
            manifest(
                *(
                    {
                        "id": f"{n}-{on.replace('_', '-')}",
                        "title": f"{n} of {on.replace('_', ' ')}",
                        "on": on,
                        "color": "mist",
                    }
                    for n, on in named
                )
            )
        ],
    )
    with db.write() as conn:
        conn.execute(
            "INSERT INTO project_plugins (project_id,plugin_id,enabled,revision,updated_by,"
            "updated_at) VALUES ('pr_1','demo',1,1,'ada','t')"
        )
    return db


def lay(db: Database, who: str, ticket: sqlite3.Row, word: str | None, **more: Any) -> sqlite3.Row:  # noqa: F811
    now = get_ticket(db, str(ticket["id"]))
    asked = {"status": str(now["status"]), "after_id": None, "word": word, **more}
    return move_ticket(db, None, str(now["id"]), actor_id=who, version=int(now["version"]), **asked)


def held(db: Database, ticket: sqlite3.Row) -> str | None:  # noqa: F811
    row = db.query_one(
        "SELECT status_id FROM ticket_plugin_status WHERE ticket_id = ?", (ticket["id"],)
    )
    return None if row is None else str(row["status_id"])


def refused(db: Database, who: str, ticket: sqlite3.Row, word: str | None, **more: Any) -> str:  # noqa: F811
    before = (tuple(get_ticket(db, str(ticket["id"]))), held(db, ticket))
    with pytest.raises(ApiError) as said:
        lay(db, who, ticket, word, **more)
    assert (tuple(get_ticket(db, str(ticket["id"]))), held(db, ticket)) == before
    detail = said.value.detail or {}
    return str(detail.get("action") or detail.get("needs"))


@pytest.mark.parametrize("status", ["in_progress", "review"])
def test_a_contributor_changes_the_word_and_takes_it_off_but_not_the_order(
    words: Database, status: str
) -> None:
    _give(words, "sam", "contributor")
    other, ticket = _make(words, "ada", status), _make(words, "ada", status)
    _in_force(words)
    name = status.replace("_", "-")
    for word in ("one", "two"):
        after = lay(words, "sam", ticket, f"demo:{word}-{name}")
        assert held(words, ticket) == f"{word}-{name}" and after["position"] == ticket["position"]
    below = {"after_id": str(other["id"])}
    assert refused(words, "sam", ticket, plugin_status.KEEP, **below) == "ticket.reorder"
    assert refused(words, "sam", ticket, None, **below) == "ticket.reorder"
    assert refused(words, "sam", ticket, plugin_status.KEEP) == "ticket.reorder"
    lay(words, "sam", ticket, None)
    assert held(words, ticket) is None


def test_who_may_not_set_the_status_may_not_set_or_take_off_its_word(words: Database) -> None:
    _give(words, "sam", "contributor")
    planned, done = _make(words, "ada", "planned"), _make(words, "ada", "done")
    lay(words, "ada", planned, "demo:one-planned")
    lay(words, "ada", done, "demo:one-done")
    _in_force(words)
    assert refused(words, "sam", planned, "demo:two-planned") == "ticket.move_plan"
    assert refused(words, "sam", planned, None) == "ticket.move_plan"
    assert refused(words, "sam", done, None) == "ticket.close"
    _give(words, "sam", "planner")
    lay(words, "sam", planned, "demo:two-planned")


def test_who_may_set_the_status_and_not_the_fields_may_not_set_its_word(words: Database) -> None:
    _give(words, "sam", "reviewer")  # closes, and edits no fields
    done = _make(words, "ada", "done")
    _in_force(words)
    assert refused(words, "sam", done, "demo:one-done") == "ticket.set_fields"


def test_a_rule_of_the_project_for_the_status_holds_for_its_word(words: Database) -> None:
    _give(words, "sam", "contributor")
    ticket = _make(words, "ada", "in_progress")
    _in_force(words)
    save(words, rules={WORK: "ticket.close"})
    assert refused(words, "sam", ticket, "demo:one-in-progress") == "ticket.close"


def test_a_word_that_changes_nothing_is_no_way_to_touch_a_ticket(words: Database) -> None:
    _give(words, "sam", "viewer")
    ticket = _make(words, "ada", "in_progress")
    lay(words, "ada", ticket, "demo:one-in-progress")
    _in_force(words)
    assert refused(words, "sam", ticket, "demo:one-in-progress") == "ticket.move_work"


def test_a_word_with_a_changed_resolution_asks_for_that_change_too(words: Database) -> None:
    _give(words, "sam", "contributor")
    ticket = _make(words, "ada", "in_progress")
    lay(words, "ada", ticket, plugin_status.KEEP, status="done", resolution="rejected", reason="No")
    _in_force(words)
    assert refused(words, "sam", ticket, "demo:one-done", resolution=None) == "ticket.close"
