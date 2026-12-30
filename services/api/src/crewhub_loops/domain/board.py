"""Board: columns, ordering and moves (PLAN §6).

Order is `position REAL` per (project, status) with gaps of 1024. A move puts the ticket below
`afterId` (midpoint to the next ticket, or +1024 at the end), `null` = top of the column. When the
gap to the next ticket is under 1e-6 the target column is renumbered in the same transaction.
"""

import sqlite3
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime, timedelta
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, version_conflict
from crewhub_loops.auth.permission_transitions import actions_for_move, what_it_does
from crewhub_loops.contracts.common import STATUSES
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import plugin_status, role_asks, status_rules, waits
from crewhub_loops.domain.common import (
    Reader,
    auto_assign_lead,
    create_deliveries,
    load_party,
    require_assignable,
    require_human_party_in_tutorial,
    require_open_work_not_alias,
    require_party,
)
from crewhub_loops.domain.features import DEPLOY, feature_enabled
from crewhub_loops.domain.labels import (
    AWAITING_DEPLOY_NAME,
    ReadyRemoval,
    clear_awaiting_deploy,
)
from crewhub_loops.domain.move_resolution import (  # the move's resolution rule (a leaf)
    KEEP_RESOLUTION,
    resolution_after_move,
)
from crewhub_loops.domain.move_resolution import check_resolution as _check_resolution
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.ready_for_deploy import COLUMN as READY_COLUMN
from crewhub_loops.domain.ready_for_deploy import ready_ids
from crewhub_loops.domain.relations import releasing
from crewhub_loops.domain.routing import route_planned
from crewhub_loops.domain.subtasks import (
    is_subtask,
    note_change,
    note_subtasks_in_review,
    require_parent_open,
    require_room_to_reopen,
    require_subtasks_closed,
)
from crewhub_loops.domain.ticket_write import Assignment
from crewhub_loops.domain.tickets import (
    POSITION_GAP,
    TicketFilter,
    filter_clauses,
    get_ticket,
    require_active,
    require_human_for_done,
    top_position,
)
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import Entry, authorize, note_unsupported
from crewhub_loops.timeutil import now_iso, utcnow

MIN_GAP = 1e-6
DONE_WINDOW_DAYS = 30


def _anchor(tx: Tx, ticket: sqlite3.Row, status: str, after_id: str) -> sqlite3.Row:
    """The anchor must be another ticket of the same project sitting in the target column."""
    anchor = tx.query_one("SELECT * FROM tickets WHERE id = ?", (after_id,))
    if (
        anchor is None
        or anchor["id"] == ticket["id"]
        or anchor["project_id"] != ticket["project_id"]
        or anchor["parent_id"]
        != ticket["parent_id"]  # a subtask is ordered among its parent's subtasks
        or anchor["status"] != status
        or anchor["archived_at"] is not None
    ):
        raise ApiError("bad_anchor", "afterId is not another ticket in the target column")
    return anchor


def _renumber(
    tx: Tx,
    project_id: str,
    status: str,
    ticket_id: str,
    anchor_id: str,
    parent_id: str | None = None,
    scope_for: Callable[[list[str]], AbstractContextManager[None]] | None = None,
) -> float:
    """Renumber the column (versions untouched) with `ticket_id` right after `anchor_id`."""
    ids = [
        str(r["id"])
        for r in tx.query(
            "SELECT id FROM tickets WHERE project_id = ? AND status = ? AND id != ?"
            " AND archived_at IS NULL AND parent_id IS ? ORDER BY position, id",
            (project_id, status, ticket_id, parent_id),
        )
    ]
    ids.insert(ids.index(anchor_id) + 1, ticket_id)
    with scope_for(ids) if scope_for is not None else nullcontext():
        for index, tid in enumerate(ids, start=1):
            tx.execute("UPDATE tickets SET position = ? WHERE id = ?", (index * POSITION_GAP, tid))
    return len(ids) and (ids.index(ticket_id) + 1) * POSITION_GAP


KEEP_WAIT = "__keep__"  # a move that says nothing about the wait leaves it (CL-139)


