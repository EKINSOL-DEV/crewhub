"""CL-853 S1 (§2.3): every status change today's API accepts, mapped to the action it needs.

The write journal reads `actions_for_move` and `actions_for_create` to observe coverage.
Permission enforcement remains dormant until step 8 (§2.7). The preview uses the same table (§2.10).

`EDGE_TABLE` is GENERATED: every status pair (`STATUSES` x `STATUSES`) x the STORED resolution x
the REQUESTED resolution (left out, explicit null, or a contract value) x whether the reason
changes, run through the move's OWN checks (`domain/move_resolution.py`, the leaf module the move
itself calls). The stored resolution is what the data can hold: `none` for an open ticket (a move
out of Done clears it), `plain` or a supported value for a Done one. A combination the move
accepts must map to an action through `MOVES`, the one hand-written table. Creations are listed
apart (`CREATIONS`, every status, never empty).

FAIL CLOSED, AT THE START: `assert_transition_table` (called by `create_app` with the other boot
checks) refuses to start on any problem `generate` finds: an accepted combination with no mapping,
a mapping no combination uses, a creation with no action, an action the catalogue lacks, or a
resolution value outside `SUPPORTED_RESOLUTIONS`. The supported vocabulary is explicit: a NEW
contract value is never read as "not rejected, so plain"; it stops the start until it is mapped.

The plan's "requested plain" is the explicit null: the contract's only resolution value is
`rejected`, and an explicit null asks for a plain Done (`api/routers/tickets.py` move route).

Each edge has two ids. `id` names the exact request combination. `rule_key` is the row a status
rule names (S8): (from, to, what the move does), which is the `MOVES` key; several requests that
make the same change share it, so a rule on one cannot be passed by sending its twin.
"""

from __future__ import annotations

import typing
from collections.abc import Iterable
from dataclasses import dataclass

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.contracts.common import STATUSES, Resolution
from crewhub_loops.contracts.tickets import CreateTicketRequest, MoveTicketRequest
from crewhub_loops.domain import move_resolution

OMITTED = "omitted"  # the request leaves `resolution` out (`move_resolution.KEEP_RESOLUTION`)
NULL = "null"  # an explicit null: a plain Done
# The resolution values this table maps, written out: the contract's values must be exactly these.
SUPPORTED_RESOLUTIONS: tuple[str, ...] = ("rejected",)
CONTRACT_RESOLUTIONS: tuple[str, ...] = typing.get_args(Resolution)
REQUESTED: tuple[str, ...] = (OMITTED, NULL, *CONTRACT_RESOLUTIONS)
STORED_OPEN = ("none",)
STORED_DONE: tuple[str, ...] = ("plain", *SUPPORTED_RESOLUTIONS)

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

# A creation, per status: the create route has no resolution field (checked), so every creation
# is plain.
CREATIONS: dict[str, tuple[str, ...]] = {
    "backlog": ("ticket.create",),
    "planned": ("ticket.create", _PLAN),
    "in_progress": ("ticket.create", _WORK),
    "review": ("ticket.create", _WORK),
    "done": ("ticket.create_done",),
}

# Locked rows outside the status edges: the explicit Ready for Deploy change, through either road,
# needs this action alone (§2.7); the planned Intake edges (no road before the Intake steps). S8
# gives them row ids when status rules can name rows.
READY: tuple[str, ...] = ("ticket.mark_ready",)
INTAKE: dict[str, tuple[str, ...]] = {
    "submit": ("intake.submit",),
    "admit_backlog": ("intake.admit",),
    "admit_planned": ("intake.admit",),
    "decline": ("intake.decline",),
}


@dataclass(frozen=True)
class Edge:
    id: str  # the exact request combination
    rule_key: str  # the row a status rule names (S8): from>to:what the move does
    from_status: str  # "" for a creation
    to_status: str
    stored: str
    requested: str
    reason_changed: bool
    actions: tuple[str, ...]


Pair = tuple[str | None, str | None]


def _stored_value(stored: str) -> Pair:
    return (None, None) if stored in ("none", "plain") else (stored, "old")


def _requested_value(requested: str, stored: str, reason_changed: bool) -> Pair:
    """The request as the route passes it. Without a resolution, a changed reason means a reason
    is sent (the move refuses it); with a resolution, an unchanged reason is the stored one (only a
    stored resolution has one, so elsewhere no reason is sent and the move refuses it)."""
    if requested in (OMITTED, NULL):
        reason = "new" if reason_changed else None
    else:
        reason = "new" if reason_changed else _stored_value(stored)[1]
    if requested == OMITTED:
        return move_resolution.KEEP_RESOLUTION, reason
    if requested == NULL:
        return None, reason
    return requested, reason


