"""CL-853: on Log a ticket made in another column than Backlog, and an own answer in Review, are
counted apart. The ordinary answer about the move stays, and nothing is refused."""

import sqlite3
from typing import Any

import pytest

from crewhub_loops.auth import role_counts
from crewhub_loops.auth.permission_roles import CONTRIBUTOR
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import held_roles
from crewhub_loops.domain.comments import create_comment, create_comment_in_tx
from crewhub_loops.domain.tickets import update_ticket
from crewhub_loops.domain.tx import write_tx
from test_role_contents_changes import save
from test_role_giving import db as db
from test_status_rules import _in_force, _make
from test_status_rules_open import _give

MOVE, DONE = "ticket.move_plan", "ticket.create_done"


class Kept:
    """What the commits hand to the counter: (kind apart, account, action, answer)."""

    def __init__(self) -> None:
        self.rows: list[Any] = []

    def put(self, rows: list[Any]) -> None:
        self.rows += rows

    def take(self) -> tuple[list[tuple[str, str, str, str]], list[str]]:
        """The rows apart, and the actions of the ordinary questions beside them."""
        rows, self.rows = self.rows, []
        apart = [(r[6], r[9], r[1], r[4]) for r in rows if r[6]]
        return apart, [r[1] for r in rows if not r[6]]


@pytest.fixture
def kept(db: Database, monkeypatch: pytest.MonkeyPatch) -> Kept:
    made = Kept()
    monkeypatch.setitem(role_counts._of, db, made)
    return made


def _on_log(db: Database) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO global_features (key,value,updated_by,updated_at)"
            " VALUES ('roles_enforced','\"log\"','ada','t')"
        )


def test_a_ticket_made_in_another_column_is_counted_apart_with_what_the_roles_say(
    db: Database, kept: Kept
) -> None:
    _give(db, "mate", "contributor")
    _give(db, "sam", "contributor", "planner")
    _on_log(db)
    for who, says in (("mate", "no"), ("sam", "yes")):
        assert _make(db, who, "planned")["status"] == "planned"
        assert kept.take() == (
            [("made in column", who, MOVE, says)],
            [MOVE, "ticket.create"],  # the questions of the day stay what they were
        )
        _make(db, who, "backlog")
        assert kept.take() == ([], ["ticket.create"])


def test_in_done_the_right_of_its_own_counts_and_a_rule_that_says_no_too(
    db: Database, kept: Kept
) -> None:
    _give(db, "sam", "contributor")
    _on_log(db)
    _make(db, "sam", "done")
    assert kept.take() == ([("made in column", "sam", DONE, "no")], [DONE])
    save(db, rules={"move:backlog>done:plain": MOVE})
    kept.take()
    _make(db, "sam", "done")
    assert kept.take() == ([("made in column", "sam", MOVE, "no")], [MOVE, DONE])


@pytest.mark.parametrize("state", ["off", "on"])
def test_off_and_on_count_nothing_apart(db: Database, kept: Kept, state: str) -> None:
    ticket = _waits_on_itself(db, may=True)
    kept.take()
    if state == "on":
        _in_force(db)
    _make(db, "ada", "planned")
    _answer(db, ticket)
    assert kept.take()[0] == []


def _waits_on_itself(db: Database, *, may: bool) -> sqlite3.Row:
    """sam let a ticket in Review wait on themselves; `may`: their roles let them move work."""
    if not may:
        save(db, roles={"contributor": sorted(CONTRIBUTOR.actions - {"ticket.move_work"})})
    _give(db, "sam", "contributor")
    ticket = _make(db, "ada", "review", assignee_id="ada")
    return update_ticket(
        db,
        None,
        str(ticket["id"]),
        actor_id="sam",
        version=ticket["version"],
        changes={"waiting_on_id": "sam"},
    )


def _answer(db: Database, ticket: sqlite3.Row) -> str:
    create_comment(db, None, str(ticket["id"]), actor_id="sam", body={}, body_text="Yes")
    now = db.query_one("SELECT status FROM tickets WHERE id = ?", (ticket["id"],))
    assert now is not None
    return str(now["status"])


@pytest.mark.parametrize(("may", "says"), [(True, "yes"), (False, "no")])
def test_an_own_answer_in_review_is_counted_apart_and_moves_the_ticket_as_today(
    db: Database, kept: Kept, may: bool, says: str
) -> None:
    ticket = _waits_on_itself(db, may=may)
    _on_log(db)
    kept.take()
    assert _answer(db, ticket) == "in_progress"
    apart, ordinary = kept.take()
    assert apart == [("answer in review", "sam", "ticket.move_work", says)]
    assert ordinary.count("ticket.move_work") == 1
    _answer(db, ticket)  # it waits on nobody now: an ordinary comment
    assert kept.take()[0] == []


@pytest.mark.parametrize("what", ["planned", "done", "answer"])
def test_roles_that_cannot_be_read_are_one_fault_and_nothing_apart(
    db: Database, kept: Kept, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    ticket = _waits_on_itself(db, may=True)
    _on_log(db)
    kept.take()
    monkeypatch.setattr(held_roles, "roles_or_fault", lambda *_: 1 / 0)
    if what == "answer":
        assert _answer(db, ticket) == "in_progress"
    else:
        _make(db, "sam", what)
    faults = [row[5] for row in kept.rows if row[5] == "fault"]
    apart, ordinary = kept.take()
    assert (apart, len(faults)) == ([], len(ordinary))
    assert faults


def test_an_answer_to_a_wait_that_another_gave_is_not_counted_apart(
    db: Database, kept: Kept
) -> None:
    _give(db, "sam", "contributor")
    ticket = _make(db, "ada", "review", waiting_on_id="sam")
    _on_log(db)
    kept.take()
    assert _answer(db, ticket) == "in_progress"
    assert kept.take()[0] == []


def test_what_is_taken_back_counts_nothing_and_the_retry_after_it_counts_once(
    db: Database, kept: Kept
) -> None:
    ticket = _waits_on_itself(db, may=False)
    _on_log(db)
    kept.take()
    for goes_on in (False, True):
        try:
            with write_tx(db) as tx:
                create_comment_in_tx(
                    tx,
                    str(ticket["id"]),
                    timestamp_action="comment.create",
                    actor_id="sam",
                    body={},
                    body_text="Yes",
                )
                if not goes_on:
                    raise RuntimeError("taken back")
        except RuntimeError:
            assert kept.take() == ([], [])
    assert kept.take()[0] == [("answer in review", "sam", "ticket.move_work", "no")]