def move_ticket(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    version: int,
    status: str,
    after_id: str | None,
    resolution: str | None = KEEP_RESOLUTION,
    reason: str | None = None,
    waiting_on_id: str | None = KEEP_WAIT,
    word: str | None = plugin_status.KEEP,
) -> sqlite3.Row:
    """Move to `status` below `after_id` (`None` = top). 409 stale version, 400 `bad_anchor`.

    `waiting_on_id` (CL-139, `crewhub ticket done`) changes the wait in the SAME transaction under
    the same rules as `PATCH` (`waits.check_agent_wait_change`): a refused wait changes nothing, the
    ticket does not move. `None` clears it; left out (`KEEP_WAIT`) it stays. Not with Done.

    A move into Done is a person's (403 `human_only_done`), an archived ticket does not move
    (409 `ticket_archived`). Into Done sets `closed_at`, out of Done clears it; a status change
    writes history. `resolution="rejected"` (CL-89, only with Done) closes it as won't do: the
    reason is required, and a move out of Done clears both. `resolution=None` on a ticket that is
    already Done makes it a plain Done; left out (`KEEP_RESOLUTION`) a reorder keeps it.

    `word` (CL-854) lays a plugin's word on `status`, `None` takes it off (`plugin_status`). On the
    status the ticket has, without `after_id`, it keeps its place.
    """
    if status not in STATUSES:
        raise ApiError("validation_error", "Unknown status")
    reason = _check_resolution(status, resolution, reason)
    with write_tx(db, bus) as tx:
        record = False
        if waiting_on_id != KEEP_WAIT:
            if status == "done":
                raise ApiError(
                    "validation_error", "A Done ticket waits on nobody", {"field": "waitingOnId"}
                )
            before = get_ticket(tx, ref)
            require_assignable(tx, waiting_on_id, "waitingOnId")
            require_human_party_in_tutorial(
                tx,
                tx.query_one("SELECT * FROM projects WHERE id = ?", (before["project_id"],)),  # type: ignore[arg-type]
                waiting_on_id,
                "waitingOnId",
            )
            if before["waiting_on_id"] != waiting_on_id:
                on = ("ticket", str(before["id"]))
                role_asks.ask(tx, actor_id, "ticket.set_wait", str(before["project_id"]), on=on)
                record = waits.check_agent_wait_change(tx, actor_id, before, waiting_on_id)
        stood = get_ticket(tx, ref)
        words = plugin_status.words_of(db)
        speaks = word != plugin_status.KEEP
        had = plugin_status.current(tx, words, str(stood["id"])) if speaks else None
        stays = speaks and after_id is None and stood["status"] == status
        ticket, _ = move_ticket_in_tx(
            tx,
            ref,
            actor_id=actor_id,
            version=version,
            status=status,
            after_id=after_id,
            resolution=resolution,
            reason=reason,
            place=float(stood["position"]) if stays else None,
            word_only=stays,
        )
        closing = ("resolution", "resolution_reason")
        word_only = stays and all(stood[c] == ticket[c] for c in closing)
        if word_only:  # nothing moves and the place stays: no question about the order
            plugin_status.require_change(tx, actor_id, stood)
        else:
            status_rules.require_move(tx, actor_id, stood, ticket)
        if speaks:
            before_it = (stood, had)
            plugin_status.follow_move(tx, words, actor_id, before_it, ticket, word, asked=word_only)
        if waiting_on_id != KEEP_WAIT:
            ticket = waits.set_wait(tx, ticket, actor_id, waiting_on_id, record, explicit_move=True)
        return ticket


