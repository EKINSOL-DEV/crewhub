"""CL-853: a project's own rule for a status change is asked at every door of a request."""

import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import crewhub_loops
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import comments
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.comments import CreateCommentRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import board, role_contents
from crewhub_loops.domain.comments import create_comment, create_comment_in_tx
from crewhub_loops.domain.tickets import create_ticket, update_ticket
from crewhub_loops.domain.tx import write_tx
from repo_files import files_in
from test_role_contents_changes import save, show
from test_role_giving import db as db

PLAN = "move:backlog>planned:open"

# Every place that writes a ticket's status or calls what does. ASKS: a request that names the
# status, so the rule of the project is asked. ITSELF: crewhub does it because of something else;
# the preview of a rule names it. A new place turns the test below red: decide which one it is.
ASKS = {
    "domain/board.py::move_ticket",  # the board, the command and the API: the one move route
    "domain/tickets.py::create_ticket",  # a new ticket and a Quick Ask
    "domain/intake_service.py::Intake.accept",  # Backlog or Planned: whoever accepts picks
}
ITSELF = {
    "domain/deploys.py::_move_snapshot",  # deploy_done
    "domain/release_actions.py::_to_review",  # release_published
    "domain/milestone_handoff.py::_hand_off_ticket",  # milestone_handed_off
    "domain/milestone_handoff.py::_restore_ticket",  # handoff_withdrawn
    "domain/comments.py::_review_reply",  # answer_on_review; on a wait of one's own it ASKS
    "domain/releases.py::create_release",  # release_ticket_made
    "domain/milestone_members.py::create_held_ticket",  # always in Backlog
    "domain/tutorial.py::start",  # the tutorial's own project
    "seed/features.py::seed_features",  # the operator's command, no request
}
# What the places above use, and the one field update: its contract has no status.
UNDER = {
    "domain/board.py::_apply_move",
    "domain/tickets.py::create_ticket_in_tx",
    "domain/tickets.py::update_ticket",
    "domain/ticket_write.py::change_ticket",
}
_WRITES = re.compile(
    r"INSERT\s+INTO\s+tickets\b"
    r"|UPDATE\s+tickets\s+SET\s*(?:\{|(?:(?!\bWHERE\b)[^;])*?\bstatus\s*=)"
    r"|\b(?:move|create)_ticket_in_tx\((?!\n?\s*tx: Tx)"
)
_WORDS = ("INTO tickets", "UPDATE tickets", "_ticket_in_tx(", "change_ticket(")
_FUNCTION = re.compile(r"^(class|(?: {4})?(?:async )?def) (\w+)", re.M)


def _places(root: Path) -> set[str]:
    """Functions with such SQL (or SQL whose columns are filled in), with a call of the shared move
    or creation, or with a call of the shared field write beside a field `status`."""
    found = set()
    for file in root.rglob("*.py"):
        source = file.read_text()
        if not any(word in source for word in _WORDS):
            continue
        # name, text, name, text ...: a function runs to the next one, a class only names
        parts, within = _FUNCTION.split(source)[1:], ""
        for kind, name, text in zip(parts[::3], parts[1::3], parts[2::3], strict=True):
            if kind == "class":
                within = f"{name}."
                continue
            if not kind.startswith(" "):
                within = ""
            fields = "change_ticket(" in text and '"status":' in text
            if fields or _WRITES.search(text):
                found.add(f"{file.relative_to(root)}::{within}{name}")
    return found


def test_every_place_that_writes_a_status_is_known() -> None:
    package = Path(crewhub_loops.__file__).parent
    assert _places(package) == ASKS | ITSELF | UNDER
    plugins = package.parents[3] / "plugins"  # beside services/, not in it
    assert files_in(plugins)
    assert _places(plugins) == set()


def _in_force(db: Database) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO global_features (key,value,updated_by,updated_at)"
            " VALUES ('roles_enforced','true','ada','t')"
        )


def _make(db: Database, who: str = "ada", status: str = "backlog", **more: Any) -> sqlite3.Row:
    return create_ticket(
        db, None, actor_id=who, project="alpha", title="A ticket", status=status, **more
    )


def _move(db: Database, who: str, ticket: sqlite3.Row, status: str) -> sqlite3.Row:
    return board.move_ticket(
        db, None, ticket["id"], actor_id=who, version=ticket["version"], status=status,
        after_id=None,
    )  # fmt: skip


def test_nobody_is_everybody_who_asks_and_only_once_the_roles_are_in_force(db: Database) -> None:
    save(db, rules={PLAN: "none"})
    _move(db, "sam", _make(db), "planned")  # stored, not in force
    _in_force(db)
    ticket = _make(db)
    for who in ("sam", "leader", "ada"):
        with pytest.raises(ApiError, match="nobody can move a ticket from Backlog to Planned") as e:
            _move(db, who, ticket, "planned")
        assert "rule of this project" in e.value.message
        with pytest.raises(ApiError, match="nobody can make a ticket directly in Planned") as e:
            _make(db, who, "planned")
        assert (e.value.detail or {})["change"] == PLAN
    row = db.query_one("SELECT status, version FROM tickets WHERE id = ?", (ticket["id"],))
    assert row is not None and tuple(row) == ("backlog", ticket["version"])
    _move(db, "sam", ticket, "in_progress")  # no rule of its own: as ever
    _make(db, "sam", "in_progress")


