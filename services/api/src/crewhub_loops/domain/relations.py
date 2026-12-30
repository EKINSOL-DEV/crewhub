"""Ticket relations (CL-44 T64): A *blocks* B, B is *blocked by* A, until A reaches Review.

`ticket_relations` holds the pair and its release condition (`until`: only `until_review` today).
"Blocked" is derived, never stored: B is blocked while any blocker is not yet in Review or Done
(an archived blocker counts as Done). Same or cross project is allowed: a lead waits on another
team's ticket just as well. No self relation (400), no duplicate (409 `relation_exists`), no
cycle (409 `relation_cycle`), no archived project on either side (409 `project_archived`). Every
change writes a `relation` history row on both tickets and a `ticket.updated` event on each.

Agents may add relations (they show as Blocked in the UI and the CLI), but only a relation a
PERSON created, or a lead agent that is not the blocked ticket's assignee (CL-159; in Planned too
since CL-766), takes a ticket out of the watchdog's watch (the watchdog keeps its own text of the
rule, `watchdog._BLOCKED_ENDORSED`): an agent cannot silence its own watchdog by adding a blocker
(the second reviewer, T64 review).

The moment a ticket stops being blocked, its assignee (an enabled agent) or its project lead
gets ONE `unblocked` delivery. Every path that can release a blocker (a board move, a release
publish, an archive, a relation removal) wraps its change in `releasing(tx, blocker, actor)`:
the context manager snapshots which dependents are blocked before, and settles the ones that are
free after. Nothing else creates that delivery."""

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import external_limits, role_asks
from crewhub_loops.domain.common import NOT_DELIVERED, Reader, create_deliveries, load_party
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.routing import Route
from crewhub_loops.domain.ticket_write import TicketChange, change_ticket
from crewhub_loops.domain.tickets import get_ticket, require_active
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import Entry
from crewhub_loops.timeutil import now_iso

UNTIL_REVIEW = "until_review"
RELEASED_STATUSES = ("review", "done")

# A blocker still blocks until `NOT_DELIVERED` is false (domain/common.py).
# `{ticket}` is filled with a column name by the callers, never with user input.
BLOCKED_EXISTS = (
    "EXISTS (SELECT 1 FROM ticket_relations r JOIN tickets b ON b.id = r.blocker_id"  # noqa: S608
    f" WHERE r.blocked_id = {{ticket}} AND {NOT_DELIVERED})"
)


@dataclass(frozen=True)
class Related:
    """One side of a relation as the API shows it: the other ticket and whether the relation is
    in force (its blocker is not yet in Review/Done)."""

    id: str
    key: str
    title: str
    status: str
    active: bool
    rejected: bool = False


def _released(row: sqlite3.Row) -> bool:
    if row["resolution"] is not None:
        return False  # rejected: never delivered, never releases (CL-89)
    return row["status"] in RELEASED_STATUSES or row["archived_at"] is not None


def blocked_ids(reader: Reader, ticket_ids: Iterable[str]) -> set[str]:
    """The ids among `ticket_ids` that are blocked right now."""
    ids = list(ticket_ids)
    if not ids:
        return set()
    marks = ", ".join("?" for _ in ids)
    return {
        str(r["id"])
        for r in reader.query(
            f"SELECT t.id FROM tickets t WHERE t.id IN ({marks})"  # noqa: S608
            f" AND {BLOCKED_EXISTS.format(ticket='t.id')}",
            tuple(ids),
        )
    }


def is_blocked(reader: Reader, ticket_id: str) -> bool:
    return ticket_id in blocked_ids(reader, [ticket_id])


def blockers_of(reader: Reader, ticket_id: str) -> list[Related]:
    """`blockedBy`: the tickets that block `ticket_id`, oldest relation first."""
    return [
        Related(
            str(r["id"]),
            str(r["key"]),
            str(r["title"]),
            str(r["status"]),
            not _released(r),
            r["resolution"] is not None,
        )
        for r in reader.query(
            "SELECT b.id, b.key, b.title, b.status, b.archived_at, b.resolution"
            " FROM ticket_relations r"
            " JOIN tickets b ON b.id = r.blocker_id WHERE r.blocked_id = ?"
            " ORDER BY r.created_at, b.key",
            (ticket_id,),
        )
    ]


