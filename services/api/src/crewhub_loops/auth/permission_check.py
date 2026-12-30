"""CL-850 (part A) reads the catalogue for comparison.

`decide` answers what the catalogue (`permission_catalogue.py`) says a caller may do. The owner
preview uses this estimate. Existing guards alone decide every request. It becomes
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
from typing import TYPE_CHECKING, Literal

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import permission_roles
from crewhub_loops.auth.permission_roles import Role

if TYPE_CHECKING:  # a type only: this module imports nothing of the request layer
    from crewhub_loops.auth.deps import Principal

ENFORCING = False

Outcome = Literal["allow", "deny", "conditional"]


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    letter: str  # the catalogue letter that decided it (`?` for an unknown action or kind)
    kind: str  # the caller kind that gave the most permissive letter


_RANK = {"allow": 2, "conditional": 1, "deny": 0}
_OUTCOME = {"Y": "allow", "C": "conditional", "O": "conditional", "-": "deny"}


UNKNOWN = "unknown"


def caller_kinds(principal: Principal, *, designated_lead: bool = False) -> tuple[str, ...]:
    """The catalogue kinds a principal is. An agent can be the designated lead and an operator at
    once, so this is a tuple; every other principal is exactly one kind. `designated_lead` is
    whether the principal is the lead of the project in question (the caller reads it from the
    project row, this module reads no database). A RESTRICTED person (CL-853 S3, read with the
    user row on every request) is `intake_person`, whatever their role: the request boundary
    refuses them every route but the restricted allowlist, and the database refuses an admin
    restricted (migration 117). A word this function does not know is `UNKNOWN`, which no ceiling,
    role or set of kinds names: it gets nothing."""
    if principal.kind == "user" and principal.restricted:
        return ("intake_person",)
    if principal.kind == "user":
        return (principal.role,) if principal.role in ("admin", "member") else (UNKNOWN,)
    if principal.kind in ("host", "pairing"):
        return ("service",)
    if principal.kind != "agent":
        return (UNKNOWN,)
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
    if principal.agent_role != "lead":
        return (UNKNOWN,)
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


# The role kinds and the no-role kinds, defined beside `KINDS` in the catalogue (see there).
ROLE_KINDS = catalogue.ROLE_KINDS
NO_ROLE_KINDS = catalogue.NO_ROLE_KINDS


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
if _problems := kind_partition_problems(catalogue.KINDS):
    raise RuntimeError(f"the caller kinds are not split into role and no-role kinds: {_problems}")


def decide_by_roles(
    action_id: str, kinds: tuple[str, ...], roles_of: Callable[[str], tuple[Role, ...]]
) -> Decision:
    """What a caller may do once ROLES decide, cut to the ceiling: the function step 8 enforces.

    `roles_of(kind)` gives the roles the kind holds in the project in question (today the PROPOSED
    mapping `permission_roles.roles_for`; at the switch, the stored grants). The rules per kind
    (CL-853 §2.1; every applicable check must pass, none replaces another):

    * a kind in neither `ROLE_KINDS` nor `NO_ROLE_KINDS` is a deny, whatever its letter (fail
      closed: the import check makes it unreachable for the catalogue's own kinds);
    * a `-` ceiling is a deny, whatever the roles;
    * an EXPLICIT-ONLY action (`permission_roles.EXPLICIT_ONLY_ACTIONS`) needs a role of the kind
      that holds it, for every kind, a human admin included: no ceiling stands in for the grant;
    * otherwise a no-role kind, and any kind on an installation-scope action, keeps its ceiling;
    * otherwise (a role kind, a project action): `Y` with a role holding the action is an allow,
      `C` or `O` with one is `conditional` (the existing condition decides), and without a role
      holding it each is a deny.

    The most permissive kind wins."""
    best = Decision("deny", "?", kinds[0] if kinds else "?")
    installation = False
    try:
        installation = catalogue.action(action_id).scope == catalogue.INSTALLATION
    except KeyError:
        return best
    explicit_only = action_id in permission_roles.EXPLICIT_ONLY_ACTIONS
    for kind in kinds:
        try:
            letter = catalogue.ceiling(action_id, kind)
        except KeyError:
            continue
        outcome: Outcome = _OUTCOME[letter]  # type: ignore[assignment]
        if kind not in ROLE_KINDS and kind not in NO_ROLE_KINDS:
            outcome = "deny"
        elif letter == "-":
            outcome = "deny"
        elif explicit_only or (kind in ROLE_KINDS and not installation):
            held = any(action_id in role.actions for role in roles_of(kind))
            outcome = outcome if held else "deny"
        if _RANK[outcome] > _RANK[best.outcome] or best.letter == "?":
            best = Decision(outcome, letter, kind)
    return best


def boot_contract_problems() -> list[str]:
    """CL-853 §2.1, the boot contract: every project-scope action with a `Y`, `C` or `O` for a kind
    that needs a role for it (a role kind; for an explicit-only action every kind) is held by at
    least one role, so no positive letter is unreachable by construction. Empty when it holds."""
    held = frozenset().union(*(r.actions for r in permission_roles.ROLES))
    problems = []
    for a in catalogue.ACTIONS:
        if a.scope == catalogue.INSTALLATION or a.id in held:
            continue
        explicit_only = a.id in permission_roles.EXPLICIT_ONLY_ACTIONS
        needing = [
            k
            for k, letter in a.ceilings.items()
            if letter != "-" and (explicit_only or k in ROLE_KINDS)
        ]
        if needing:
            problems.append(f"{a.id} has a positive letter for {', '.join(sorted(needing))}")
    return problems


if _problems := boot_contract_problems():
    raise RuntimeError(f"the boot contract does not hold: {_problems}")
