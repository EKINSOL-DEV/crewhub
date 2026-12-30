"""Milestone membership and preparation (CL-37 M2b, PLAN-crewhub-loops-milestones §2.2, §7.1,
§7.3).

A ticket is in at most one milestone of its own project. People, the project's lead agent and (for
its own milestone) the milestone's owner agent organise membership; nobody else does, and
lifecycle and hand-off stay with people. Every change is one ticket `version` bump, a `milestone`
history row and a `milestone_members_log` row per step; a transfer is two steps (detach, attach)
in one transaction. A ticket prepared under a milestone is *held*: it is in Backlog, creates no
delivery and wakes nobody until a person releases it.

Bulk operations are all or nothing: one snapshot (`{id, version}` per ticket), every rule checked,
then every write; any failure rolls the whole transaction back."""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import lifecycle, role_asks
from crewhub_loops.domain.common import CheckTyped, Reader, get_principal, judged_last
from crewhub_loops.domain.features import MILESTONES, require_feature
from crewhub_loops.domain.milestones import (
    check_revision,
    get_active_milestone,
    get_milestone,
    milestone_event,
    milestone_key,
    require_open,
)
from crewhub_loops.domain.projects import get_project_by_id, require_active_project
from crewhub_loops.domain.ticket_write import TicketChange, change_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import Entry
from crewhub_loops.timeutil import now_iso

MAX_BATCH = 100


@dataclass(frozen=True)
class Op:
    """One membership step of one ticket, in history order."""

    old: str | None
    new: str | None
    kind: Literal["attach", "detach"]
    milestone_id: str
    reason: str | None = None


# -- who may organise ---------------------------------------------------------------------------


def may_organise(reader: Reader, actor_id: str, milestone: sqlite3.Row) -> bool:
    """A person; the project's lead agent (any milestone of its project); the milestone's owner
    agent (that milestone). Other lead agents, routers and probes never."""
    principal = get_principal(reader, actor_id)
    if principal is None:
        return False
    if principal["kind"] == "user":
        return True
    if (
        principal["kind"] != "agent"
        or principal["agent_role"] != "lead"
        or principal["agent_disabled"]
    ):
        return False
    project = get_project_by_id(reader, str(milestone["project_id"]))
    return bool(project["lead_id"] == actor_id or milestone["owner_id"] == actor_id)


def require_organiser(reader: Reader, actor_id: str, *milestones: sqlite3.Row | None) -> None:
    """Every milestone named must authorise the actor (the source and the target of a transfer)."""
    for milestone in milestones:
        if milestone is not None and not may_organise(reader, actor_id, milestone):
            raise ApiError("forbidden", "You may not organise this milestone")


# -- the rules of one ticket --------------------------------------------------------------------


def _key(reader: Reader, milestone: sqlite3.Row) -> str:
    project = get_project_by_id(reader, str(milestone["project_id"]))
    return milestone_key(str(project["key"]), int(milestone["number"]))


def is_carrier(reader: Reader, ticket_id: str) -> bool:
    return reader.query_one("SELECT 1 FROM releases WHERE ticket_id = ?", (ticket_id,)) is not None


def plan(
    tx: Tx,
    ticket: sqlite3.Row,
    target_id: str | None,
    actor_id: str,
    *,
    detach_reason: str = "cleared",
) -> list[Op]:
    """The steps that put `ticket` under `target_id` (`None` = out of its milestone), after
    checking every rule; `[]` when it is there already. Raises 404, 400 `other_project`, 403, 409
    `feature_off`, `milestone_closed`, `milestone_archived`, `carrier_ticket` or
    `ticket_archived`."""
    require_feature(tx, str(ticket["project_id"]), MILESTONES)
    if (
        ticket["parent_id"] is not None
    ):  # CL-111: a subtask follows its parent's milestone, it has none of its own
        raise ApiError(
            "validation_error",
            "A subtask has no milestone of its own: it follows its parent",
            {"field": "milestoneId", "reason": "subtask"},
        )
    target = None if target_id is None else get_milestone(tx, target_id)
    if target is not None and str(target["project_id"]) != str(ticket["project_id"]):
        raise ApiError(
            "validation_error",
            "The milestone belongs to another project",
            {"field": "milestoneId", "reason": "other_project"},
        )
    current = ticket["milestone_id"]
    if target is not None and current == target["id"]:
        return []
    source = None if current is None else get_milestone(tx, str(current))
    if source is None and target is None:
        return []
    if ticket["archived_at"] is not None:
        raise ApiError("ticket_archived", "This ticket is archived")
    if target is not None and is_carrier(tx, str(ticket["id"])):
        raise ApiError("carrier_ticket", "A release's carrier ticket cannot join a milestone")
    for milestone in (source, target):
        if milestone is not None:
            require_open(milestone)
    require_organiser(tx, actor_id, source, target)
    ops: list[Op] = []
    if source is not None:
        reason = f"moved to {_key(tx, target)}" if target is not None else detach_reason
        ops.append(Op(str(source["id"]), None, "detach", str(source["id"]), reason))
    if target is not None:
        ops.append(Op(None, str(target["id"]), "attach", str(target["id"])))
    return ops