def blocking_of(reader: Reader, ticket: sqlite3.Row) -> list[Related]:
    """`blocking`: the tickets `ticket` blocks; active while `ticket` itself is not released."""
    active = not _released(ticket)
    return [
        Related(str(r["id"]), str(r["key"]), str(r["title"]), str(r["status"]), active)
        for r in reader.query(
            "SELECT t.id, t.key, t.title, t.status FROM ticket_relations r"
            " JOIN tickets t ON t.id = r.blocked_id WHERE r.blocker_id = ?"
            " ORDER BY r.created_at, t.key",
            (str(ticket["id"]),),
        )
    ]


def active_blocker_keys(reader: Reader, ticket_id: str) -> list[str]:
    return [b.key for b in blockers_of(reader, ticket_id) if b.active]


def _would_cycle(tx: Tx, blocker_id: str, blocked_id: str) -> bool:
    """Adding blocker -> blocked closes a cycle when `blocker` is itself (transitively) blocked
    by `blocked`."""
    row = tx.query_one(
        "WITH RECURSIVE up(id) AS (SELECT blocker_id FROM ticket_relations WHERE blocked_id = ?"
        " UNION SELECT r.blocker_id FROM ticket_relations r JOIN up ON r.blocked_id = up.id)"
        " SELECT 1 FROM up WHERE id = ?",
        (blocker_id, blocked_id),
    )
    return row is not None


def _record(
    tx: Tx, blocked: sqlite3.Row, blocker: sqlite3.Row, actor_id: str, *, added: bool
) -> None:
    """History rows and events on both tickets; the blocked ticket's version bumps (its detail
    changed), the blocker's too."""
    for project_id in dict.fromkeys(str(row["project_id"]) for row in (blocked, blocker)):
        both = [str(row["id"]) for row in (blocked, blocker) if row["project_id"] == project_id]
        role_asks.ask(tx, actor_id, "ticket.link", project_id, on=("ticket", *both))
    now = now_iso()
    op = "added" if added else "removed"
    actions = ("ticket.link",)
    for row, field_value in (
        (blocked, {"blockedBy": blocker["key"], "until": UNTIL_REVIEW}),
        (blocker, {"blocking": blocked["key"], "until": UNTIL_REVIEW}),
    ):
        tid = str(row["id"])
        # The write boundary judges each ticket separately, including across projects.
        bookkeeping = Entry(
            "tickets", "update", tid, columns=frozenset({"bookkeeping"}), actions=actions
        )
        change_ticket(
            tx, tid, now=now, intent=TicketChange(tx.write_identity, bookkeeping, now=now)
        )
        tx.add_history(
            tid,
            actor_id,
            "relation",
            None if added else field_value,
            field_value if added else None,
        )
        tx.emit(
            "ticket.updated",
            actor_id=actor_id,
            ticket_id=tid,
            payload={"changed": ["relation"], "relation": {**field_value, "op": op}},
        )


def add_block(
    db: Database, bus: Bus | None, blocked_ref: str, *, blocker_ref: str, actor_id: str
) -> sqlite3.Row:
    """`blocker` blocks `blocked` until Review. Returns the blocked ticket's fresh row."""
    with write_tx(db, bus) as tx:
        blocked = get_ticket(tx, blocked_ref)
        blocker = get_ticket(tx, blocker_ref)
        if blocked["id"] == blocker["id"]:
            raise ApiError("validation_error", "A ticket cannot block itself", {"field": "by"})
        require_active(blocked)
        if blocker["resolution"] is not None:
            raise ApiError(
                "conflict", f"{blocker['key']} was rejected: a rejected ticket cannot block another"
            )
        _require_active_projects(tx, blocked, blocker)
        if blocked["project_id"] != blocker["project_id"]:  # O8a: a tutorial ticket stays inside
            tutorial = tx.query(
                "SELECT 1 FROM projects WHERE id IN (?, ?) AND tutorial_run_id IS NOT NULL",
                (blocked["project_id"], blocker["project_id"]),
            )
            if tutorial:
                raise ApiError(
                    "tutorial_locked", "A tutorial ticket cannot block or be blocked from outside"
                )
        if tx.query_one(
            "SELECT 1 FROM ticket_relations WHERE blocker_id = ? AND blocked_id = ?",
            (blocker["id"], blocked["id"]),
        ):
            raise ApiError(
                "relation_exists", f"{blocked['key']} is already blocked by {blocker['key']}"
            )
        if _would_cycle(tx, str(blocker["id"]), str(blocked["id"])):
            raise ApiError(
                "relation_cycle", f"{blocker['key']} is itself blocked by {blocked['key']}"
            )
        tx.execute(
            "INSERT INTO ticket_relations (blocker_id, blocked_id, until, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (blocker["id"], blocked["id"], UNTIL_REVIEW, actor_id, now_iso()),
        )
        _record(tx, blocked, blocker, actor_id, added=True)
        if external_limits.is_external(tx, actor_id) and is_blocked(tx, str(blocked["id"])):
            # now, and not when the postman finds it: then nobody knows whose block ended it
            supersede_unblocked(tx, str(blocked["id"]), actor_id)
        return get_ticket(tx, str(blocked["id"]))


