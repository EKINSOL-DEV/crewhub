"""Archive (CL-21): `tickets.archived_at`, preview, archive-all, single archive, unarchive, list.

Archived means `archived_at IS NOT NULL`; `status`, `closed_at` and `status_changed_at` stay. Board,
List, counts, waiting lists and the queue's ticket half already filter on the column. Archiving
clears `waiting_on_id`, bumps the version and writes no delivery and no status change.

`archive_ticket_tx` is the one write path, so a release (later) archives its members the same way.
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, get_args

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, version_conflict
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import role_asks, table_sort
from crewhub_loops.domain.agent_access import is_human_admin
from crewhub_loops.domain.board import DONE_WINDOW_DAYS
from crewhub_loops.domain.common import (
    Reader,
    decode_cursor,
    encode_cursor,
    is_project_lead,
    load_party,
)
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.relations import releasing
from crewhub_loops.domain.subtasks import is_subtask
from crewhub_loops.domain.ticket_write import TicketChange, change_ticket
from crewhub_loops.domain.tickets import (
    TicketFilter,
    filter_clauses,
    get_ticket,
    top_position,
)
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import Entry, names
from crewhub_loops.ids import new_id
from crewhub_loops.timeutil import now_iso, to_iso, utcnow

BATCH_PREFIX = "ab_"
_MAX_SNAPSHOT = 1000


def new_batch_id() -> str:
    return new_id(BATCH_PREFIX)


def eligible_clauses(reader: Reader, alias: str = "t", *, for_release: bool = False) -> list[str]:
    """Done, unarchived, and not held back as a release's carrier ticket.

    To archive (Archive all, the single archive): only the carrier of a **draft** release is held
    back (its discussion is still open); once the release is published its carrier is an ordinary
    Done ticket. To put in a release (`for_release`): no carrier at all, in any state."""
    a = alias + "."
    clauses = [f"{a}status = 'done'", f"{a}archived_at IS NULL"]
    # CL-111: a subtask is archived with its parent (S2) and ships in no release itself
    clauses.append(f"{a}parent_id IS NULL")
    if for_release:
        clauses.append(f"{a}resolution IS NULL")  # CL-89: a rejected ticket ships in no release
    where = "" if for_release else " WHERE state = 'draft'"
    clauses.append(f"{a}id NOT IN (SELECT ticket_id FROM releases{where})")  # noqa: S608
    return clauses


def _active_project(reader: Reader, slug: str) -> sqlite3.Row:
    project = get_project(reader, slug)
    require_active_project(reader, str(project["id"]))
    return project


def window_start(now: datetime | None = None) -> str:
    return to_iso((now or utcnow()) - timedelta(days=DONE_WINDOW_DAYS))


@dataclass(frozen=True)
class Preview:
    rows: list[sqlite3.Row]
    older_ids: frozenset[str]

    @property
    def count(self) -> int:
        return len(self.rows)

    @property
    def older_count(self) -> int:
        return len(self.older_ids)


def archive_preview(
    reader: Reader, slug: str, *, now: datetime | None = None, for_release: bool = False
) -> Preview:
    """Every eligible ticket of the project, board filters ignored, oldest window included.
    `for_release`: the list a release can take (no carrier ticket of any release)."""
    project = get_project(reader, slug)
    where = " AND ".join(eligible_clauses(reader, for_release=for_release))
    rows = reader.query(
        f"SELECT t.* FROM tickets t WHERE t.project_id = ? AND {where}"  # noqa: S608
        " ORDER BY t.closed_at DESC, t.id DESC",
        (project["id"],),
    )
    start = window_start(now)
    older = frozenset(
        str(r["id"]) for r in rows if r["closed_at"] is None or r["closed_at"] < start
    )
    return Preview(rows, older)


ReleaseArchiveAction = Literal["release.draft", "release.edit", "release.delete"]
ReleaseRestoreAction = Literal["release.edit", "release.delete"]


class TutorialRemoval:
    """Journal only. One transaction, one active run and one update per ticket or subtask."""

    def __init__(self, tx: Tx, actor_id: str, run_id: str, project_id: str) -> None:
        self._identity = tx.write_identity
        self._actor_id = actor_id
        self._project_id = project_id
        self._members: set[str] = set()
        if not tx.write_journal_on:
            return
        self._members = names(
            tx, "tutorial removal", lambda: self._of(tx, actor_id, run_id, project_id), set()
        )

    @staticmethod
    def _of(tx: Tx, actor_id: str, run_id: str, project_id: str) -> set[str]:
        if not is_human_admin(tx, actor_id):
            return set()
        rows = tx.query(
            "SELECT t.id FROM tutorial_runs r"
            " JOIN projects p ON p.id = r.project_id AND p.tutorial_run_id = r.id"
            " JOIN tutorial_run_tickets rt ON rt.run_id = r.id"
            " JOIN tickets t ON t.id = rt.ticket_id AND t.project_id = p.id"
            " WHERE r.id = ? AND p.id = ? AND r.archived_at IS NULL AND t.archived_at IS NULL",
            (run_id, project_id),
        )
        return {str(row["id"]) for row in rows}

    def take(self, tx: Tx, ticket: sqlite3.Row, actor_id: str) -> bool:
        if (
            tx.write_identity is not self._identity
            or actor_id != self._actor_id
            or ticket["project_id"] != self._project_id
            or ticket["archived_at"] is not None
            or ticket["id"] not in self._members
        ):
            return False
        self._members.remove(ticket["id"])
        return True


def _restore_intent(
    tx: Tx,
    ticket_id: str,
    position: float,
    now: str,
    *,
    release_id: str | None = None,
    release_action: ReleaseRestoreAction | None = None,
) -> TicketChange | None:
    """One ticket, including each subtask in turn. Restoration sets its column position."""
    if not tx.write_journal_on:
        return None
    if release_id is None and release_action is None:
        action = "ticket.unarchive"
    elif (
        release_id
        and release_action is not None
        and release_action in get_args(ReleaseRestoreAction)
    ):
        action = release_action
    else:
        return None
    entry = Entry(
        "tickets",
        "update",
        ticket_id,
        columns=frozenset({"bookkeeping", "structure", "position"}),
        actions=(action,),
    )
    return TicketChange(
        tx.write_identity, entry, {"archived_at": None, "position": position}, now=now
    )


def archive_ticket_tx(
    tx: Tx,
    ticket: sqlite3.Row,
    actor_id: str,
    *,
    reason: str,
    batch_id: str | None = None,
    batch_size: int | None = None,
    release_id: str | None = None,
    release_action: ReleaseArchiveAction | None = None,
    tutorial_removal: TutorialRemoval | None = None,
) -> None:
    """Archive one ticket in the caller's transaction: column, history, one `ticket.archived`.

    The caller decides who may and which tickets qualify. Clears `waiting_on_id` (with history).
    `batch_size` is the whole batch, so a client with part of it can still say how big it is."""
    ticket_id = str(ticket["id"])
    now = now_iso()
    # Release and tutorial operations share this helper but have their own authority.
    fields = {"archived_at": now, "waiting_on_id": None}
    clears_wait = ticket["waiting_on_id"] is not None
    intent = None
    if tx.write_journal_on:
        groups = {"structure", "bookkeeping"}
        if clears_wait:
            groups.add("wait")  # also covers migration 046 clearing the asker
        columns = frozenset(groups)
        if reason == "tutorial_removed" or tutorial_removal is not None:
            # A reason alone proves nothing. Only the active run can identify its own rows.
            if (
                reason == "tutorial_removed"
                and release_id is None
                and release_action is None
                and isinstance(tutorial_removal, TutorialRemoval)
                and tutorial_removal.take(tx, ticket, actor_id)
            ):
                entry = Entry(
                    "tickets", "update", ticket_id, columns=columns, value=str(ticket["status"])
                )
                intent = TicketChange(tx.write_identity, entry, fields, now=now, own_state=True)
        else:
            actions: tuple[str, ...] = ()
            if release_id and release_action is not None:
                if (
                    reason == "release" and release_action in ("release.draft", "release.edit")
                ) or (reason == "release_deleted" and release_action == "release.delete"):
                    actions = (release_action,)
            elif (
                release_id is None
                and release_action is None
                and reason in ("single", "archive_all")
            ):
                actions = ("ticket.archive",)
            if actions:
                entry = Entry("tickets", "update", ticket_id, columns=columns, actions=actions)
                intent = TicketChange(tx.write_identity, entry, fields, now=now)
    with releasing(tx, ticket, actor_id):  # an archived blocker counts as Done (T64)
        change_ticket(tx, ticket_id, fields, now=now, intent=intent)
    if clears_wait:
        tx.add_history(ticket_id, actor_id, "waiting_on", ticket["waiting_on_id"], None)
    tx.add_history(ticket_id, actor_id, "archived", False, True)
    tx.emit(
        "ticket.archived",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={
            "batchId": batch_id,
            "batchSize": batch_size,
            "releaseId": release_id,
            "reason": reason,
        },
    )
    if not is_subtask(ticket):  # CL-111: a parent takes its subtasks with it, in the same batch
        for child in tx.query(
            "SELECT * FROM tickets WHERE parent_id = ? AND archived_at IS NULL ORDER BY sub_number",
            (ticket_id,),
        ):
            archive_ticket_tx(
                tx,
                child,
                actor_id,
                reason=reason,
                batch_id=batch_id,
                batch_size=batch_size,
                release_id=release_id,
                release_action=release_action,
                tutorial_removal=tutorial_removal,
            )


def archive_done(
    db: Database,
    bus: Bus | None,
    slug: str,
    *,
    actor_id: str,
    snapshot: Sequence[tuple[str, int]],
) -> tuple[int, str]:
    """Archive exactly the confirmed `(ticket id, version)` snapshot; `(count, batchId)`.

    One `BEGIN IMMEDIATE` checks every id (same project, Done, unarchived, not a carrier, same
    version). Any mismatch is 409 `snapshot_stale` naming the changed ids, and nothing is written:
    this catches an equal-count swap (one leaves Done while another enters)."""
    if not 1 <= len(snapshot) <= _MAX_SNAPSHOT or len({i for i, _ in snapshot}) != len(snapshot):
        raise ApiError("validation_error", "Send 1-1000 distinct tickets", {"field": "tickets"})
    with write_tx(db, bus) as tx:
        project = _active_project(tx, slug)
        eligible = {
            str(r["id"]): r
            for r in tx.query(
                f"SELECT t.* FROM tickets t WHERE t.project_id = ?"  # noqa: S608
                f" AND {' AND '.join(eligible_clauses(tx))}",
                (project["id"],),
            )
        }
        changed = [
            tid
            for tid, version in snapshot
            if tid not in eligible or int(eligible[tid]["version"]) != version
        ]
        if changed:
            current = archive_preview(tx, slug)
            raise ApiError(
                "snapshot_stale",
                "The done tickets changed since you looked",
                {"changed": changed, "count": current.count, "olderCount": current.older_count},
            )
        role_asks.ask(tx, actor_id, "ticket.archive", str(project["id"]))
        batch_id = new_batch_id()
        for tid, _ in snapshot:
            archive_ticket_tx(
                tx,
                eligible[tid],
                actor_id,
                reason="archive_all",
                batch_id=batch_id,
                batch_size=len(snapshot),
            )
    return len(snapshot), batch_id


def archive_one(
    db: Database, bus: Bus | None, ref: str, *, actor_id: str, version: int
) -> sqlite3.Row:
    """Archive a single Done ticket. 409 `conflict` when it is not Done, already archived or a
    release carrier; 409 `version_conflict` for a stale version."""
    with write_tx(db, bus) as tx:
        ticket = get_ticket(tx, ref)
        require_active_project(tx, str(ticket["project_id"]))
        if int(ticket["version"]) != version:
            raise version_conflict(int(ticket["version"]))
        eligible = tx.query_one(
            f"SELECT 1 FROM tickets t WHERE t.id = ? AND {' AND '.join(eligible_clauses(tx))}",  # noqa: S608
            (ticket["id"],),
        )
        if eligible is None:
            raise ApiError("conflict", "Only a Done ticket that is not archived can be archived")
        role_asks.ask(tx, actor_id, "ticket.archive", str(ticket["project_id"]))
        archive_ticket_tx(tx, ticket, actor_id, reason="single")
        return get_ticket(tx, str(ticket["id"]))


def unarchive(
    db: Database, bus: Bus | None, ref: str, *, actor_id: str, version: int
) -> sqlite3.Row:
    """Back to the top of its column (Done), `closed_at` kept. A person may; an agent only as the
    lead of the ticket's project (403 otherwise)."""
    with write_tx(db, bus) as tx:
        ticket = get_ticket(tx, ref)
        require_active_project(tx, str(ticket["project_id"]))
        actor = load_party(tx, actor_id)
        if actor is None or not (actor.kind == "user" or is_project_lead(tx, ticket, actor_id)):
            raise ApiError("forbidden", "Only a person or the project lead can unarchive")
        if int(ticket["version"]) != version:
            raise version_conflict(int(ticket["version"]))
        if ticket["archived_at"] is None:
            raise ApiError("conflict", "This ticket is not archived")
        if is_subtask(ticket):  # CL-111: a subtask comes back with its parent, not before it
            parent = tx.query_one(
                "SELECT key, archived_at FROM tickets WHERE id = ?", (ticket["parent_id"],)
            )
            if parent is not None and parent["archived_at"] is not None:
                raise ApiError(
                    "parent_closed",
                    f"{parent['key']} is archived: unarchive it first",
                    {"parentKey": parent["key"]},
                )
        role_asks.ask(tx, actor_id, "ticket.unarchive", str(ticket["project_id"]))
        ticket_id = str(ticket["id"])
        _detach_from_draft(tx, ticket_id, actor_id)
        now = now_iso()
        position = top_position(tx, str(ticket["project_id"]), str(ticket["status"]))
        intent = _restore_intent(tx, ticket_id, position, now)
        change_ticket(
            tx, ticket_id, {"archived_at": None, "position": position}, now=now, intent=intent
        )
        tx.add_history(ticket_id, actor_id, "archived", True, False)
        tx.emit(
            "ticket.unarchived",
            actor_id=actor_id,
            ticket_id=ticket_id,
            payload={"batchId": None, "releaseId": None},
        )
        restore_subtasks(
            tx, ticket, actor_id, now
        )  # CL-111: its archived subtasks come back with it
        return get_ticket(tx, ticket_id)


