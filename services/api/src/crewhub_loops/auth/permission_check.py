"""CL-850 (part A): the central actor-aware check, read from the catalogue; no request calls it.

`decide` answers what the catalogue (`permission_catalogue.py`) says a caller may do. It enforces
nothing and no request path calls it: today's guards alone decide every request. It becomes
trustworthy only through the parity test (`tests/test_permission_parity.py`), which compares every
catalogue row with the real guard in memory and lists the rows it could not probe yet.

* `Y` allows, `-` denies. `C` (conditional) and `O` (author only) are answered `conditional`: the
  state of the project, the ticket or the actor decides, and only the real guard knows it. The
  predicate extraction that would let this module answer those too is deferred, not dropped: the
  owner's preview (part C) needs today's answer for them from the real guards, not from letters.
* An unknown action or kind fails closed (`deny`).
* `ENFORCING` is False and stays False while the parity test has any cell of an existing action
  that is `unprobed` or `smoke_only` (`auth/permission_verification.py`), or any listed variant:
  the test asserts that (a planned action without a route and a credential the door refuses are
  proved apart and do not block it).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.permission_roles import Role

ENFORCING = False

Outcome = Literal["allow", "deny", "conditional"]


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    letter: str  # the catalogue letter that decided it (`?` for an unknown action or kind)
    kind: str  # the caller kind that gave the most permissive letter


_RANK = {"allow": 2, "conditional": 1, "deny": 0}
_OUTCOME = {"Y": "allow", "C": "conditional", "O": "conditional", "-": "deny"}


def caller_kinds(principal: Principal, *, designated_lead: bool = False) -> tuple[str, ...]:
    """The catalogue kinds a principal is. An agent can be the designated lead and an operator at
    once, so this is a tuple; every other principal is exactly one kind. `designated_lead` is
    whether the principal is the lead of the project in question (the caller reads it from the
    project row, this module reads no database)."""
    if principal.kind == "user":
        return ("admin",) if principal.role == "admin" else ("member",)
    if principal.kind != "agent":
        return ("service",)  # a host and a pairing login
    if principal.key_scope == "admin":
        return ("admin_key",)
    if principal.builder_reader:
        return ("builder",)
    if principal.reader or principal.viewer:
        return ("reader",)
    if principal.agent_role == "probe":
        return ("service",)
    if principal.agent_role == "router":
        return ("router",)
    kinds = []
    if designated_lead:
        kinds.append("designated_lead")
    if principal.operator:
        kinds.append("operator")
    return tuple(kinds) or ("agent",)


def decide(action_id: str, kinds: tuple[str, ...]) -> Decision:
    """The most permissive catalogue letter among `kinds`, as allow, conditional or deny."""
    best = Decision("deny", "?", kinds[0] if kinds else "?")
    for kind in kinds:
        try:
            letter = catalogue.ceiling(action_id, kind)
        except KeyError:
            continue
        outcome: Outcome = _OUTCOME[letter]  # type: ignore[assignment]
        if _RANK[outcome] > _RANK[best.outcome] or best.letter == "?":
            best = Decision(outcome, letter, kind)
    return best


# The kinds `permission_roles.roles_for` maps to roles.
ROLE_KINDS = frozenset({"admin", "member", "designated_lead", "operator", "router", "agent"})
# The kinds that hold no role and keep their ceiling's own outcome: what the key alone fixes.
NO_ROLE_KINDS = frozenset({"admin_key", "builder", "reader", "service"})


def kind_partition_problems(kinds: tuple[str, ...]) -> list[str]:
    """What is wrong with `ROLE_KINDS` and `NO_ROLE_KINDS` as a partition of the catalogue's
    `kinds`: a kind in both sets, a catalogue kind in neither, a set kind the catalogue lacks.
    Empty when they split the kinds exactly."""
    problems = [f"{k} is in both sets" for k in sorted(ROLE_KINDS & NO_ROLE_KINDS)]
    problems += [f"{k} is in neither set" for k in sorted(set(kinds) - ROLE_KINDS - NO_ROLE_KINDS)]
    problems += [
        f"{k} is not a catalogue kind" for k in sorted((ROLE_KINDS | NO_ROLE_KINDS) - set(kinds))
    ]
    return problems


# At import, so a kind added to the catalogue without a place here stops the API from starting.
# A raise, not an `assert`: `python -O` would drop an assert.
_partition = kind_partition_problems(catalogue.KINDS)
if _partition:
    raise RuntimeError(f"the caller kinds are not split into role and no-role kinds: {_partition}")


def decide_by_roles(
    action_id: str, kinds: tuple[str, ...], roles_of: Callable[[str], tuple[Role, ...]]
) -> Decision:
    """What a caller may do once ROLES decide, cut to the ceiling: the function step 8 enforces.

    `roles_of(kind)` gives the roles the kind holds in the project in question (today the PROPOSED
    mapping `permission_roles.roles_for`; at the switch, the stored grants). Rules, per kind:
    a `-` ceiling is a deny whatever the roles; `C` and `O` stay `conditional`, decided BEFORE any
    role filter (the fact that decides them is not a role); an installation-scope action, and a
    kind that holds no roles (`NO_ROLE_KINDS`), keep the ceiling's own outcome; any other `Y` is an
    allow only when a role of the kind holds the action. A kind in neither set is a deny, whatever
    its letter (fail closed: the import check makes it unreachable for the catalogue's own kinds).
    The most permissive kind wins."""
    best = Decision("deny", "?", kinds[0] if kinds else "?")
    installation = False
    try:
        installation = catalogue.action(action_id).scope == catalogue.INSTALLATION
    except KeyError:
        return best
    for kind in kinds:
        try:
            letter = catalogue.ceiling(action_id, kind)
        except KeyError:
            continue
        outcome: Outcome = _OUTCOME[letter]  # type: ignore[assignment]
        if kind not in ROLE_KINDS and kind not in NO_ROLE_KINDS:
            outcome = "deny"
        elif letter == "Y" and not installation and kind in ROLE_KINDS:
            held = any(action_id in role.actions for role in roles_of(kind))
            outcome = "allow" if held else "deny"
        if _RANK[outcome] > _RANK[best.outcome] or best.letter == "?":
            best = Decision(outcome, letter, kind)
    return best