def remove_block(
    db: Database, bus: Bus | None, blocked_ref: str, *, blocker_ref: str, actor_id: str
) -> sqlite3.Row:
    """Drop the relation; 404 when there is none."""
    with write_tx(db, bus) as tx:
        blocked = get_ticket(tx, blocked_ref)
        blocker = get_ticket(tx, blocker_ref)
        _require_active_projects(tx, blocked, blocker)
        with releasing(tx, blocker, actor_id, how="removed"):
            gone = tx.execute(
                "DELETE FROM ticket_relations WHERE blocker_id = ? AND blocked_id = ?",
                (blocker["id"], blocked["id"]),
            ).rowcount
            if not gone:
                raise ApiError("not_found", f"{blocked['key']} is not blocked by {blocker['key']}")
            _record(tx, blocked, blocker, actor_id, added=False)
        return get_ticket(tx, str(blocked["id"]))


def _require_active_projects(tx: Tx, *tickets: sqlite3.Row) -> None:
    """Both sides' projects must be active (409 `project_archived`), whichever side is which."""
    for row in tickets:
        require_active_project(tx, str(row["project_id"]))


def _recipient(tx: Tx, ticket: sqlite3.Row) -> str | None:
    """The blocked ticket's assignee when that is an enabled agent, else its project's lead."""
    assignee = load_party(tx, ticket["assignee_id"])
    if assignee is not None and assignee.kind == "agent" and not assignee.disabled:
        return assignee.id
    project = tx.query_one("SELECT lead_id FROM projects WHERE id = ?", (ticket["project_id"],))
    lead = load_party(tx, None if project is None else str(project["lead_id"]))
    return None if lead is None or lead.disabled else lead.id


def _dependents(reader: Reader, blocker_id: str) -> list[str]:
    """The tickets `blocker_id` blocks (whether or not they are blocked right now)."""
    return [
        str(r["blocked_id"])
        for r in reader.query(
            "SELECT blocked_id FROM ticket_relations WHERE blocker_id = ?", (blocker_id,)
        )
    ]


UNBLOCK_SUPERSEDED = "blocked_again"
# Ended by an external bot that may not wake the recipient, so it can make no new line either: this
# one waits again when that bot frees the ticket (`_wait_again`).
UNBLOCK_BY_BOT = "blocked_by_external_bot"


def supersede_unblocked(tx: Tx, ticket_id: str, actor_id: str) -> int:
    """Settle every `unblocked` delivery of `ticket_id` that was not sent yet (pending, or claimed
    but not started) as `obsolete`: a newer state of the ticket makes its line false. A started
    attempt keeps its receipt. Returns how many were settled."""
    from crewhub_loops.domain import deliveries  # noqa: PLC0415 - deliveries imports this module

    rows = tx.query(
        "SELECT * FROM deliveries WHERE ticket_id = ? AND reason = 'unblocked'"
        " AND (state = 'pending' OR (state = 'claimed' AND attempt_started_at IS NULL))",
        (ticket_id,),
    )
    for row in rows:
        told = external_limits.may_wake(tx, actor_id, str(row["recipient_id"]), addressed=False)
        code = UNBLOCK_SUPERSEDED if told else UNBLOCK_BY_BOT
        deliveries.settle_obsolete(tx, row, actor_id, code)
    return len(rows)


def _wait_again(tx: Tx, ticket_id: str, recipient_id: str, actor_id: str) -> None:
    """`actor_id`, an external bot that may not wake the recipient, freed the ticket: nobody is
    woken for that. But a line that a bot's block had ended before it was sent waits again: the
    SAME line, so it is typed at most once, however often the bot blocks and frees."""
    from crewhub_loops.domain import deliveries  # noqa: PLC0415 - deliveries imports this module

    row = tx.query_one(
        "SELECT d.*, e.actor_id AS made_by FROM deliveries d JOIN events e ON e.seq = d.event_seq"
        " WHERE d.ticket_id = ? AND d.recipient_id = ? AND d.reason = 'unblocked'"
        " ORDER BY d.event_seq DESC LIMIT 1",
        (ticket_id, recipient_id),
    )
    if (
        row is not None
        and row["state"] == "obsolete"
        and row["last_error"] == UNBLOCK_BY_BOT
        and external_limits.may_wake(tx, str(row["made_by"]), recipient_id, addressed=False)
    ):
        deliveries.wait_again(tx, row, actor_id)


