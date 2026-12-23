"""CL-853: a project's own rule for a status change, asked where a REQUEST changes a status.

Three doors: a move (`board.move_ticket`), and making a ticket in a status (`tickets.create_ticket`)
or accepting a request into one (`Intake.accept`): these two ask the same as the move there from
Backlog. Not the moves that crewhub makes itself because
somebody did something else they may do (a deploy, a release, a hand-off, an answer): the preview
of a rule names those (`role_contents_changes.STILL_HAPPENS`). An answer is one of them only when
somebody else asked: on a wait that a person put on themselves the rule is asked
(`answer_may_move`). `test_status_rules.py` holds every place that writes a status, so a new road
is not forgotten.

Only a rule of the project itself is asked, and only while the roles are in force. Every other
refusal comes first. When the rules cannot be read the change is refused by that fault.
"""

from __future__ import annotations

import sqlite3

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.permission_transitions import OPEN, PLAIN, what_it_does
from crewhub_loops.domain import held_roles, project_access, role_contents
from crewhub_loops.domain.tx import Tx

_STATUS = {
    "backlog": "Backlog",
    "planned": "Planned",
    "in_progress": "In progress",
    "review": "Review",
    "done": "Done",
}
_RIGHT = {
    "ticket.move_plan": "to plan",
    "ticket.move_work": "to move work",
    "ticket.close": "to close tickets",
    "ticket.reopen": "to reopen tickets",
    "ticket.reorder": "to reorder tickets",
}


def require_move(tx: Tx, actor_id: str, before: sqlite3.Row, after: sqlite3.Row) -> None:
    """After the move, in its transaction, so a refusal takes everything back."""
    old, new = str(before["status"]), str(after["status"])
    effect = what_it_does(
        old,
        (before["resolution"], before["resolution_reason"]),
        new,
        (after["resolution"], after["resolution_reason"]),
    )
    said = (
        f"change the order in {_STATUS[new]}"
        if old == new
        else f"move a ticket from {_STATUS[old]} to {_STATUS[new]}"
    )
    _require(tx, actor_id, str(after["project_id"]), f"move:{old}>{new}:{effect}", said)


def require_create(tx: Tx, actor_id: str, ticket: sqlite3.Row) -> None:
    _require_new(tx, actor_id, ticket, "make a ticket directly in")


def require_accept(tx: Tx, actor_id: str, ticket: sqlite3.Row) -> None:
    """Accepting a request: whoever does it picks the status. Backlog asks nothing."""
    _require_new(tx, actor_id, ticket, "accept a request into", " You can accept it into Backlog.")


def _require_new(tx: Tx, actor_id: str, ticket: sqlite3.Row, how: str, instead: str = "") -> None:
    status = str(ticket["status"])
    if status != "backlog":
        effect = PLAIN if status == "done" else OPEN
        said = f"{how} {_STATUS[status]}"
        change = f"move:backlog>{status}:{effect}"
        _require(tx, actor_id, str(ticket["project_id"]), change, said, instead)


def answer_may_move(tx: Tx, actor_id: str, project_id: str) -> bool:
    """An answer to a wait that somebody put on themselves is their own move out of Review, so the
    rule of that move is asked. It says yes or no and does not refuse: their words are kept. Only
    when the rules cannot be read it raises, and with it goes the whole transaction."""
    try:
        _require(tx, actor_id, project_id, f"move:review>in_progress:{OPEN}", "")
    except ApiError as refused:
        if (refused.detail or {}).get("reason") != "status_rule":
            raise
        return False
    return True


def _require(
    tx: Tx, actor_id: str, project_id: str, change: str, said: str, instead: str = ""
) -> None:
    if project_access.access_state(tx) != "active":
        return
    rules = role_contents.status_rules(tx, project_id)
    if change not in rules:
        return
    kinds, roles = held_roles.kinds_and_roles(tx, actor_id, project_id)
    if role_contents.decide_change(change, rules, kinds, lambda _: roles).outcome != "deny":
        return  # what is conditional has met its condition: the fixed guards came first
    needs = rules[change]
    who = "nobody can" if needs == role_contents.NOBODY else "you cannot"
    why = "" if needs == role_contents.NOBODY else f" That needs the right {_RIGHT[needs]}."
    raise ApiError(
        "forbidden",
        f"In this project {who} {said}.{why} It is a rule of this project, and an admin can change"
        f" it.{instead}",
        {"reason": "status_rule", "change": change, "needs": needs},
    )