def move_ticket_in_tx(
    tx: Tx,
    ref: str,
    *,
    actor_id: str,
    version: int,
    status: str,
    after_id: str | None,
    route: bool = True,
    extra: Mapping[str, Any] | None = None,
    resolution: str | None = KEEP_RESOLUTION,
    reason: str | None = None,
    place: float | None = None,
    word_only: bool = False,
) -> tuple[sqlite3.Row, int]:
    """`move_ticket` inside the caller's transaction: the moved ticket and the seq of its
    `ticket.moved` event.

    `route=False` writes no deliveries (the caller adds its own, e.g. a milestone hand-off) and
    `extra` joins the event's payload (`code`, ids). Rows, history and the event are those of
    `move_ticket`; a caller that raises rolls all of them back with its own writes.

    `place` is the position itself, for a caller that moves many tickets in one write and chose
    free places for all of them first: `after_id` is then not looked at and nothing is renumbered.
    `word_only`: the ticket keeps status and place for a plugin's word; when its resolution stays
    too, the write is journalled under the right on the fields, not as a change of the order.
    """
    require_human_for_done(tx, actor_id, status)
    ticket = get_ticket(tx, ref)
    _require_human_for_rejection(tx, actor_id, ticket, status, resolution)
    require_active_project(tx, str(ticket["project_id"]))
    require_active(ticket)
    if int(ticket["version"]) != version:
        raise version_conflict(int(ticket["version"]))
    if status != "done":
        require_open_work_not_alias(tx, ticket)  # a reopen: an alias assignee is refused
    if ticket["held_at"] is not None and status != "backlog":
        # a prepared ticket is released by a person, or handed off: it never starts by a drag
        raise ApiError("ticket_held", "This ticket is prepared: release it first")
    ticket_id, project_id = str(ticket["id"]), str(ticket["project_id"])
    parent_id = ticket["parent_id"]
    if status == "done" and ticket["status"] != "done":
        # CL-111: a ticket is Done once every subtask is closed (Done or rejected) ...
        require_subtasks_closed(tx, ticket)
    if status != "done" and ticket["status"] == "done":
        require_parent_open(tx, ticket)  # ... and a closed subtask of a closed parent stays closed
        require_room_to_reopen(tx, ticket)  # a reopened subtask is open work: the limit holds
    renumbered = False
    renumber_after: str | None = None
    if place is not None:
        position = place
    elif after_id is None:
        position = top_position(tx, project_id, status, parent_id)
        # the ticket itself may be the current top: it then stays where it is
        if ticket["status"] == status:
            lo = tx.query_one(
                "SELECT min(position) AS lo FROM tickets WHERE project_id = ? AND status = ?"
                " AND id != ? AND archived_at IS NULL AND parent_id IS ?",
                (project_id, status, ticket_id, parent_id),
            )
            position = 0.0 if lo is None or lo["lo"] is None else float(lo["lo"]) - POSITION_GAP
    else:
        anchor = _anchor(tx, ticket, status, after_id)
        nxt = tx.query_one(
            "SELECT min(position) AS p FROM tickets WHERE project_id = ? AND status = ?"
            " AND id != ? AND position > ? AND archived_at IS NULL AND parent_id IS ?",
            (project_id, status, ticket_id, anchor["position"], parent_id),
        )
        if nxt is None or nxt["p"] is None:
            position = float(anchor["position"]) + POSITION_GAP
        elif float(nxt["p"]) - float(anchor["position"]) < MIN_GAP:
            renumber_after = str(anchor["id"])  # done below, once the stored resolution is known
            position = 0.0
            renumbered = True
        else:
            position = (float(anchor["position"]) + float(nxt["p"])) / 2

    if resolution == "rejected" and tx.query_one(
        "SELECT 1 FROM releases WHERE ticket_id = ?", (ticket_id,)
    ):
        # a release's carrier is its discussion thread: a publish moves it to Review, never won't-do
        raise ApiError("carrier_ticket", "A release's carrier ticket cannot be rejected")
    now = now_iso()
    changed = ticket["status"] != status
    resolution, reason = resolution_after_move(
        str(ticket["status"]),
        (ticket["resolution"], ticket["resolution_reason"]),
        status,
        (resolution, reason),
    )
    if renumber_after is not None:  # the column's tickets get new positions: its own scope
        position = _renumber(
            tx,
            project_id,
            status,
            ticket_id,
            renumber_after,
            parent_id,
            lambda ids: _renumber_scope(tx, ticket, status, (resolution, reason), ids),
        )
    # a person's move to Done is their "it's OK": the wait on them goes (CL-28)
    clears_wait = changed and status == "done" and ticket["waiting_on_id"] is not None
    result = (resolution, reason)
    actions = _move_actions(ticket, status, result) if tx.write_journal_on else ()
    if actions == ("ticket.reorder",) and word_only:
        actions = ("ticket.set_fields",)
    removal = None
    if tx.write_journal_on and changed and ticket["status"] == "in_progress":
        stored = (ticket["resolution"], ticket["resolution_reason"])
        effect = what_it_does("in_progress", stored, status, result)
        removal = ReadyRemoval(ticket_id, f"move:in_progress>{status}:{effect}", actions)
    with _move_scope(tx, ticket, status, result, actions=actions):
        with releasing(tx, ticket, actor_id):  # reaching Review frees what it blocked (T64)
            seq = _apply_move(
                tx,
                ticket,
                actor_id,
                status,
                position,
                now,
                changed,
                clears_wait,
                renumbered,
                route=route,
                extra=extra,
                resolution=result,
                removal=removal,
            )
    from crewhub_loops.domain import intake_notices  # noqa: PLC0415 - import cycle

    intake_notices.turned(tx, ticket, resolution, actor_id)
    if changed:  # a reorder inside a column does not claim the ticket
        # A successful lead claim uses the same checked move and no second version bump.
        assignment = Assignment(
            tx.write_identity, ticket_id, actor_id, actor_id, actions, bump=False, status=status
        )
        claimed = auto_assign_lead(tx, ticket, actor_id, bump_version=False, assignment=assignment)
        if claimed and is_subtask(ticket):
            note_change(  # the claim is an assignment: the parent hears of it too
                tx,
                actor_id,
                str(ticket["parent_id"]),
                str(ticket["key"]),
                "assigned",
                None,
                actor_id,
            )
    return get_ticket(tx, ticket_id), seq