def restore_subtasks(
    tx: Tx,
    parent: sqlite3.Row,
    actor_id: str,
    now: str,
    *,
    release_id: str | None = None,
    release_action: ReleaseRestoreAction | None = None,
) -> None:
    """A parent that comes back from the archive (a person's unarchive, a release member removed or
    its draft deleted: every restore route) brings its archived subtasks with it, in the same
    transaction (CL-111; the cascade of `archive_ticket_tx`, the other way)."""
    if is_subtask(parent):
        return
    parent_id = str(parent["id"])
    for child in tx.query(
        "SELECT * FROM tickets WHERE parent_id = ? AND archived_at IS NOT NULL ORDER BY sub_number",
        (parent_id,),
    ):
        child_id = str(child["id"])
        position = top_position(tx, str(child["project_id"]), str(child["status"]), parent_id)
        intent = _restore_intent(
            tx, child_id, position, now, release_id=release_id, release_action=release_action
        )
        change_ticket(
            tx, child_id, {"archived_at": None, "position": position}, now=now, intent=intent
        )
        tx.add_history(child_id, actor_id, "archived", True, False)
        tx.emit(
            "ticket.unarchived",
            actor_id=actor_id,
            ticket_id=child_id,
            payload={"batchId": None, "releaseId": release_id},
        )


