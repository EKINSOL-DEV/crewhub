"""CL-524: how far a person has read a ticket's comments: one mark per person per ticket
(`ticket_reads`), the `seq` (rowid) of the newest comment seen. It only moves forward. Only a person
has one: the routes pass a signed-in person's id; an agent, a reader key and a viewer never get
here."""

import sqlite3

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import Reader
from crewhub_loops.timeutil import now_iso


def get_mark(reader: Reader, user_id: str, ticket_id: str) -> int | None:
    row = reader.query_one(
        "SELECT read_up_to FROM ticket_reads WHERE user_id = ? AND ticket_id = ?",
        (user_id, ticket_id),
    )
    return int(row["read_up_to"]) if row is not None else None


def set_mark(db: Database, user_id: str, ticket: sqlite3.Row, up_to: int) -> int:
    """Move the mark forward to `up_to` (an equal or older value changes nothing) and return the
    stored mark. A value beyond the ticket's newest comment is refused."""
    with db.write() as conn:
        newest = conn.execute(
            "SELECT COALESCE(MAX(rowid), 0) FROM comments WHERE ticket_id = ?", (ticket["id"],)
        ).fetchone()[0]
        if up_to > int(newest):
            raise ApiError("validation_error", "upTo is beyond the newest comment")
        conn.execute(
            "INSERT INTO ticket_reads (user_id, ticket_id, read_up_to, read_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (user_id, ticket_id) DO UPDATE SET read_up_to = excluded.read_up_to,"
            " read_at = excluded.read_at WHERE excluded.read_up_to > ticket_reads.read_up_to",
            (user_id, ticket["id"], up_to, now_iso()),
        )
        row = conn.execute(
            "SELECT read_up_to FROM ticket_reads WHERE user_id = ? AND ticket_id = ?",
            (user_id, ticket["id"]),
        ).fetchone()
        return int(row["read_up_to"])