def _move_actions(
    ticket: sqlite3.Row, status: str, result: tuple[str | None, str | None]
) -> tuple[str, ...]:
    """What S1's table says the move needs. A move the table has no row for gets NO action, so its
    writes are counted uncovered (and said once): it is never covered by an empty list."""
    old = str(ticket["status"])
    try:
        return actions_for_move(
            old, status, (ticket["resolution"], ticket["resolution_reason"]), result
        )
    except (KeyError, ValueError):
        note_unsupported(f"{old}->{status}")
        return ()


def _move_scope(
    tx: Tx,
    ticket: sqlite3.Row,
    status: str,
    result: tuple[str | None, str | None],
    *,
    actions: tuple[str, ...] = (),
) -> AbstractContextManager[None]:
    """Only the ticket update and its triggers. Leaving In progress clears Ready in a separate
    scope with the same checked actions. An old schema may lack the journal-only columns."""
    if not tx.write_journal_on:
        return nullcontext()
    tid, old = str(ticket["id"]), str(ticket["status"])
    groups = {"bookkeeping", "position"}
    changed = old != status
    # A reorder normally keeps the resolution and closing time. _closed_at also fills a
    # missing time on a Done ticket and clears a stale one on an open ticket.
    fixes_time = not ticket["closed_at"] if status == "done" else ticket["closed_at"] is not None
    if changed or result != (ticket["resolution"], ticket["resolution_reason"]) or fixes_time:
        groups.add("move")
    if changed and status == "done" and ticket["waiting_on_id"] is not None:
        groups.add("wait")  # includes the trigger clearing the asker, never an explicit wait
    if changed and ticket["parked_until"] is not None:
        groups.add("park")
    entry = Entry(
        "tickets", "update", tid, columns=frozenset(groups), value=status, actions=actions
    )
    return authorize(tx, actions, (entry,))


def _renumber_scope(
    tx: Tx,
    ticket: sqlite3.Row,
    status: str,
    result: tuple[str | None, str | None],
    ids: list[str],
) -> AbstractContextManager[None]:
    """The renumbering of a column: the `position` column of exactly the tickets renumbered."""
    if not tx.write_journal_on:
        return nullcontext()
    actions = _move_actions(ticket, status, result)
    entries = tuple(
        Entry("tickets", "update", i, columns=frozenset({"position"}), actions=actions) for i in ids
    )
    return authorize(tx, actions, entries)