@contextmanager
def releasing(
    tx: Tx, blocker: sqlite3.Row, actor_id: str, *, how: str = "review"
) -> Iterator[None]:
    """Wrap a change that may release `blocker`'s dependents (its status, its archive, a
    relation of its being removed). Before: which dependents are blocked. After: each one that is
    free now, not Done, not archived, not held and not in an archived project gets ONE
    `unblocked` delivery on a `ticket.updated` event (`unblockedBy`, `how` = `review` |
    `removed`). The recipient is the dependent's assignee when that is an enabled agent, else its
    project's lead."""
    dependents = _dependents(tx, str(blocker["id"]))
    before = blocked_ids(tx, dependents)
    yield
    still = blocked_ids(tx, dependents)
    # blocked again (the blocker left Review/Done): an unblock line not yet sent is stale
    for tid in sorted(still - before):
        supersede_unblocked(tx, tid, actor_id)
    for tid in sorted(before - still):
        row = tx.query_one(
            "SELECT t.*, p.archived_at AS project_archived_at FROM tickets t"
            " JOIN projects p ON p.id = t.project_id WHERE t.id = ?",
            (tid,),
        )
        if (
            row is None
            or row["status"] == "done"
            or row["archived_at"] is not None
            or row["held_at"] is not None  # a held (prepared) ticket wakes nobody
            # An archived project is read-only: no event, and no line that a restore would send.
            or row["project_archived_at"] is not None
        ):
            continue
        recipient = _recipient(tx, row)
        wakes = recipient is None or external_limits.may_wake(
            tx, actor_id, recipient, addressed=False
        )
        if wakes:
            supersede_unblocked(tx, tid, actor_id)  # at most one unblock line in flight per ticket
        seq = tx.emit(
            "ticket.updated",
            actor_id=actor_id,
            ticket_id=tid,
            payload={"changed": ["blocked"], "unblockedBy": blocker["key"], "how": how},
        )
        if recipient is not None and wakes:
            create_deliveries(tx, seq, tid, [Route(recipient, "unblocked")], addressed=False)
        elif recipient is not None:
            # the move was about the blocker: an external bot addressed nobody here
            _wait_again(tx, tid, recipient, actor_id)


def unblocked_delivery_valid(reader: Reader, row: sqlite3.Row) -> bool:
    """Pre-send revalidation of an `unblocked` delivery (T50's pattern): the ticket must still be
    free of active blockers, open (not Done, not archived) and not held, AND the line's own
    reason must still hold: its blocker (`unblockedBy` of the delivery's event) is in Review/Done
    or archived, or the relation is gone. Either will do: a line that waits again (`_wait_again`)
    can be true by the other one, and `unblocked_by_removal` says which. Else nothing to say."""
    tid = str(row["ticket_id"])
    ticket = reader.query_one(
        "SELECT status, archived_at, held_at FROM tickets WHERE id = ?", (tid,)
    )
    if (
        ticket is None
        or ticket["status"] == "done"
        or ticket["archived_at"] is not None
        or ticket["held_at"] is not None
        or is_blocked(reader, tid)
    ):
        return False
    event = reader.query_one("SELECT payload FROM events WHERE seq = ?", (row["event_seq"],))
    payload = {} if event is None else json.loads(str(event["payload"]))
    key = str(payload.get("unblockedBy", ""))
    blocker = reader.query_one(
        "SELECT id, status, archived_at, resolution FROM tickets WHERE key = ?", (key,)
    )
    return blocker is not None and (unblocked_by_removal(reader, key, tid) or _released(blocker))


def unblocked_by_removal(reader: Reader, blocker_key: str, ticket_id: str) -> bool:
    """The ticket is free of this blocker because the relation is gone, whatever its status is."""
    return (
        reader.query_one(
            "SELECT 1 FROM ticket_relations r JOIN tickets b ON b.id = r.blocker_id"
            " WHERE b.key = ? AND r.blocked_id = ?",
            (blocker_key, ticket_id),
        )
        is None
    )