def record(tx: Tx, ticket_id: str, actor_id: str, ops: Sequence[Op]) -> None:
    """The `milestone` history row and its log row of every step (the log discovers membership by
    history id, so one row per history row)."""
    for op in ops:
        history_id = tx.add_history(ticket_id, actor_id, "milestone", op.old, op.new)
        tx.execute(
            "INSERT INTO milestone_members_log (history_id, milestone_id, ticket_id, op, reason)"
            " VALUES (?, ?, ?, ?, ?)",
            (history_id, op.milestone_id, ticket_id, op.kind, op.reason),
        )


def final_milestone(ticket: sqlite3.Row, ops: Sequence[Op]) -> str | None:
    """Where the ticket ends up after `ops`."""
    return ticket["milestone_id"] if not ops else ops[-1].new


def emit_changes(
    tx: Tx,
    actor_id: str,
    ops_by_ticket: dict[str, list[Op]],
) -> None:
    """One `milestone.tickets_attached` per target and one `milestone.tickets_detached` per
    source, of a whole call (so a page refetches once), project scoped."""
    attached: dict[str, list[str]] = {}
    detached: dict[str, tuple[list[str], str | None]] = {}
    for ticket_id, ops in ops_by_ticket.items():
        for op in ops:
            if op.kind == "attach":
                attached.setdefault(op.milestone_id, []).append(ticket_id)
            else:
                ids, _ = detached.setdefault(op.milestone_id, ([], op.reason))
                ids.append(ticket_id)
    for milestone_id, ids in attached.items():
        milestone_event(
            tx, "milestone.tickets_attached", get_milestone(tx, milestone_id), actor_id,
            {"ticketIds": ids},
        )  # fmt: skip
    for milestone_id, (ids, reason) in detached.items():
        milestone_event(
            tx, "milestone.tickets_detached", get_milestone(tx, milestone_id), actor_id,
            {"ticketIds": ids, "reason": reason},
        )  # fmt: skip


def write_change(tx: Tx, ticket: sqlite3.Row, ops: Sequence[Op], actor_id: str) -> None:
    """One ticket of a bulk call: the column, the version, the history, the log and
    `ticket.updated`."""
    now = now_iso()
    ticket_id = str(ticket["id"])
    new_id = final_milestone(ticket, ops)
    actions = ("milestone.members",)
    entry = Entry(
        "tickets",
        "update",
        ticket_id,
        columns=frozenset({"structure", "bookkeeping"}),
        actions=actions,
    )
    fields = {"milestone_id": new_id}
    change_ticket(
        tx,
        ticket_id,
        fields,
        now=now,
        intent=TicketChange(tx.write_identity, entry, fields, now=now),
    )
    record(tx, ticket_id, actor_id, ops)
    tx.emit(
        "ticket.updated",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={
            "changed": ["milestone"],
            "milestone": {"old": ticket["milestone_id"], "new": new_id},
        },
    )


# -- the snapshot of a bulk call ----------------------------------------------------------------


