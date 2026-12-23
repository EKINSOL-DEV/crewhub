"""CL-853: what each role contains in ONE project, and which action a status change needs there.

THE ONE READER of the three tables of migration 127. Without rows a project has the standard: the
very roles of `permission_roles.py` and the table of `permission_transitions.py`. The lists of what
may be changed live here, not in the database, and count again at every read:

* A stored role that is not in `EDITABLE` is ignored: that role keeps its standard.
* A stored action that is unknown or locked is left out of the role. A role with contents of its
  own and nothing left is EMPTY; it never falls back to the standard. An action from before these
  contents began is left over from earlier ones and does not count.
* A stored status change that is unknown or locked is ignored. A known change that asks for an
  action outside `STATUS_ACTIONS` is made by NOBODY: ignoring it would give back what the rule took.
* So a role or a change that gets another name would lose what a project decided about it. A test
  holds the names (`test_role_contents.py`), and `unknown` names every such row for the page.
* What is locked in a role comes from the code of today, never from a row.

A fault in the reading is RAISED, never answered with the standard: a role made narrower would be
wide again. The caller (`held_roles`) then gives no role at all.

THE CEILINGS WIN. A role is cut to the ceiling of the kind of account as ever
(`permission_check.decide_by_roles`). A status rule comes ON TOP of the ceiling of the change's
standard action (`decide_change`), never in its place: closing stays with people whatever a rule
asks. The fixed guards of a move run as before. `status_rules` asks it, while the roles are on.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import permission_check as check
from crewhub_loops.auth import permission_transitions as transitions
from crewhub_loops.auth.permission_roles import (
    CONTRIBUTOR,
    EXPLICIT_ONLY_ACTIONS,
    KEPT_AGENT_WORK,
    LEAD_AGENT,
    PLANNER,
    PROJECT_ADMIN,
    REVIEWER,
    ROLES,
    Role,
)
from crewhub_loops.domain.common import Reader

NOBODY = "none"  # a rule that refuses the change to everybody in the project
EDITABLE: frozenset[str] = frozenset(
    r.id for r in (CONTRIBUTOR, PLANNER, REVIEWER, PROJECT_ADMIN, LEAD_AGENT, KEPT_AGENT_WORK)
)
# The actions a role may gain or lose. Never: an action of the installation, one that only an
# explicit-only role gives, anything of Intake, and Ready for Deploy: who has it, keeps it.
ACTIONS: frozenset[str] = frozenset(
    a.id
    for a in catalogue.ACTIONS
    if a.scope != catalogue.INSTALLATION
    and a.id not in EXPLICIT_ONLY_ACTIONS
    and not a.id.startswith("intake.")
    and a.id != "ticket.mark_ready"
)
STATUS_ACTIONS: frozenset[str] = frozenset(
    {"ticket.move_plan", "ticket.move_work", "ticket.close", "ticket.reopen", "ticket.reorder"}
)
# The status changes a rule may name, each with its standard action. Locked: a rejection, given,
# changed or taken back. Creations, Ready for Deploy and Intake are no moves and are locked too.
_EVERY_CHANGE: Mapping[str, str] = {
    f"move:{before}>{after}:{effect}": action
    for (before, after, effect), action in transitions.MOVES.items()
}
CHANGES: Mapping[str, str] = {
    change: action
    for change, action in _EVERY_CHANGE.items()
    if action != "ticket.reject" and not change.endswith(f":{transitions.TO_PLAIN}")
}


@dataclass(frozen=True)
class Contents:
    """All of it for one project, as plain facts: every role, and the changes with a rule."""

    roles: tuple[Role, ...]
    rules: tuple[tuple[str, str], ...]


STANDARD = Contents(ROLES, ())


def read(reader: Reader, project_id: str) -> Contents:
    rules = status_rules(reader, project_id)
    return Contents(tuple(in_project(reader, project_id).values()), tuple(sorted(rules.items())))


def _own(role: Role, actions: Iterable[str]) -> Role:
    """The role with these contents. What is locked in it comes from the code of today."""
    return replace(role, actions=frozenset(actions) | (role.actions - ACTIONS))


def in_project(reader: Reader, project_id: str) -> dict[str, Role]:
    """Every role as it is in this project. A role without contents of its own is the standard
    one, the same object."""
    own = {
        str(row["role"])
        for row in reader.query(
            "SELECT role FROM project_own_roles WHERE project_id = ? AND to_rev IS NULL",
            (project_id,),
        )
        if row["role"] in EDITABLE
    }
    found: dict[str, set[str]] = {role: set() for role in own}
    if own:
        for row in reader.query(
            "SELECT a.role, a.action FROM project_own_role_actions a JOIN project_own_roles o"
            " ON o.project_id = a.project_id AND o.role = a.role AND o.to_rev IS NULL"
            " WHERE a.project_id = ? AND a.to_rev IS NULL AND a.from_rev >= o.from_rev",
            (project_id,),
        ):
            if row["role"] in own and row["action"] in ACTIONS:
                found[str(row["role"])].add(str(row["action"]))
    return {r.id: _own(r, found[r.id]) if r.id in own else r for r in ROLES}


def status_rules(reader: Reader, project_id: str) -> dict[str, str]:
    """The changes with a rule of their own here: the action each needs, or `NOBODY`."""
    return {
        str(row["change"]): str(row["action"]) if row["action"] in STATUS_ACTIONS else NOBODY
        for row in reader.query(
            "SELECT change, action FROM project_status_rules"
            " WHERE project_id = ? AND to_rev IS NULL",
            (project_id,),
        )
        if row["change"] in CHANGES
    }


@dataclass(frozen=True)
class Stored:
    """The live rows as they stand, what this version ignores included: to change them, to bind a
    change to them, and to name what does not count. Never to decide."""

    own: frozenset[str]
    actions: frozenset[tuple[str, str]]  # role, action
    rules: frozenset[tuple[str, str]]  # change, action


def stored(reader: Reader, project_id: str) -> Stored:
    own = reader.query(
        "SELECT role FROM project_own_roles WHERE project_id = ? AND to_rev IS NULL",
        (project_id,),
    )
    actions = reader.query(
        "SELECT role, action FROM project_own_role_actions WHERE project_id = ? AND to_rev IS NULL",
        (project_id,),
    )
    rules = reader.query(
        "SELECT change, action FROM project_status_rules WHERE project_id = ? AND to_rev IS NULL",
        (project_id,),
    )
    return Stored(
        frozenset(str(row["role"]) for row in own),
        frozenset((str(row["role"]), str(row["action"])) for row in actions),
        frozenset((str(row["change"]), str(row["action"])) for row in rules),
    )


def made(rows: Stored) -> Contents:
    """What these rows would mean once saved, for a preview: read as `read` reads them."""
    own = rows.own & EDITABLE
    contents = {r: {a for role, a in rows.actions if role == r and a in ACTIONS} for r in own}
    rules = ((c, a if a in STATUS_ACTIONS else NOBODY) for c, a in rows.rules if c in CHANGES)
    return Contents(
        tuple(_own(r, contents[r.id]) if r.id in own else r for r in ROLES), tuple(sorted(rules))
    )


def history(reader: Reader, project_id: str) -> dict[int, list[dict[str, Any]]]:
    """Per revision what it changed, as the whole contents before and after; None: the standard."""
    owns, actions, rules = (
        [tuple(row) for row in reader.query(sql, (project_id,))]
        for sql in (
            "SELECT role, '', from_rev, to_rev FROM project_own_roles WHERE project_id = ?",
            "SELECT role, action, from_rev, to_rev FROM project_own_role_actions"
            " WHERE project_id = ?",
            "SELECT change, action, from_rev, to_rev FROM project_status_rules"
            " WHERE project_id = ?",
        )
    )

    def at(rows: list[tuple[Any, ...]], name: str, revision: int) -> list[str] | None:
        live = [r[1] for r in rows if r[0] == name and r[2] <= revision < (r[3] or revision + 1)]
        return sorted(live) if live else None

    found: dict[int, list[dict[str, Any]]] = {}
    for what, rows in (("role", owns + actions), ("change", rules)):
        moments = {(n, r[0]) for r in rows for n in (r[2], r[3]) if n is not None}
        for revision, name in sorted(moments):
            sides = []
            for number in (revision - 1, revision):
                there = at(rows if what == "change" else actions, name, number)
                if what == "role":
                    there = None if at(owns, name, number) is None else there or []
                sides.append(there)
            if sides[0] != sides[1]:
                found.setdefault(revision, []).append(
                    {"what": what, "name": name, "before": sides[0], "after": sides[1]}
                )
    return found


@dataclass(frozen=True)
class Unknown:
    """Something stored that this version does not count, for the page to name."""

    what: Literal["change", "change_action", "role", "role_action"]
    name: str
    within: str | None = None  # the change or the role that the action belongs to


def unknown(found: Stored) -> tuple[Unknown, ...]:
    """All four: a role or a change that is ignored, an action left out of a role, and an action
    of a rule that makes the change nobody's."""
    names = [Unknown("role", role) for role in found.own - EDITABLE]
    names += [
        Unknown("role_action", action, role)
        for role, action in found.actions
        if role in found.own & EDITABLE and action not in ACTIONS
    ]
    for change, action in found.rules:
        if change not in CHANGES:
            names.append(Unknown("change", change))
        elif action not in STATUS_ACTIONS | {NOBODY}:
            names.append(Unknown("change_action", action, change))
    return tuple(sorted(names, key=lambda u: (u.what, u.name, u.within or "")))


_RANK = {"deny": 0, "conditional": 1, "allow": 2}


def decide_change(
    change: str,
    rules: Mapping[str, str],
    kinds: tuple[str, ...],
    roles_of: Callable[[str], tuple[Role, ...]],
) -> check.Decision:
    """Who may make a change of status in a project with these rules (`status_rules`: they never
    name a locked change). Per kind both must pass: the action of the rule by the roles, and the
    ceiling of the change's standard action."""
    standard = _EVERY_CHANGE[change]
    needs = rules.get(change, standard)
    refused = check.Decision("deny", "-", kinds[0] if kinds else "?")
    if needs == NOBODY:
        return refused
    if needs == standard:
        return check.decide_by_roles(standard, kinds, roles_of)
    best = refused
    for kind in kinds:
        both = (check.decide_by_roles(needs, (kind,), roles_of), check.decide(standard, (kind,)))
        here = min(both, key=lambda d: _RANK[d.outcome])
        if _RANK[here.outcome] > _RANK[best.outcome]:
            best = here
    return best