def _detach_from_draft(tx: Tx, ticket_id: str, actor_id: str) -> None:
    """A member of a draft release that is unarchived leaves the draft (`release.updated`), unless
    the draft is tagged: 409 `release_frozen`. A published release's member keeps its membership."""
    row = tx.query_one(
        "SELECT r.id, r.number, r.version, r.ticket_id, r.revision, r.tagged_at"
        " FROM release_tickets rt JOIN releases r ON r.id = rt.release_id"
        " WHERE rt.ticket_id = ? AND r.state = 'draft' AND r.deleted_at IS NULL",
        (ticket_id,),
    )
    if row is None:
        return
    if row["tagged_at"] is not None:
        raise ApiError("release_frozen", "The release is tagged, so its tickets are locked")
    tx.execute("DELETE FROM release_tickets WHERE ticket_id = ?", (ticket_id,))
    revision = int(row["revision"]) + 1
    tx.execute(
        "UPDATE releases SET revision = ?, updated_at = ? WHERE id = ?",
        (revision, now_iso(), row["id"]),
    )
    label = row["version"] or f"#{row['number']}"
    tx.add_history(ticket_id, actor_id, "release", {"id": row["id"], "label": label}, None)
    tx.emit(
        "release.updated",
        actor_id=actor_id,
        ticket_id=str(row["ticket_id"]),
        payload={"releaseId": row["id"], "revision": revision, "changed": ["tickets"]},
    )


