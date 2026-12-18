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

from dataclasses import dataclass
from typing import Literal

from crewhub_loops.auth import permission_catalogue as catalogue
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
