"""CL-853: what the write boundary leaves an agent from outside a project, for the comparison.

While the boundary is `on` it refuses such an agent every write on its roads, except where somebody
let it in (`ties`). The roles ask the same table afterwards. So what the boundary refuses already is
no loss of the roles, and what hangs on a tie in both hangs on it before and after.

Worked out from the roads of the catalogue, the roads of the boundary and the table of ties, never
from a list of actions: whatever does not follow from those three stays the loss that it was."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import write_boundary
from crewhub_loops.domain import ties

Road = tuple[str, str]

# The boundary lets the agent that has the ticket pass, and still nobody from outside can do these.
_NEVER = {
    "ticket.reopen": "a tie counts on an open ticket only, and this one is closed",
    "ticket.park": "the agent that has the ticket may not park it (`park_by_assignee`)",
}
# The boundary lets the agent that has the ticket pass, and then only the owner of a milestone goes
# on (`milestone_members.may_organise`). No tie holds this one, so for that agent it is a loss.
_NEEDS_MILESTONE = "ticket.milestone"


@dataclass(frozen=True, slots=True)
class Left:
    now: bool  # there is a road on which the boundary lets it in somewhere
    after: bool  # wherever that is, the same tie counts once the roles decide


def _roads() -> dict[str, list[Road]]:
    found: dict[str, list[Road]] = {}
    for roads in (catalogue.ROADS, catalogue.PLUGIN_ROADS):
        for road, actions in roads.items():
            if road[0] in write_boundary.WRITE_METHODS:
                for action in actions:
                    found.setdefault(action, []).append(road)
    return found


def _tied(action: str, kind: str) -> bool:
    return any(t.active and t.kind == kind and action in t.actions for t in ties.TIES)


def _on(action: str, road: Road, how: str) -> Left:
    """One road that the boundary judges, for an agent that is no member, lead or operator."""
    if how == "ticket":
        return Left(True, _tied(action, "ticket"))
    if how == "comment":  # the agent that has the ticket passes too; the comment must be its own
        return Left(True, _tied(action, "comment"))
    named, kind = ties.ROADS.get(road, ("", ""))
    if not _tied(named, kind):
        return Left(False, False)
    return Left(True, _tied(action, kind))


def left(*, owns_milestone: bool) -> Mapping[str, Left]:
    """Per action of a project that the boundary decides about. An action that is not here stays as
    it was: it has a road that the boundary does not judge."""
    found: dict[str, Left] = {}
    roads = _roads()
    for action in catalogue.ACTIONS:
        mine = roads.get(action.id, [])
        if action.status != "existing" or action.scope != catalogue.PROJECT or not mine:
            continue
        judged = [
            (road, how)
            for road in mine
            for how in [next((h for p, h in write_boundary.COVERED if p.match(road[1])), None)]
            if how is not None
        ]
        if not judged and _tied(action.id, "attachment"):
            found[action.id] = Left(True, True)  # its own file: the uploader is asked in both
        if len(judged) != len(mine):
            continue
        if action.id in _NEVER or (action.id == _NEEDS_MILESTONE and not owns_milestone):
            found[action.id] = Left(False, False)
            continue
        open_ = [one for one in (_on(action.id, road, how) for road, how in judged) if one.now]
        found[action.id] = Left(bool(open_), bool(open_) and all(one.after for one in open_))
    return found