_ARCHIVE_SORT = {
    "key": "t.number",
    "title": "lower(t.title)",
    "kind": "t.kind",
    "closed": "COALESCE(t.closed_at, '9999')",
    "archived": "t.archived_at",
    "release": (
        "COALESCE((SELECT r.number FROM release_tickets rt JOIN releases r ON r.id = rt.release_id"  # noqa: S608
        f" WHERE rt.ticket_id = t.id), {table_sort.LAST_NUMBER})"
    ),
}


def list_archive(
    reader: Reader,
    slug: str,
    flt: TicketFilter,
    *,
    release: str | None = None,
    archived_since: datetime | None = None,
    limit: int = 50,
    cursor: str | None = None,
    sort: table_sort.Sort | None = None,
) -> tuple[list[sqlite3.Row], str | None]:
    """The project's archived tickets, `archived_at DESC, id DESC`; no Done window.

    `release` is `rl_…` (members of that release) or `none` (in no release). `sort` (CL-277):
    a column from the fixed `_ARCHIVE_SORT`, ties by id; the cursor then belongs to that sort."""
    project = get_project(reader, slug)
    flt.project_id = str(project["id"])
    flt.archived_only = True
    params: list[object] = []
    clauses = filter_clauses(flt, params)
    if release is not None:
        if release == "none":
            clauses.append("t.id NOT IN (SELECT ticket_id FROM release_tickets)")
        else:
            clauses.append("t.id IN (SELECT ticket_id FROM release_tickets WHERE release_id = ?)")
            params.append(release)
    if archived_since is not None:
        clauses.append("t.archived_at >= ?")
        params.append(to_iso(archived_since))
    if sort is not None:
        expr = table_sort.expression(sort, _ARCHIVE_SORT)
        keyset = table_sort.keyset_clause(sort, expr, "t.id", cursor, params)
        if keyset is not None:
            clauses.append(keyset)
        rows = reader.query(
            f"SELECT t.*, {expr} AS sort_value FROM tickets t WHERE {' AND '.join(clauses)}"  # noqa: S608
            f"{table_sort.order_by(sort, expr, 't.id')} LIMIT ?",
            (*params, limit + 1),
        )
        page = rows[:limit]
        if len(rows) <= limit:
            return page, None
        return page, table_sort.next_cursor(sort, page[-1]["sort_value"], page[-1]["id"])
    after = decode_cursor(cursor, 2)
    if after is not None:
        clauses.append("(t.archived_at < ? OR (t.archived_at = ? AND t.id < ?))")
        params += [after[0], after[0], after[1]]
    rows = reader.query(
        f"SELECT t.* FROM tickets t WHERE {' AND '.join(clauses)}"  # noqa: S608
        " ORDER BY t.archived_at DESC, t.id DESC LIMIT ?",
        (*params, limit + 1),
    )
    page = rows[:limit]
    more = len(rows) > limit
    return page, encode_cursor([page[-1]["archived_at"], page[-1]["id"]]) if more else None