def _apply_move(
    tx: Tx,
    ticket: sqlite3.Row,
    actor_id: str,
    status: str,
    position: float,
    now: str,
    changed: bool,
    clears_wait: bool,
    renumbered: bool,
    *,
    route: bool = True,
    extra: Mapping[str, Any] | None = None,
    resolution: tuple[str | None, str | None] = (None, None),
    removal: ReadyRemoval | None = None,
) -> int:
    """The writes of a move: the row, the label clearing, history, the event and its deliveries
    (none with `route=False`). Returns the seq of the `ticket.moved` event."""
    ticket_id, project_id = str(ticket["id"]), str(ticket["project_id"])
    tx.execute(
        "UPDATE tickets SET status = ?, position = ?, version = version + 1, updated_at = ?,"
        " status_changed_at = ?, closed_at = ?, waiting_on_id = CASE WHEN ? THEN NULL"
        " ELSE waiting_on_id END, resolution = ?, resolution_reason = ? WHERE id = ?",
        (
            status,
            position,
            now,
            now if changed else ticket["status_changed_at"],
            _closed_at(ticket, status, now),
            clears_wait,
            resolution[0],
            resolution[1],
            ticket_id,
        ),
    )
    # leaving In progress ends "awaiting deploy": the label goes, with a history row
    cleared = (
        clear_awaiting_deploy(tx, ticket_id, actor_id, removal=removal)
        if changed and ticket["status"] == "in_progress"
        else False
    )
    if changed:
        tx.add_history(ticket_id, actor_id, "status", ticket["status"], status)
    if changed and is_subtask(ticket):  # the parent hears of it (counts, one event)
        note_change(
            tx,
            actor_id,
            str(ticket["parent_id"]),
            str(ticket["key"]),
            "moved",
            ticket["status"],
            status,
        )
        if status == "review":
            note_subtasks_in_review(tx, actor_id, str(ticket["parent_id"]))
    if resolution != (ticket["resolution"], ticket["resolution_reason"]):
        tx.add_history(
            ticket_id,
            actor_id,
            "resolution",
            _resolution_value(ticket["resolution"], ticket["resolution_reason"]),
            _resolution_value(*resolution),
        )
    if clears_wait:
        tx.add_history(ticket_id, actor_id, "waiting_on", ticket["waiting_on_id"], None)
    seq = tx.emit(
        "ticket.moved",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={
            "from": ticket["status"],
            "to": status,
            "position": position,
            **({"renumbered": True} if renumbered else {}),
            **({"waitingOnCleared": True} if clears_wait else {}),
            # only when this move sets or clears it: a reorder is not a new rejection
            **(
                {"resolution": resolution[0], "resolutionReason": resolution[1]}
                if resolution[0]
                and resolution != (ticket["resolution"], ticket["resolution_reason"])
                else {}
            ),
            **({"resolutionCleared": True} if ticket["resolution"] and not resolution[0] else {}),
            **({"labelsCleared": [AWAITING_DEPLOY_NAME]} if cleared else {}),
            **(extra or {}),
        },
    )
    if route and changed and ticket["archived_at"] is None:
        project = tx.query_one("SELECT lead_id FROM projects WHERE id = ?", (project_id,))
        routes = route_planned(
            actor=require_party(tx, actor_id),
            from_status=str(ticket["status"]),
            to_status=status,
            assignee=load_party(tx, ticket["assignee_id"]),
            lead=load_party(tx, None if project is None else str(project["lead_id"])),
        )
        create_deliveries(tx, seq, ticket_id, routes)
    return seq


def _require_human_for_rejection(
    tx: Tx, actor_id: str, ticket: sqlite3.Row, status: str, resolution: str | None
) -> None:
    """Taking a rejection back is a person's act too: an agent may not move a rejected ticket
    out of Done (or make it plain Done); a reorder inside Done that keeps it is fine."""
    if ticket["resolution"] is None:
        return
    keeps = status == "done" and resolution == KEEP_RESOLUTION
    actor = load_party(tx, actor_id)
    if not keeps and actor is not None and actor.kind == "agent":
        raise ApiError("human_only_done", "Only a person can take back a rejection")


def _resolution_value(resolution: str | None, reason: str | None) -> dict[str, str] | None:
    return None if resolution is None else {"resolution": resolution, "reason": str(reason)}


def _closed_at(ticket: sqlite3.Row, status: str, now: str) -> str | None:
    if status != "done":
        return None
    return str(ticket["closed_at"]) if ticket["closed_at"] else now


def board_columns(
    reader: Reader, project_slug: str, flt: TicketFilter, *, now: datetime | None = None
) -> list[tuple[str, list[sqlite3.Row]]]:
    """All five columns in order; Done shows `closedSince` (default: the last 30 days). With the
    `deploy` feature on, a sixth, virtual column `ready_for_deploy` follows In progress (CL-128):
    the In progress tickets that carry the `awaiting-deploy` label are in it and no longer in In
    progress."""
    project = get_project(reader, project_slug)
    deploy_on = feature_enabled(reader, str(project["id"]), DEPLOY)
    moment = now or utcnow()
    columns: list[tuple[str, list[sqlite3.Row]]] = []
    for status in STATUSES:
        column_filter = TicketFilter(**{**flt.__dict__, "project_id": str(project["id"])})
        column_filter.status = [status]
        if status != "done":
            column_filter.closed_since = None  # `closedSince` is a Done-column window only
        elif column_filter.closed_since is None:
            column_filter.closed_since = moment - timedelta(days=DONE_WINDOW_DAYS)
        params: list[object] = []
        clauses = filter_clauses(column_filter, params)
        rows = reader.query(
            f"SELECT t.* FROM tickets t WHERE {' AND '.join(clauses)}"  # noqa: S608
            " ORDER BY t.position, t.id",
            tuple(params),
        )
        if status == "in_progress" and deploy_on:
            ready = ready_ids(reader, [str(r["id"]) for r in rows])
            columns.append((status, [r for r in rows if str(r["id"]) not in ready]))
            columns.append((READY_COLUMN, [r for r in rows if str(r["id"]) in ready]))
            continue
        columns.append((status, rows))
    return columns