def _resolution_kind(value: str | None) -> str:
    """PLAIN or REJECTED; any other value names itself, so no `MOVES` key can hold it."""
    if value is None:
        return PLAIN
    if value == "rejected":
        return REJECTED
    return f"unsupported:{value}"


def what_it_does(from_status: str, stored: Pair, to: str, result: Pair) -> str:
    """What a move does, from its own result (`move_resolution.resolution_after_move`)."""
    if to != "done":
        return OPEN
    kind = _resolution_kind(result[0])
    if from_status != "done":
        return kind
    if result == stored:
        return POSITION
    if kind == PLAIN:
        return TO_PLAIN
    if kind != REJECTED:
        return kind
    return TO_REJECTED if stored[0] != "rejected" else NEW_REASON


def actions_for_move(from_status: str, to: str, stored: Pair, result: Pair) -> tuple[str, ...]:
    """The action a move needs. A move with no mapping raises KeyError: the caller refuses it."""
    return (MOVES[(from_status, to, what_it_does(from_status, stored, to, result))],)


def actions_for_create(status: str) -> tuple[str, ...]:
    """The actions a creation needs. A status with no (or an empty) mapping raises KeyError."""
    actions = CREATIONS[status]
    if not actions:
        raise KeyError(status)
    return actions


def _accepted(
    from_status: str, stored: str, to: str, requested: str, reason_changed: bool
) -> Pair | None:
    """The move's own checks: the resolution's result, or None when the move refuses it."""
    resolution, reason = _requested_value(requested, stored, reason_changed)
    try:
        cleaned = move_resolution.check_resolution(to, resolution, reason)
    except ApiError:
        return None
    return move_resolution.resolution_after_move(
        from_status, _stored_value(stored), to, (resolution, cleaned)
    )


def generate(
    moves: dict[tuple[str, str, str], str] | None = None,
    creations: dict[str, tuple[str, ...]] | None = None,
    contract: Iterable[str] | None = None,
) -> tuple[tuple[Edge, ...], list[str]]:
    """Every accepted combination with its action, and the problems. The arguments replace the
    module's tables and the contract's resolution values (a test plants a gap or a new value; the
    start uses the real ones)."""
    table = MOVES if moves is None else moves
    made = CREATIONS if creations is None else creations
    values = tuple(CONTRACT_RESOLUTIONS if contract is None else contract)
    edges: list[Edge] = []
    # the contract's OWN values against the supported list, before the two synthetic requests
    # (left out, explicit null) join them: a real value named "null" or "omitted" is new too
    problems = [
        f"the resolution value {v!r} is not supported: map it"
        for v in values
        if v not in SUPPORTED_RESOLUTIONS
    ]
    problems += [
        f"the supported resolution value {v!r} is gone from the contract"
        for v in SUPPORTED_RESOLUTIONS
        if v not in values
    ]
    asked = (OMITTED, NULL, *(v for v in values if v not in (OMITTED, NULL)))
    used: set[tuple[str, str, str]] = set()
    for f in STATUSES:
        for stored in STORED_DONE if f == "done" else STORED_OPEN:
            for to in STATUSES:
                for req in asked:
                    for changed in (False, True):
                        result = _accepted(f, stored, to, req, changed)
                        if result is None:
                            continue
                        key = (f, to, what_it_does(f, _stored_value(stored), to, result))
                        eid = f"move:{f}>{to}:{stored}:{req}:{'new' if changed else 'same'}"
                        if key not in table:
                            problems.append(f"{eid} is accepted and maps to no action")
                            continue
                        used.add(key)
                        rule = f"move:{key[0]}>{key[1]}:{key[2]}"
                        edges.append(Edge(eid, rule, f, to, stored, req, changed, (table[key],)))
    problems += [f"the mapping {k} matches no accepted move" for k in sorted(set(table) - used)]
    for s in STATUSES:
        if not made.get(s):
            problems.append(f"creating in {s} maps to no action")
        else:
            edges.append(Edge(f"create:{s}", f"create:{s}", "", s, "none", OMITTED, False, made[s]))
    if "resolution" in CreateTicketRequest.model_fields:
        problems.append("the create route takes a resolution: map its creations")
    if "resolution" not in MoveTicketRequest.model_fields:
        problems.append("the move route lost its resolution: regenerate the table")
    named = {a for e in edges for a in e.actions} | set(READY)
    named |= {a for acts in INTAKE.values() for a in acts}
    for a in sorted(named):
        try:
            catalogue.action(a)
        except KeyError:
            problems.append(f"{a} is no catalogue action")
    return tuple(edges), problems


def assert_transition_table() -> None:
    """The start check (`create_app`): refuse to start on any problem of the generated table."""
    if problems := generate()[1]:
        raise RuntimeError(f"the transition table is incomplete: {problems}")


EDGE_TABLE: tuple[Edge, ...] = generate()[0]
