"""CL-853 S1 (§2.3): every status change today's API accepts, mapped to the action it needs.

DORMANT: nothing calls `actions_for_move` or `actions_for_create` from a request. They are the
table step 8 enforces (§2.7) and the per-transition preview reads (§2.10).

`EDGE_TABLE` is GENERATED at import: every status pair (`STATUSES` x `STATUSES`) x the STORED
resolution (none, plain, rejected) x the REQUESTED resolution (left out, explicit null, rejected)
x whether the reason changes, run through the move's OWN checks (`board._check_resolution` and
`board.resolution_after_move`). A combination the move accepts must map to an action through
`MOVES`, the one hand-written table; an unmapped one stops the start (fail closed, never a skip).
The creations are enumerated apart (`CREATIONS`, every status). The requested resolutions are
read from the contract, so a new resolution value stops the start until it is mapped.

The plan's "requested plain" is the explicit null: the contract's only resolution value is
`rejected`, and an explicit null asks for a plain Done (`api/routers/tickets.py` move route).
"""

from __future__ import annotations

import typing
from dataclasses import dataclass

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.contracts.common import STATUSES, Resolution
from crewhub_loops.contracts.tickets import CreateTicketRequest, MoveTicketRequest
from crewhub_loops.domain import board

OMITTED = "omitted"  # the request leaves `resolution` out (`board.KEEP_RESOLUTION`)
NULL = "null"  # an explicit null: a plain Done
STORED = ("none", "plain", "rejected")  # none: an open ticket; plain or rejected: a Done one
REQUESTED = (OMITTED, NULL, *typing.get_args(Resolution))

# What a move does to the ticket, from the move's own result. A Done -> Done move is a reorder
# when the resolution and its reason stay, else the change it makes to them.
OPEN, PLAIN, REJECTED = "open", "plain", "rejected"
POSITION, TO_REJECTED, TO_PLAIN, NEW_REASON = "position", "to_rejected", "to_plain", "new_reason"

_PLAN, _WORK = "ticket.move_plan", "ticket.move_work"
_O = ("backlog", "planned", "in_progress", "review")  # the open statuses

# THE hand-written table: (from, to, what the move does) -> the one action it needs (§2.3).
MOVES: dict[tuple[str, str, str], str] = {
    **{(s, s, OPEN): "ticket.reorder" for s in _O},
    ("backlog", "planned", OPEN): _PLAN,
    ("planned", "backlog", OPEN): _PLAN,
    ("backlog", "in_progress", OPEN): _WORK,
    ("backlog", "review", OPEN): _WORK,
    ("planned", "in_progress", OPEN): _WORK,
    ("planned", "review", OPEN): _WORK,
    ("in_progress", "review", OPEN): _WORK,
    ("review", "in_progress", OPEN): _WORK,
    ("in_progress", "backlog", OPEN): _PLAN,
    ("in_progress", "planned", OPEN): _PLAN,
    ("review", "backlog", OPEN): _PLAN,
    ("review", "planned", OPEN): _PLAN,
    **{(s, "done", PLAIN): "ticket.close" for s in _O},
    **{(s, "done", REJECTED): "ticket.reject" for s in _O},
    **{("done", s, OPEN): "ticket.reopen" for s in _O},
    ("done", "done", POSITION): "ticket.reorder",
    ("done", "done", TO_REJECTED): "ticket.reject",
    ("done", "done", TO_PLAIN): "ticket.close",
    ("done", "done", NEW_REASON): "ticket.reject",
}

# A creation, per status: the create route has no resolution field (asserted at import), so every
# creation is plain.
CREATIONS: dict[str, tuple[str, ...]] = {
    "backlog": ("ticket.create",),
    "planned": ("ticket.create", _PLAN),
    "in_progress": ("ticket.create", _WORK),
    "review": ("ticket.create", _WORK),
    "done": ("ticket.create_done",),
}

# Locked: the explicit Ready for Deploy change, through either road, needs this action alone (§2.7).
READY: tuple[str, ...] = ("ticket.mark_ready",)
# Planned Intake edges (§2.3; no road before the Intake steps).
INTAKE: dict[str, tuple[str, ...]] = {
    "submit": ("intake.submit",),
    "admit_backlog": ("intake.admit",),
    "admit_planned": ("intake.admit",),
    "decline": ("intake.decline",),
}


@dataclass(frozen=True)
class Edge:
    id: str  # stable: a status rule (S8) names this id
    from_status: str  # "" for a creation
    to_status: str
    stored: str
    requested: str
    reason_changed: bool
    actions: tuple[str, ...]


