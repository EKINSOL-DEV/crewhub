"""CL-853: the one place where a write asks whether the project roles allow it.

A writing function calls `ask` inside its own transaction, beside today's checks, which all stay.
The position of the switch decides what an answer does:

* off: nothing is read or judged;
* unreadable: refused, except for an admin in their own web session (`project_access`);
* `log`: the answer is remembered with the transaction (`answers`) and refuses nothing;
* on: a no is refused, and so is every fault, with a sentence of its own. Nothing is saved then.

A change that the owner confirmed (`delegations`) needs no role: the agent that carries it holds
none and gets none. That covers exactly what was confirmed: the action of the fields that were
asked, on the same thing, in the project where that thing stands now.

When the roles say no, an agent may still have a tie with the one thing that the write is about
(`ties`): somebody asked it, or the thing is its own. The write names that thing with `on`."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import caller, permission_check
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth.permission_roles import Role
from crewhub_loops.db.reading import ReadTx
from crewhub_loops.domain import delegations, held_roles, project_access, ties
from crewhub_loops.domain.tx import Tx

log = logging.getLogger(__name__)

SYSTEM = "system"  # what the server does itself asks nothing here: the act behind it was asked

# A confirmed request (`delegated_write`) and the actions of a PROJECT that it does. Empty: no
# project role decides about it, so there is nothing to skip.
CONFIRMED: Mapping[str, tuple[str, ...]] = {
    "projects.create": ("project.lead",),
    "projects.patch": ("project.configure", "project.admin_fields", "project.lead"),
    "projects.archive": (),
    "projects.restore": (),
    "features.set": ("project.features",),
    "repos.create": ("project.repos",),
    "repos.patch": ("project.repos",),
    "repos.target": ("project.repo_admin",),
    "repos.retire": ("project.repo_admin",),
    "repos.unretire": ("project.repo_admin",),
    "labels.create": ("project.labels",),
    "labels.patch": ("project.labels",),
    "labels.delete": ("project.labels",),
    "milestones.create": ("milestone.admin",),
    "milestones.patch": ("milestone.admin",),
    "milestones.move": ("milestone.admin",),
    "milestones.archive": ("milestone.admin",),
    "milestones.restore": ("milestone.admin",),
    "membership.set": ("project.members_add", "project.members_remove"),
    "agents.create": (),
    "agents.patch": (),
    "rights.list": (),
    "rights.grant": (),
    "rights.revoke": (),
}
# The fields of a confirmed `projects.patch`: who confirmed a colour did not confirm a lead.
PATCH_FIELDS: Mapping[str, str] = {
    "name": "project.configure",
    "description": "project.configure",
    "color": "project.configure",
    "icon": "project.configure",
    "lead_id": "project.lead",
    "key": "project.admin_fields",
    "herdr_session": "project.admin_fields",
    "root_folder": "project.admin_fields",
    "extra_folders": "project.admin_fields",
    "type": "project.admin_fields",
    "release": "project.admin_fields",
}
_EMPTY_CLEARS = frozenset({"color", "icon", "herdr_session", "root_folder", "type"})
_ABSENT = {"absent": True}  # how `delegated_write` stores a field that was not sent

# a fault is no answer, only its trace
Why = Literal["role", "confirmed", "tie", "no role", "fault"]
# What an agent that lost its tie is told, after what its roles do not allow.
LOST: Mapping[str | None, str] = {
    "left": " Whoever asked you to do this can no longer work in this project."
    " Somebody of the project must ask you again.",
    "removed": " You were taken out of this project after you were asked to do this."
    " Somebody of the project must ask you again.",
    "closed": " This ticket is finished or archived."
    " Somebody of the project must open it again first.",
}
Apart = Literal[
    "ready set",
    "ready taken",
    "new wait",
    "new wait: own ticket",
    "lead: itself",
    "lead: its own",
    "lead: another",
    "lead: unreadable",
    "made in column",
    "answer in review",
]
Bond = Literal["itself", "its own", "another", "unreadable"]  # of a new lead with who chose it
Door = Literal["move", "create", "accept"]


@dataclass(frozen=True)
class Answer:
    action: str
    project_id: str
    kind: str
    allowed: bool
    why: Why
    actor_id: str = ""
    tie: str | None = None  # the tie that allowed it
    almost: str | None = None  # refused for this alone (`ties.almost`), counted apart
    refused: bool = False  # it stopped the write: only when the roles are on
    apart: Apart | None = None  # no question of this write: counted apart, never a refusal
    change: str | None = None  # the status change it is about; `action` is what that needs here
    door: Door | None = None  # how somebody makes that change
    own_rule: bool = False  # what it needs is a rule of the project
    roles: tuple[str, ...] = ()  # what it held here; empty also when the answer needed no role


def answers(tx: Tx) -> tuple[Answer, ...]:
    """What was asked in this transaction, without what a savepoint took back."""
    return tuple(tx.role_answers)


def _fields(payload: Mapping[str, Any]) -> frozenset[str]:
    """The fields that a confirmed `projects.patch` changes: a new field that stands in no list
    counts for nothing here."""
    return frozenset(
        f
        for f in PATCH_FIELDS
        if f in payload
        and payload[f] != _ABSENT
        and (payload[f] is not None or f in _EMPTY_CLEARS)
        and not (f == "release" and not payload[f])
    )


def _asked(action: str, payload: Mapping[str, Any]) -> frozenset[str]:
    """The actions of the content that the owner saw."""
    if action == "projects.patch":
        return frozenset(PATCH_FIELDS[f] for f in _fields(payload))
    if action == "membership.set":
        member = payload.get("member")
        return frozenset({"project.members_add" if member is True else "project.members_remove"})
    if action == "projects.create" and not payload.get("lead_id"):
        return frozenset()
    return frozenset(CONFIRMED.get(action, ()))


def _place(
    tx: Tx, action: str, target: str, payload: Mapping[str, Any]
) -> tuple[str | None, str | None]:
    """(project id, the thing in it) of a confirmed request, from the rows as they stand now. The
    thing is None when the request is about the project itself or makes something new."""
    family = action.partition(".")[0]
    slug: object = target
    thing = None
    if action in ("repos.patch", "repos.retire", "repos.unretire"):
        row = tx.query_one("SELECT id, project_id FROM project_repos WHERE id = ?", (target,))
        return (None, None) if row is None else (row["project_id"], row["id"])
    if action in ("labels.patch", "labels.delete"):
        row = tx.query_one("SELECT id, project_id FROM labels WHERE id = ?", (target,))
        return (None, None) if row is None else (row["project_id"], row["id"])
    if family == "milestones" and action != "milestones.create":
        from crewhub_loops.domain.milestones import get_milestone  # noqa: PLC0415 - import cycle

        row = get_milestone(tx, target)
        return row["project_id"], row["id"]
    if family == "labels":
        slug = payload.get("project_slug")  # none: a label for all projects
    elif family == "membership":
        slug, thing = payload.get("slug"), target
    row = tx.query_one("SELECT id FROM projects WHERE slug = ?", (slug,))
    return (None, None) if row is None else (row["id"], thing)


def _confirmed(tx: Tx, actor_id: str, action_id: str, project_id: str, thing: str | None) -> bool:
    found = delegations.confirmed(tx, actor_id)
    if found is None or action_id not in CONFIRMED.get(found.action, ()):
        return False
    if action_id not in _asked(found.action, found.payload):
        return False
    return _place(tx, found.action, found.target_id, found.payload) == (project_id, thing)


def _by_the_owner(
    tx: Tx, actor_id: str, action_id: str, project_id: str, thing: str | None
) -> Answer | None:
    if not _confirmed(tx, actor_id, action_id, project_id, thing):
        return None
    return Answer(action_id, project_id, "admin_key", True, "confirmed")


def _answer(
    tx: Tx | ReadTx, actor_id: str, action_id: str, project_id: str, on: ties.Thing | None
) -> Answer:
    """From the account's standing and its roles; after their no, from a tie with this one
    thing. A tie never goes above the ceiling."""
    kinds = held_roles.kinds(tx, actor_id, project_id)
    held: list[str] = []

    def roles_of(_: str) -> tuple[Role, ...]:
        found = held_roles.roles_or_fault(tx, actor_id, project_id)
        held[:] = [role.id for role in found]
        return found

    # it reads the roles only when the answer needs one
    said = permission_check.decide_by_roles(action_id, kinds, roles_of)
    # an admin key may do these things for one reason only: the owner confirmed them
    allowed = said.outcome != "deny" and kinds != ("admin_key",)
    if allowed or on is None or kinds in ((), ("admin_key",)):
        why: Why = "role" if allowed else "no role"
        return Answer(action_id, project_id, said.kind, allowed, why, roles=tuple(held))
    most = permission_check.decide(action_id, kinds)
    tie = None
    if most.outcome != "deny":
        tie = ties.held(tx, actor_id, action_id, on)
    if tie is not None:
        return Answer(action_id, project_id, most.kind, True, "tie", tie=tie, roles=tuple(held))
    return Answer(action_id, project_id, said.kind, False, "no role", roles=tuple(held))


def or_tie(
    tx: Tx, answer: Answer, kinds: tuple[str, ...], standard: str, stood: sqlite3.Row
) -> Answer:
    """The same tie for a change of status: with the ticket as it stood BEFORE the move, for the one
    right that the change needs here. The ceiling of the standard right holds as well."""
    if answer.allowed or kinds in ((), ("admin_key",)):
        return answer
    for kind in kinds:
        most = [permission_check.decide(a, (kind,)).outcome for a in (answer.action, standard)]
        if "deny" not in most:
            asked = (tx, answer.actor_id, answer.action, ("ticket", stood))
            tie = ties.held(*asked)
            if tie is not None:
                return replace(answer, kind=kind, allowed=True, why="tie", tie=tie)
            return replace(answer, almost=ties.almost(*asked))
    return answer


def note_ready_label(tx: Tx, actor_id: str, project_id: str, *, on: bool) -> None:
    """The Ready for Deploy label was set (`on`) or taken away by an ordinary edit of the labels or
    with a new ticket. That asks for the labels, like any other label. On `log` it is remembered
    apart, with who did it and whether the button would have let them; it never refuses."""
    if actor_id == SYSTEM or project_access.position_for(tx, actor_id) != "log":
        return
    _apart(tx, actor_id, "ticket.mark_ready", project_id, "ready set" if on else "ready taken")


def note_new_wait(tx: Tx, actor_id: str, ticket: sqlite3.Row) -> None:
    """An agent made a ticket that waits on a person. On a ticket that exists only its assignee,
    the lead or an operator may ask that (`waits.may_ask`); on a new one any agent may. On `log`
    it is remembered apart, with who did it, for an agent that is neither lead nor operator, and
    by itself when the agent has the new ticket. It never refuses."""
    waits_on, project_id = ticket["waiting_on_id"], str(ticket["project_id"])
    if waits_on is None or actor_id == SYSTEM or project_access.position_for(tx, actor_id) != "log":
        return
    ordinary = tx.query_one(
        "SELECT 1 FROM agents WHERE principal_id = ? AND is_operator = 0"
        " AND EXISTS (SELECT 1 FROM users WHERE principal_id = ?)"
        " AND NOT EXISTS (SELECT 1 FROM projects WHERE id = ? AND lead_id = agents.principal_id)",
        (actor_id, waits_on, project_id),
    )
    if ordinary is not None:
        own = ticket["assignee_id"] == actor_id
        name: Apart = "new wait: own ticket" if own else "new wait"
        _apart(tx, actor_id, "ticket.set_wait", project_id, name)


def note_lead(tx: Tx, actor_id: str, project_id: str, whose: Bond) -> None:
    """The installation lead chose a project's lead without a click (`lead_by_key`). On `log` it is
    remembered apart, with who did it and what the new lead is to them; it never refuses."""
    if project_access.position(tx) != "log":
        return
    apart: dict[str, Apart] = {
        "itself": "lead: itself",
        "its own": "lead: its own",
        "another": "lead: another",
        "unreadable": "lead: unreadable",
    }
    _apart(tx, actor_id, "project.lead", project_id, apart[whose])


def note_made(tx: Tx, actor_id: str, ticket: sqlite3.Row, said: Answer | None) -> None:
    """A ticket was made in another column than Backlog. Today whoever may make a ticket picks its
    column; with the roles on that asks the move there too. On `log` it is remembered apart, with
    who did it and what the roles `said` of it. In Done there is a right of its own beside that,
    or in its place. It never refuses."""
    if ticket["status"] == "backlog" or actor_id == SYSTEM:
        return
    if project_access.position_for(tx, actor_id) != "log":
        return
    if ticket["status"] == "done" and (said is None or said.allowed):
        said = _logged(tx, actor_id, "ticket.create_done", str(ticket["project_id"]), None, None)
    _beside(tx, said, "made in column")


def note_answer(tx: Tx, said: Answer | None) -> None:
    """Somebody answered on a ticket in Review that waits on them by their own doing: today that
    moves the ticket, and with the roles on only for who may make that move. On `log` it is
    remembered apart, with who did it and what the roles `said` of it. It never refuses."""
    _beside(tx, said, "answer in review")


def _beside(tx: Tx, said: Answer | None, apart: Apart) -> None:
    """The ordinary answer stands there already. It alone keeps a fault, so a day counts it once."""
    if said is not None and said.why != "fault":
        tx.role_answers.append(replace(said, apart=apart))


def _apart(tx: Tx, actor_id: str, action_id: str, project_id: str, apart: Apart) -> None:
    answer = _logged(tx, actor_id, action_id, project_id, None, None)
    tx.role_answers.append(replace(answer, apart=apart))


def _almost(tx: Tx, answer: Answer, on: ties.Thing | None) -> str | None:
    if answer.why != "no role" or on is None:
        return None
    if permission_check.decide(answer.action, (answer.kind,)).outcome == "deny":
        return None
    return ties.almost(tx, answer.actor_id, answer.action, on)


def _logged(
    tx: Tx,
    actor_id: str,
    action_id: str,
    project_id: str,
    thing: str | None,
    on: ties.Thing | None,
) -> Answer:
    """The answer on `log`: a fault is noted. Only when SQLite ended the transaction is it raised:
    a caller that went on would write outside it."""
    try:
        answer = _judged(tx, actor_id, action_id, project_id, thing, on)
        return replace(answer, almost=_almost(tx, answer, on))
    except Exception:
        if not tx.conn.in_transaction:
            raise
        log.exception("The roles could not be asked about %s", action_id)
        return Answer(action_id, project_id, "?", False, "fault", actor_id)


def _enforced(
    tx: Tx,
    actor_id: str,
    action_id: str,
    project_id: str,
    thing: str | None,
    on: ties.Thing | None,
) -> Answer:
    """The answer when the roles are on. A fault while the standing or the roles are read refuses
    the write with a sentence of its own, also when SQLite ended the transaction: this raises, so
    nobody goes on outside it. The log keeps the cause and the answer does not. Any other fault is
    not about the roles and is not called so."""
    _of_a_project(action_id)
    answer = _by_the_owner(tx, actor_id, action_id, project_id, thing)
    if answer is None:
        try:
            answer = _answer(tx, actor_id, action_id, project_id, on)
        except Exception as fault:
            log.exception("The roles could not be asked about %s", action_id)
            raise _unreadable() from fault
    return replace(answer, actor_id=actor_id)


def _unreadable() -> ApiError:
    return ApiError(
        "roles_unreadable",
        "The roles of this project cannot be read, so nothing was saved. Tell an admin of crewhub.",
    )


def _of_a_project(action_id: str) -> None:
    if catalogue.action(action_id).scope != "project":
        raise ValueError(f"{action_id} is no action of a project")


def _judged(
    tx: Tx,
    actor_id: str,
    action_id: str,
    project_id: str,
    thing: str | None,
    on: ties.Thing | None,
) -> Answer:
    _of_a_project(action_id)
    answer = _by_the_owner(tx, actor_id, action_id, project_id, thing) or _answer(
        tx, actor_id, action_id, project_id, on
    )
    return replace(answer, actor_id=actor_id)


def _takes_out(tx: Tx, actor_id: str, action_id: str, project_id: str) -> bool:
    """The lead of a project takes somebody out of it. That only takes access away, so it goes on
    while nobody can read whether they are on. Today's checks (the owner's click) came first."""
    if action_id != "project.members_remove":
        return False
    row = tx.query_one("SELECT lead_id FROM projects WHERE id = ?", (project_id,))
    return row is not None and row["lead_id"] == actor_id


def ask(
    tx: Tx,
    actor_id: str,
    action_id: str,
    project_id: str,
    *,
    thing: str | None = None,
    on: ties.Thing | None = None,
    takes_back: bool = False,
) -> None:
    """May this account do this in this project? `thing` is the id of the label, repository,
    milestone or member that it is about; none for the project itself or for something new. `on` is
    the ticket, comment, release, report, file or milestone, with its kind, for an agent that has a
    tie with it; without it only the roles count. `takes_back`: it undoes what the action does, so
    no check of a plugin is asked (`plugin_vetoes`). Ask BEFORE the change, while the rows still say
    where the thing stands."""
    if actor_id == SYSTEM:
        return
    tx.asked = True  # wherever the switch stands, so a forgotten question shows before it is on
    try:
        position = project_access.position_for(tx, actor_id)
    except project_access.SwitchUnreadableError:
        if tx.conn.in_transaction and _takes_out(tx, actor_id, action_id, project_id):
            return
        raise
    if position == "off":
        return
    judge = _enforced if position == "on" else _logged
    answer = judge(tx, actor_id, action_id, project_id, thing, on)
    refused = position == "on" and not answer.allowed
    if refused:
        answer = replace(answer, almost=_almost(tx, answer, on))
    tx.role_answers.append(replace(answer, refused=refused))
    if refused:
        if on is not None and on[0] == "ticket":
            _hide(tx, project_id)
        raise no_role(action_id, answer.almost)
    if position == "on" and tx.vetoes is not None and not takes_back:
        tx.vetoes.ask(tx, project_id, action_id, None)


def would_allow(reader: ReadTx, actor_id: str, action_id: str, project_id: str) -> bool:
    """What `ask` would answer now, for a button: by the roles alone, without a tie, a confirmed
    request or a check of a plugin. It decides nothing: the write asks for itself."""
    position = project_access.position_or_none(reader)
    if position != "on":
        return position is not None
    try:
        return _answer(reader, actor_id, action_id, project_id, None).allowed
    except Exception:
        log.exception("The roles could not be asked about %s", action_id)
        return False


def no_role(action_id: str, almost: str | None = None) -> ApiError:
    words = catalogue.action(action_id).name
    return ApiError(
        "forbidden",
        f"Your roles in this project do not allow this: {words[:1].lower()}{words[1:]}."
        + LOST.get(almost, " An admin of crewhub can change your roles."),
        {"reason": "no_role", "action": action_id},
    )


def ask_change(
    tx: Tx,
    actor_id: str,
    project_id: str,
    judge: Callable[[], Answer | None],
    refused: Callable[[Answer], ApiError],
    move: tuple[str, str] | None = None,
) -> Answer | None:
    """The same question for a change of status, which the rules of the project may answer
    (`status_rules`). `judge` reads the rules and the roles; None: nothing to ask. A fault in it
    is treated as in `ask`. `move`: the standard right of this change and the new status, for the
    checks of plugins; a rule of the project does not change what they are asked. Returns what the
    roles said on `log`, where nobody is stopped by it."""
    if actor_id == SYSTEM:
        return None
    tx.asked = True  # wherever the switch stands, so a forgotten question shows before it is on
    position = project_access.position_for(tx, actor_id)
    if position == "off":
        return None
    try:
        answer = judge()
    except Exception as fault:
        log.exception("The roles could not be asked about a change of status")
        if position == "on":
            raise _unreadable() from fault
        if not tx.conn.in_transaction:
            raise
        answer = Answer("?", project_id, "?", False, "fault")
    if answer is None:
        return None
    stopped = position == "on" and not answer.allowed
    kept = replace(answer, actor_id=actor_id, refused=stopped)
    tx.role_answers.append(kept)
    if stopped:
        _hide(tx, project_id)
        raise refused(answer)
    if position == "on" and tx.vetoes is not None and move is not None:
        tx.vetoes.ask(tx, project_id, *move)
    return kept if position == "log" else None


def _hide(tx: Tx, project_id: str) -> None:
    """Whoever may not read this ticket is told what is said of one that does not exist, and not
    why it is refused. The rule of reading is the one of every read (`sees_project`)."""
    from crewhub_loops.auth.builder import sees_project

    who = caller.current.get()
    if who is not None and not sees_project(tx, who, project_id):
        raise ApiError("not_found", "Ticket not found")


# Roads of a project's action that ask no role: a label for all projects belongs to no project.
ASK_NOTHING = frozenset(
    {
        ("POST", "/api/labels"),
        ("PATCH", "/api/labels/{label_id}"),
        ("DELETE", "/api/labels/{label_id}"),
    }
)
# A write inside a request that asks no role, each with its reason (`asks_nothing`).
SILENT = {
    "link title": "crewhub fetches the title of a link by itself, after the person's own change.",
    "loose file": "A file that hangs on no ticket, report or chat belongs to whoever put it there:"
    " only they may remove it.",
    "chat file": "A file of a chat belongs to no project: whoever put it there may remove it, and"
    " so may an admin.",
}
strict = False  # the tests set it: a forgotten question is an error there
_forgotten: set[tuple[str, str]] = set()


def asks_nothing(tx: Tx, why: str) -> None:
    """This transaction asks no role, for a reason that stands in `SILENT`."""
    if why not in SILENT:
        raise ValueError(f"no such reason: {why}")
    tx.asked = True


def must_ask(method: str, template: str) -> bool:
    """Is this a road on which a write has to ask the roles? Only a road of the catalogue is
    known here (`ROADS`, `PLUGIN_ROADS`): one that is missing there is not watched, nor is work
    without a request."""
    road = (method, template)
    actions = catalogue.ROADS.get(road) or catalogue.PLUGIN_ROADS.get(road, ())
    return road not in ASK_NOTHING and any(catalogue.action(a).scope == "project" for a in actions)


def look_back(method: str, template: str, status: int, seen: object) -> None:
    """The end of a request. A write that went through without any question is a fault in crewhub:
    one ERROR line for each road, and it refuses nothing, because the write is done."""
    if not isinstance(seen, caller.Seen) or not seen.forgot:
        return
    if not 200 <= status < 300 or not must_ask(method, template):
        return
    if strict:
        raise AssertionError(f"{method} {template} wrote and asked no role")
    if (method, template) not in _forgotten:
        _forgotten.add((method, template))
        log.error("%s %s wrote something and asked no role", method, template)
