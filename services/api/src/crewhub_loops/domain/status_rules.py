"""CL-853: which right a status change asks for, where a REQUEST changes a status.

Three doors: a move (`board.move_ticket`), and making a ticket in a status (`tickets.create_ticket`)
or accepting a request into one (`Intake.accept`): these two ask the same as the move there from
Backlog. Not the moves that crewhub makes itself because
somebody did something else they may do (a deploy, a release, a hand-off, an answer): the preview
of a rule names those (`role_contents_changes.STILL_HAPPENS`). An answer is one of them only when
somebody else asked: on a wait that a person put on themselves the rule is asked
(`answer_may_move`). `test_status_rules.py` holds every place that writes a status, so a new road
is not forgotten.

ONE question: the right that the change needs. That is the standard one, or the one that a rule of
the project names IN ITS PLACE, never both. So a rule can also open a change for somebody whose
roles do not allow it. It never opens what that kind of account may not do: the ceiling of the
standard right holds as well (`role_contents.decide_change`), and the fixed guards came first.

Making a ticket in Done and accepting a request have a right of their own, which is asked beside
this. It says it all while the project has no rule for that change.

Off, `log` and on, and what cannot be read: as every question of the roles (`role_asks`).
"""

from __future__ import annotations

import sqlite3
from typing import Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.permission_roles import Role
from crewhub_loops.auth.permission_transitions import MOVES, OPEN, PLAIN, what_it_does
from crewhub_loops.domain import held_roles, role_asks, role_contents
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
    move = (old, new, effect)
    _require(tx, actor_id, str(after["project_id"]), move, said, "move", stood=before)


def require_word(tx: Tx, actor_id: str, ticket: sqlite3.Row) -> None:
    """CL-854: a plugin's word on the status a ticket has already. Whoever may not set that status
    may not set its word: asked is the move there from Backlog, as for a new ticket, and into
    Backlog the move from Planned."""
    status = str(ticket["status"])
    came = "planned" if status == "backlog" else "backlog"
    move = (came, status, PLAIN if status == "done" else OPEN)
    said = f"change the status of a plugin on a ticket in {_STATUS[status]}"
    _require(tx, actor_id, str(ticket["project_id"]), move, said, "move", stood=ticket)


def require_create(tx: Tx, actor_id: str, ticket: sqlite3.Row) -> None:
    said = _require_new(tx, actor_id, ticket, "make a ticket directly in", "create")
    role_asks.note_made(tx, actor_id, ticket, said)


def require_accept(tx: Tx, actor_id: str, ticket: sqlite3.Row) -> None:
    """Accepting a request: whoever does it picks the status."""
    instead = " You can accept it into Backlog."
    _require_new(tx, actor_id, ticket, "accept a request into", "accept", instead)


def _require_new(
    tx: Tx, actor_id: str, ticket: sqlite3.Row, how: str, door: role_asks.Door, instead: str = ""
) -> role_asks.Answer | None:
    status = str(ticket["status"])
    if status == "backlog":
        return None
    change = ("backlog", status, PLAIN if status == "done" else OPEN)
    said = f"{how} {_STATUS[status]}"
    return _require(tx, actor_id, str(ticket["project_id"]), change, said, door, instead)


def answer_may_move(tx: Tx, actor_id: str, project_id: str) -> bool:
    """An answer to a wait that somebody put on themselves is their own move out of Review, so the
    right of that move is asked: the ordinary one, or the one that a rule of the project names in
    its place. It says yes or no and does not refuse: their words are kept. Only when the roles or
    the rules cannot be read it raises, and with it goes the whole transaction."""
    try:
        said = _require(tx, actor_id, project_id, ("review", "in_progress", OPEN), "", "answer")
    except ApiError as refused:
        if (refused.detail or {}).get("reason") not in ("status_rule", "no_role"):
            raise
        return False
    role_asks.note_answer(tx, said)
    return True


def _require(
    tx: Tx,
    actor_id: str,
    project_id: str,
    move: tuple[str, str, str],
    said: str,
    door: role_asks.Door | Literal["answer"],
    instead: str = "",
    stood: sqlite3.Row | None = None,
) -> role_asks.Answer | None:
    # A check of a plugin hears of a move and of a new ticket in an open column. Making one in Done
    # has a right of its own; accepting a request is Intake's, and an answer is never held back.
    checked = door == "move" or (door == "create" and move[1] != "done")
    by = "move" if door == "answer" else door
    return role_asks.ask_change(
        tx,
        actor_id,
        project_id,
        lambda: _judge(tx, actor_id, project_id, move, by, stood),
        lambda answer: _refused(answer, said, instead),
        (MOVES[move], move[1]) if checked and move in MOVES else None,
    )


def _judge(
    tx: Tx,
    actor_id: str,
    project_id: str,
    move: tuple[str, str, str],
    door: role_asks.Door,
    stood: sqlite3.Row | None,
) -> role_asks.Answer | None:
    """The one right this change needs here, and whether the account has it: from its roles, or from
    a tie with the ticket as it `stood` before the move (a new ticket has none). None: the right
    that is asked beside it says it all."""
    change = f"move:{move[0]}>{move[1]}:{move[2]}"
    rules = role_contents.status_rules(tx, project_id)
    if change not in rules and (door == "accept" or (door == "create" and move[1] == "done")):
        return None
    kinds = held_roles.kinds(tx, actor_id, project_id)
    held: list[str] = []

    def roles_of(_: str) -> tuple[Role, ...]:
        roles = held_roles.roles_or_fault(tx, actor_id, project_id)
        held[:] = [role.id for role in roles]
        return roles

    found = role_contents.decide_change(change, rules, kinds, roles_of)
    # what is conditional has met its condition: the fixed guards came first
    allowed = found.outcome != "deny" and kinds != ("admin_key",)
    needs = rules.get(change, MOVES[move])
    answer = role_asks.Answer(
        needs,
        project_id,
        found.kind,
        allowed,
        "role" if allowed else "no role",
        actor_id,
        change=change,
        door=door,
        own_rule=change in rules,
        roles=tuple(held),
    )
    return answer if stood is None else role_asks.or_tie(tx, answer, kinds, MOVES[move], stood)


def _refused(answer: role_asks.Answer, said: str, instead: str) -> ApiError:
    needs = answer.action
    if not answer.own_rule:
        return role_asks.no_role(needs, answer.almost)
    who = "nobody can" if needs == role_contents.NOBODY else "you cannot"
    why = "" if needs == role_contents.NOBODY else f" That needs the right {_RIGHT[needs]}."
    return ApiError(
        "forbidden",
        f"In this project {who} {said}.{why} It is a rule of this project, and an admin can change"
        f" it.{instead}",
        {"reason": "status_rule", "change": answer.change, "needs": needs},
    )