def _stored_value(stored: str) -> tuple[str | None, str | None]:
    return {"none": (None, None), "plain": (None, None), "rejected": ("rejected", "old")}[stored]


def _requested_value(
    requested: str, stored: str, reason_changed: bool
) -> tuple[str | None, str | None]:
    """The request as the route passes it. Without a resolution, a changed reason means a reason
    is sent (the move refuses it); with `rejected`, an unchanged reason is the stored one (only a
    stored rejection has one, so elsewhere no reason is sent and the move refuses it)."""
    if requested in (OMITTED, NULL):
        reason = "new" if reason_changed else None
    else:
        reason = "new" if reason_changed else _stored_value(stored)[1]
    if requested == OMITTED:
        return board.KEEP_RESOLUTION, reason
    if requested == NULL:
        return None, reason
    return requested, reason


def what_it_does(
    from_status: str,
    stored: tuple[str | None, str | None],
    to: str,
    result: tuple[str | None, str | None],
) -> str:
    """What a move does, from its own result (`board.resolution_after_move`)."""
    if to != "done":
        return OPEN
    if from_status != "done":
        return REJECTED if result[0] == "rejected" else PLAIN
    if result == stored:
        return POSITION
    if result[0] != "rejected":
        return TO_PLAIN
    return TO_REJECTED if stored[0] != "rejected" else NEW_REASON


def actions_for_move(
    from_status: str,
    to: str,
    stored: tuple[str | None, str | None],
    result: tuple[str | None, str | None],
) -> tuple[str, ...]:
    """The action a move needs. A move with no mapping raises KeyError: the caller refuses it."""
    return (MOVES[(from_status, to, what_it_does(from_status, stored, to, result))],)


def actions_for_create(status: str) -> tuple[str, ...]:
    return CREATIONS[status]


def _accepted(
    from_status: str, stored: str, to: str, requested: str, reason_changed: bool
) -> tuple[str | None, str | None] | None:
    """The move's own checks: the resolution's result, or None when the move refuses the request."""
    resolution, reason = _requested_value(requested, stored, reason_changed)
    try:
        cleaned = board._check_resolution(to, resolution, reason)  # noqa: SLF001 (the move's own check)
    except ApiError:
        return None
    return board.resolution_after_move(
        from_status, _stored_value(stored), to, (resolution, cleaned)
    )


def generate(
    moves: dict[tuple[str, str, str], str] | None = None,
) -> tuple[tuple[Edge, ...], list[str]]:
    """Every accepted combination with its action, and the problems: an accepted one with no
    mapping, a mapping no combination uses, an action the catalogue lacks."""
    table = MOVES if moves is None else moves
    edges: list[Edge] = []
    problems: list[str] = []
    used: set[tuple[str, str, str]] = set()
    for f in STATUSES:
        for stored in ("plain", "rejected") if f == "done" else ("none",):
            for to in STATUSES:
                for requested in REQUESTED:
                    for changed in (False, True):
                        result = _accepted(f, stored, to, requested, changed)
                        if result is None:
                            continue
                        key = (f, to, what_it_does(f, _stored_value(stored), to, result))
                        eid = f"move:{f}>{to}:{stored}:{requested}:{'new' if changed else 'same'}"
                        if key not in table:
                            problems.append(f"{eid} is accepted and maps to no action")
                            continue
                        used.add(key)
                        edges.append(Edge(eid, f, to, stored, requested, changed, (table[key],)))
    problems += [f"the mapping {k} matches no accepted move" for k in sorted(set(table) - used)]
    for s in STATUSES:
        if s not in CREATIONS:
            problems.append(f"creating in {s} maps to no action")
        else:
            edges.append(Edge(f"create:{s}", "", s, "none", OMITTED, False, CREATIONS[s]))
    if "resolution" in CreateTicketRequest.model_fields:
        problems.append("the create route takes a resolution: map its creations")
    if "resolution" not in MoveTicketRequest.model_fields:
        problems.append("the move route lost its resolution: regenerate the table")
    named = (
        {a for e in edges for a in e.actions} | set(READY) | {a for v in INTAKE.values() for a in v}
    )
    for a in sorted(named):
        try:
            catalogue.action(a)
        except KeyError:
            problems.append(f"{a} is no catalogue action")
    return tuple(edges), problems


EDGE_TABLE: tuple[Edge, ...] = generate()[0]
if generate()[1]:
    raise RuntimeError(f"the transition table is incomplete: {generate()[1]}")
