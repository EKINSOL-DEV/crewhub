"""Text from outside (CL-856): which tickets, comments and files hold what a requester wrote.

An agent that reads such text is told so. The answer comes from who wrote it, never from the text:
nobody can write the mark into a text, or leave it out. A ticket that began as a request keeps it,
also after somebody edits it, and also when Intake is off or removed."""

import logging
import sqlite3
from collections.abc import Iterable
from functools import cache
from typing import Any

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx

log = logging.getLogger(__name__)

_REQUESTED = (
    " FROM tickets t JOIN p_intake_requests r ON r.project_id = t.project_id"
    " AND r.number = t.number{} WHERE t.parent_id IS NULL AND t.id IN ({})"
)
_SENT = (
    " JOIN p_intake_history h ON h.project_id = r.project_id"
    " AND h.stream_id = r.request_id AND h.revision = 1"
)


def _query(
    reader: Reader, select: str, join: str, ticket_ids: Iterable[object]
) -> list[sqlite3.Row] | None:
    """None: the storage of Intake is damaged, so nobody can tell. An ordinary ticket is still read
    then: the caller marks too much, and never fails."""
    ids = sorted({str(i) for i in ticket_ids})
    if not ids:
        return []
    needed = {"p_intake_requests", "p_intake_history"} if join else {"p_intake_requests"}
    try:
        there = {
            r["name"]
            for r in reader.query(
                "SELECT name FROM main.sqlite_schema WHERE type = 'table'"
                " AND name IN ('p_intake_requests', 'p_intake_history')"
            )
        }
        if needed <= there:
            marks = ", ".join("?" * len(ids))
            return reader.query(select + _REQUESTED.format(join, marks), tuple(ids))
        if not there and not reader.query_one(
            "SELECT 1 FROM plugin_schema WHERE plugin_id = 'intake'"
        ):
            return []  # never installed here
    except sqlite3.DatabaseError:
        if isinstance(reader, Tx) and _ended(reader):
            raise  # SQLite ended the transaction: a caller that went on would write outside it
    _say_damaged()
    return None


def _ended(tx: Tx) -> bool:
    return not tx.conn.in_transaction


@cache
def _say_damaged() -> None:
    """Once for this start: a board asks this every few seconds."""
    log.error("The storage of Intake is damaged. Text is marked as from outside where in doubt.")


def tickets(reader: Reader, ticket_ids: Iterable[object]) -> frozenset[str]:
    """Those that began as a request: the number of a request is reserved for its ticket alone."""
    ids = [str(i) for i in ticket_ids]
    rows = _query(reader, "SELECT t.id", "", ids)
    return frozenset(ids if rows is None else (str(r["id"]) for r in rows))


def comments(reader: Reader, comment_ids: Iterable[object]) -> frozenset[str]:
    """Those that a requester wrote."""
    ids = sorted({str(i) for i in comment_ids})
    if not ids:
        return frozenset()
    rows = reader.query(
        "SELECT id, ticket_id, author_id, coalesce(edited_at, created_at) AS at FROM comments"  # noqa: S608
        f" WHERE id IN ({', '.join('?' * len(ids))})",
        tuple(ids),
    )
    return written(reader, ((r["id"], r["ticket_id"], r["author_id"], r["at"]) for r in rows))


def changes(
    reader: Reader, rows: Iterable[sqlite3.Row], values: Iterable[tuple[Any, Any]]
) -> list[bool]:
    """Per line of a ticket's history: whether it repeats what a requester wrote."""
    held = [
        (row, {v["commentId"] for v in pair if isinstance(v, dict) and "commentId" in v})
        for row, pair in zip(rows, values, strict=True)
    ]
    theirs = tickets(reader, (row["ticket_id"] for row, _ in held))
    said = comments(reader, (i for _, ids in held for i in ids))
    return [
        bool(ids & said) or (row["field"] in ("title", "body") and row["ticket_id"] in theirs)
        for row, ids in held
    ]


def file(reader: Reader, attachment_id: str) -> bool:
    """Whether a requester sent this file, with a ticket or with a comment."""
    rows = reader.query(
        "SELECT a.id, coalesce(a.ticket_id, c.ticket_id) AS ticket_id, a.uploader_id, a.created_at"
        " FROM attachments a LEFT JOIN comments c ON c.id = a.comment_id WHERE a.id = ?",
        (attachment_id,),
    )
    pieces = ((r["id"], r["ticket_id"], r["uploader_id"], r["created_at"]) for r in rows)
    return bool(written(reader, pieces))


def written(
    reader: Reader, pieces: Iterable[tuple[object, object, object, object]]
) -> frozenset[str]:
    """Of pieces (id, ticket id, who wrote it, when), those by a requester: who sent the request of
    that ticket, and anybody who is restricted now or was at that time. "When" is the last edit of a
    text that was edited."""
    rows = [(str(i), str(ticket), str(who), str(at)) for i, ticket, who, at in pieces]
    if not rows:
        return frozenset()
    asked = {ticket for _, ticket, _, _ in rows}
    sent = _query(reader, "SELECT t.id, h.actor_id", _SENT, asked)
    senders = {(str(r["id"]), str(r["actor_id"])) for r in sent or ()}
    doubt = tickets(reader, asked) if sent is None else frozenset()
    people = sorted({who for _, _, who, _ in rows})
    events: dict[str, list[tuple[str, bool]]] = {}
    for r in reader.query(
        "SELECT principal_id, event, recorded_at FROM restriction_events"  # noqa: S608
        f" WHERE principal_id IN ({', '.join('?' * len(people))}) ORDER BY seq",
        tuple(people),
    ):
        events.setdefault(str(r["principal_id"]), []).append(
            (str(r["recorded_at"]), r["event"] == "set")
        )

    def restricted(who: str, at: str) -> bool:
        mine = events.get(who, [])
        then = [on for since, on in mine if since <= at]
        return any(known[-1] for known in ([on for _, on in mine], then) if known)

    return frozenset(
        i
        for i, ticket, who, at in rows
        if (ticket, who) in senders or ticket in doubt or restricted(who, at)
    )