def _snapshot(
    tx: Tx, milestone: sqlite3.Row, pairs: Sequence[tuple[str, int]], *, attaching: bool
) -> list[sqlite3.Row]:
    """The tickets of `pairs`, all rules checked before anything is written: the same project (400
    `other_project`), no release carrier (409), unarchived (409), and at the version the caller saw
    (409 `snapshot_stale {ids}`; an unknown id is stale too)."""
    ids = [i for i, _ in pairs]
    marks = ", ".join("?" for _ in ids)
    found = {
        str(r["id"]): r
        for r in tx.query(f"SELECT * FROM tickets WHERE id IN ({marks})", tuple(ids))  # noqa: S608
    }
    other = [i for i in ids if i in found and found[i]["project_id"] != milestone["project_id"]]
    if other:
        raise ApiError(
            "validation_error",
            "A ticket belongs to another project",
            {"field": "tickets", "reason": "other_project", "ids": other},
        )
    if attaching:
        carriers = [i for i in ids if i in found and is_carrier(tx, i)]
        if carriers:
            raise ApiError(
                "carrier_ticket",
                "A release's carrier ticket cannot join a milestone",
                {"ids": carriers},
            )
    archived = [i for i in ids if i in found and found[i]["archived_at"] is not None]
    if archived:
        raise ApiError("ticket_archived", "A ticket is archived", {"ids": archived})
    stale = [i for i, v in pairs if i not in found or int(found[i]["version"]) != v]
    if stale:
        raise ApiError("snapshot_stale", "A ticket changed since you saw it", {"ids": stale})
    return [found[i] for i in ids]


def attach_tickets(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    revision: int,
    tickets: Sequence[tuple[str, int]],
) -> tuple[list[sqlite3.Row], list[tuple[sqlite3.Row, sqlite3.Row]]]:
    """Attach up to 100 tickets to the milestone, moving those that are in another one. Returns
    `(attached, transferred)` as the updated ticket rows, the transferred ones with their source
    milestone. A ticket already in the milestone changes nothing and is not listed."""
    if not 1 <= len(tickets) <= MAX_BATCH:
        raise ApiError("validation_error", "Send 1-100 tickets", {"field": "tickets"})
    with write_tx(db, bus) as tx:
        target = get_active_milestone(tx, ref)
        require_active_project(tx, str(target["project_id"]))
        require_open(target)
        check_revision(target, revision)
        require_organiser(tx, actor_id, target)
        rows = _snapshot(tx, target, tickets, attaching=True)
        if any(row["milestone_id"] != target["id"] for row in rows):
            role_asks.ask(
                tx,
                actor_id,
                "milestone.members",
                str(target["project_id"]),
                on=("milestone", str(target["id"])),
            )
            lifecycle.require_started(db, "milestones")
        ops_by_ticket: dict[str, list[Op]] = {}
        moved_from: dict[str, sqlite3.Row] = {}
        for row in rows:
            ops = plan(tx, row, str(target["id"]), actor_id)
            if not ops:
                continue
            if row["milestone_id"] is not None:
                moved_from[str(row["id"])] = get_milestone(tx, str(row["milestone_id"]))
            write_change(tx, row, ops, actor_id)
            ops_by_ticket[str(row["id"])] = ops
        emit_changes(tx, actor_id, ops_by_ticket)
        fresh = {i: tx.query_one("SELECT * FROM tickets WHERE id = ?", (i,)) for i in ops_by_ticket}
    attached = [r for i, r in fresh.items() if r is not None and i not in moved_from]
    transferred = [
        (r, moved_from[i]) for i, r in fresh.items() if r is not None and i in moved_from
    ]
    return attached, transferred


def detach_tickets(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    revision: int,
    tickets: Sequence[tuple[str, int]],
    reason: str,
) -> list[sqlite3.Row]:
    """Take up to 100 tickets out of the milestone, with a reason. There is no ticket status for
    it."""
    if not 1 <= len(tickets) <= MAX_BATCH:
        raise ApiError("validation_error", "Send 1-100 tickets", {"field": "tickets"})
    if not 1 <= len(reason) <= 200:
        raise ApiError(
            "validation_error", "A reason of 1-200 characters is required", {"field": "reason"}
        )
    with write_tx(db, bus) as tx:
        target = get_active_milestone(tx, ref)
        require_active_project(tx, str(target["project_id"]))
        require_open(target)
        check_revision(target, revision)
        require_organiser(tx, actor_id, target)
        rows = _snapshot(tx, target, tickets, attaching=False)
        outside = [str(r["id"]) for r in rows if r["milestone_id"] != target["id"]]
        if outside:
            raise ApiError(
                "validation_error",
                "A ticket is not in this milestone",
                {"field": "tickets", "reason": "not_member", "ids": outside},
            )
        ops_by_ticket: dict[str, list[Op]] = {}
        for row in rows:
            ops = plan(tx, row, None, actor_id, detach_reason=reason)
            write_change(tx, row, ops, actor_id)
            ops_by_ticket[str(row["id"])] = ops
        role_asks.ask(tx, actor_id, "milestone.members", str(target["project_id"]))
        emit_changes(tx, actor_id, ops_by_ticket)
        fresh = [tx.query_one("SELECT * FROM tickets WHERE id = ?", (i,)) for i in ops_by_ticket]
    return [r for r in fresh if r is not None]