def test_who_can_no_longer_make_a_ticket_in_done_is_shown_and_refused(db: Database) -> None:
    """Making one there asks a right of its own, so the row of the move does not tell it."""
    save(db, roles={"reviewer": ["ticket.create_done"]})
    wanted = {"move:backlog>done:plain": "none"}
    (sam,) = (a for a in show(db, rules=wanted)["accounts"] if a["id"] == "sam")
    assert sam["loses"] == ["create:done"]
    _in_force(db)
    _make(db, "sam", "done")
    save(db, rules=wanted)
    with pytest.raises(ApiError, match="nobody can make a ticket directly in Done"):
        _make(db, "sam", "done")


def test_another_action_is_asked_of_people_and_agents_and_what_crewhub_does_itself_goes_on(
    db: Database,
) -> None:
    save(db, rules={
        "move:backlog>in_progress:open": "ticket.close", "move:review>in_progress:open": "none",
    })  # fmt: skip
    _in_force(db)
    _move(db, "sam", _make(db), "in_progress")  # a reviewer
    with pytest.raises(ApiError, match="needs the right to close tickets"):
        _move(db, "leader", _make(db), "in_progress")
    asked = _make(db, "ada", "review", waiting_on_id="sam")  # the leader has no role to make one
    create_comment(db, None, str(asked["id"]), actor_id="sam", body={}, body_text="Yes")
    row = db.query_one("SELECT status FROM tickets WHERE id = ?", (asked["id"],))
    assert row is not None and row["status"] == "in_progress"


def test_an_answer_to_a_wait_of_ones_own_asks_the_rule_and_is_kept(db: Database) -> None:
    def answer(ticket: sqlite3.Row) -> tuple[Any, ...]:
        create_comment(db, None, str(ticket["id"]), actor_id="sam", body={}, body_text="Yes")
        row = db.query_one(
            "SELECT status, waiting_on_id, (SELECT count(*) FROM comments c WHERE c.ticket_id = t.id"
            " AND c.body_text = 'Yes') FROM tickets t WHERE id = ?",
            (ticket["id"],),
        )
        assert row is not None
        return tuple(row)

    def waits_for_sam(who: str) -> sqlite3.Row:
        ticket = _make(db, "ada", "review")
        return update_ticket(
            db, None, str(ticket["id"]), actor_id=who, version=ticket["version"],
            changes={"waiting_on_id": "sam"},
        )  # fmt: skip

    moved, stayed = ("in_progress", None, 1), ("review", None, 1)
    save(db, rules={"move:review>in_progress:open": "none"})
    assert answer(waits_for_sam("sam")) == moved  # stored, not in force
    _in_force(db)
    assert answer(waits_for_sam("sam")) == stayed
    assert answer(_make(db, "sam", "review", waiting_on_id="sam")) == stayed
    assert answer(waits_for_sam("ada")) == moved  # a question of somebody else
    save(db, rules={"move:review>in_progress:open": "ticket.close"})  # a right that sam has
    assert answer(waits_for_sam("sam")) == moved


def test_rules_that_cannot_be_read_save_nothing_and_say_so(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    save(db, rules={"move:review>in_progress:open": "none"})
    _in_force(db)
    ticket = _make(db, "sam", "review", waiting_on_id="sam")
    asked = _make(db, "ada", "review", waiting_on_id="sam")

    def stands() -> tuple[Any, ...]:
        row = db.query_one(
            "SELECT status, waiting_on_id, version, updated_at, (SELECT count(*) FROM comments),"
            " (SELECT max(seq) FROM events) FROM tickets WHERE id = ?",
            (ticket["id"],),
        )
        assert row is not None
        return tuple(row)

    def answer(to: sqlite3.Row) -> None:
        create_comment(db, None, str(to["id"]), actor_id="sam", body={}, body_text="Yes")

    def broken(*_: Any) -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    before = stands()
    with monkeypatch.context() as fault:
        fault.setattr(role_contents, "status_rules", broken)
        with pytest.raises(ApiError, match="nothing was saved") as refused:
            answer(ticket)
        assert (refused.value.code, refused.value.status) == ("rules_unreadable", 503)
        assert stands() == before
        with pytest.raises(sqlite3.OperationalError), write_tx(db, None) as tx:
            create_comment_in_tx(  # a card keeps its general sentence: its answers stood before
                tx, str(ticket["id"]), timestamp_action="card.answer", actor_id="sam", body={},
                body_text="Yes",
            )  # fmt: skip
        assert stands() == before
        answer(asked)  # a question of somebody else asks no rule
    answer(ticket)
    assert stands()[:2] == ("review", None)


def test_the_answer_says_that_the_ticket_stays_in_review(db: Database) -> None:
    save(db, rules={"move:review>in_progress:open": "none"})
    _in_force(db)
    state: Any = SimpleNamespace(db=db, bus=None)
    sam = Principal("sam", "user", "Sam", "session", role="member")

    def says(ticket: sqlite3.Row) -> bool:
        words = CreateCommentRequest(body_markdown="Yes")
        return comments.create_comment(state, str(ticket["id"]), words, sam).stays_in_review

    assert says(_make(db, "sam", "review", waiting_on_id="sam"))
    assert not says(_make(db, "ada", "review", waiting_on_id="sam"))  # it moves
    assert not says(_make(db, "sam", "review"))  # it stays, and no answer to a wait
    assert not says(_make(db, "sam", "in_progress", waiting_on_id="sam"))


def test_an_account_that_is_off_changes_nothing_where_a_rule_asks_an_admin_included(
    db: Database,
) -> None:
    """It cannot log in; this is for whatever would still act in its name."""
    save(db, rules={PLAN: "ticket.close"})
    _in_force(db)
    _move(db, "ada", _make(db), "planned")
    ticket = _make(db)
    with db.write() as conn:
        conn.execute("UPDATE users SET disabled=1 WHERE principal_id='ada'")
    with pytest.raises(ApiError, match="needs the right to close tickets"):
        _move(db, "ada", ticket, "planned")