# -- held tickets -------------------------------------------------------------------------------


def check_held_creation(
    tx: Tx,
    actor_id: str,
    project: sqlite3.Row,
    milestone_id: str | None,
    held: bool | None,
    status: str,
) -> sqlite3.Row | None:
    """The milestone a new ticket is prepared under, after every rule; `None` for an ordinary
    ticket. `milestoneId` needs `held: true` (400 `held_required`), `held` needs a `milestoneId`,
    and a held ticket starts in Backlog. Only a person, the project's lead agent or the
    milestone's owner agent."""
    if milestone_id is None:
        if held:
            raise ApiError(
                "validation_error", "held needs a milestoneId",
                {"field": "held", "reason": "milestone_required"},
            )  # fmt: skip
        return None
    if held is not True:
        raise ApiError(
            "validation_error", "milestoneId needs held: true",
            {"field": "held", "reason": "held_required"},
        )  # fmt: skip
    if status != "backlog":
        raise ApiError(
            "validation_error", "A prepared ticket starts in Backlog",
            {"field": "status", "reason": "held_backlog"},
        )  # fmt: skip
    require_feature(tx, str(project["id"]), MILESTONES)
    milestone = get_milestone(tx, milestone_id)
    if milestone["project_id"] != project["id"]:
        raise ApiError(
            "validation_error", "The milestone belongs to another project",
            {"field": "milestoneId", "reason": "other_project"},
        )  # fmt: skip
    require_open(milestone)
    require_organiser(tx, actor_id, milestone)
    return milestone


def record_creation(tx: Tx, ticket_id: str, actor_id: str, milestone: sqlite3.Row) -> None:
    """A held ticket's first history: it joined the milestone and was held, in the creating
    transaction."""
    record(
        tx, ticket_id, actor_id, [Op(None, str(milestone["id"]), "attach", str(milestone["id"]))]
    )
    tx.add_history(ticket_id, actor_id, "held", False, True)
    emit_changes(
        tx, actor_id, {ticket_id: [Op(None, str(milestone["id"]), "attach", str(milestone["id"]))]}
    )


def create_held_ticket(
    db: Database,
    bus: Bus | None,
    milestone_id: str,
    *,
    actor_id: str,
    title: str,
    body: dict[str, Any] | None = None,
    body_text: str = "",
    kind: str = "task",
    priority: str = "normal",
    label_ids: Sequence[str] = (),
    deploy_unavailable: lifecycle.Blocked = False,
    extra: Any = None,
    check_typed: CheckTyped | None = None,
) -> sqlite3.Row:
    """A prepared ticket in Backlog under the milestone, in one transaction, with no delivery.

    `check_typed` (CL-624 step 3): only a route that takes TYPED text passes it, an automatic
    writer never. It runs LAST in this transaction (`judged_last`): every answer of today comes
    first, and a refusal rolls the whole transaction back."""
    from crewhub_loops.domain.tickets import (  # noqa: PLC0415 - import cycle
        create_ticket_in_tx,
        note_ready_at_creation,
    )

    with write_tx(db, bus) as tx, judged_last(check_typed):
        milestone = get_active_milestone(tx, milestone_id)
        require_active_project(tx, str(milestone["project_id"]))
        project = get_project_by_id(tx, str(milestone["project_id"]))
        ticket = create_ticket_in_tx(
            tx,
            actor_id=actor_id,
            project=str(project["slug"]),
            title=title,
            body=body,
            body_text=body_text,
            kind=kind,
            priority=priority,
            label_ids=label_ids,
            status="backlog",
            milestone_id=milestone_id,
            held=True,
            creation_road="milestone.members",
            extra=extra,
        )
        role_asks.ask(tx, actor_id, "milestone.members", str(milestone["project_id"]))
        note_ready_at_creation(tx, actor_id, ticket, label_ids, deploy_unavailable)
        lifecycle.require_started(db, "milestones")  # last, and nothing is committed yet
        return ticket


def release_allowed(reader: Reader, actor_id: str) -> bool:
    """Only a person releases a held ticket."""
    principal = get_principal(reader, actor_id)
    return principal is not None and principal["kind"] == "user"
