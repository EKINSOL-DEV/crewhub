"""CL-314: what an external bot that writes may do: which agents its writes wake, and how many
comments, new tickets and messages in Threads it writes in an hour (migrations 134 and 135).

`Tx.emit` asks `require_room` and the two makers of a delivery ask `may_wake`, so every road passes
here. A refusal takes the whole write back: nothing is saved, and the bot hears why. The triggers of
migration 134 hold the same two rules in the database, for a build that does not know this module.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.domain.write_journal import DELETE, INSERT, UPDATE, Entry, authorize, one_row
from crewhub_loops.timeutil import iso_after, parse_iso, utcnow

if TYPE_CHECKING:
    from crewhub_loops.domain.common import Reader
    from crewhub_loops.domain.tx import Tx

# `thread.written`: one for every message in a thread, so opening one with its first message is one
COUNTED = frozenset({"comment.created", "ticket.created", "report.commented", "thread.written"})
PER_HOUR = 20  # without a row; migration 134 says the same number
MAX_PER_HOUR = 120
MAX_WAKES = 100
WINDOW_S = 3600
NOT_ON_LIST = "not_on_list"  # why a waiting line ended: its recipient went off the list

# word for word the WHERE of `idx_events_written` and of `idx_events_thread_written`, or SQLite does
# not use those indexes
_WRITTEN = (
    " FROM (SELECT ts FROM events WHERE actor_id = :who"
    " AND type IN ('comment.created', 'ticket.created', 'report.commented') AND ts > :since"
    " UNION ALL"
    " SELECT ts FROM events WHERE actor_id = :who AND type = 'thread.written' AND ts > :since)"
)


@dataclass(frozen=True)
class Limits:
    per_hour: int
    wakes: tuple[str, ...]


def is_external(reader: Reader, agent_id: str) -> bool:
    return (
        reader.query_one(
            "SELECT 1 FROM agents WHERE principal_id = ? AND external = 1", (agent_id,)
        )
        is not None
    )


def limits_of(reader: Reader, agent_id: str) -> Limits:
    row = reader.query_one(
        "SELECT per_hour FROM external_agent_limits WHERE agent_id = ?", (agent_id,)
    )
    listed = reader.query(
        "SELECT lead_id FROM external_agent_wakes WHERE agent_id = ? ORDER BY lead_id", (agent_id,)
    )
    return Limits(
        PER_HOUR if row is None else int(row["per_hour"]), tuple(str(r["lead_id"]) for r in listed)
    )


def over(limit: int, frees_at: str) -> ApiError:
    """The refusal over a maximum per hour; `frees_at`: the write that has to leave the hour."""
    left = parse_iso(frees_at) + timedelta(seconds=WINDOW_S) - utcnow()
    wait = min(WINDOW_S, max(1, int(left.total_seconds()) + 1))
    minutes = -(-wait // 60)
    return ApiError(
        "outside_limit",
        f"Not saved. You may write {limit} comments, tickets and thread messages an hour. Try again"
        f" in {minutes} {'minute' if minutes == 1 else 'minutes'}.",
        {"limit": limit, "retryAfterSeconds": wait},
        headers={"Retry-After": str(wait)},
    )


def require_room(tx: Tx, actor_id: str) -> None:
    """One more comment, new ticket or message by `actor_id`. Asked before its event is written."""
    if not is_external(tx, actor_id):
        return
    hour: dict[str, object] = {"who": actor_id, "since": iso_after(-WINDOW_S)}
    row = tx.query_one("SELECT count(*) AS n" + _WRITTEN, hour)
    written = 0 if row is None else int(row["n"])
    limit = limits_of(tx, actor_id).per_hour
    if written < limit:
        return
    # with a number that was made lower more than one has to leave the hour
    frees = tx.query_one(
        "SELECT ts" + _WRITTEN + " ORDER BY ts LIMIT 1 OFFSET :gone",
        {**hour, "gone": written - limit},
    )
    assert frees is not None
    raise over(limit, str(frees["ts"]))


@contextmanager
def written_by(tx: Tx, actor_id: str) -> Iterator[None]:
    """What goes out in here in the name of somebody else (a person whose saved answers are sent,
    crewhub itself) is a write of `actor_id`: it wakes nobody whom that one may not wake."""
    before, tx.writer = tx.writer, actor_id
    try:
        yield
    finally:
        tx.writer = before


def may_wake(tx: Tx, actor_id: str, recipient_id: str, *, addressed: bool = True) -> bool:
    """May a write of `actor_id` wake this agent? `addressed`: the write is meant for them, so a no
    refuses it whole. Otherwise it goes on and only this line is not made. In `written_by` the
    question is asked for the one who writes as well; that one hears its own round's end."""
    writer = tx.writer
    if writer not in (None, actor_id, recipient_id) and not _may_wake(
        tx, str(writer), recipient_id, addressed
    ):
        return False
    return _may_wake(tx, actor_id, recipient_id, addressed)


def ask_wake(reader: Reader, actor_id: str, recipient_id: str) -> None:
    """The same question for who only wants to know. Nothing is written, so in nobody's name."""
    _may_wake(reader, actor_id, recipient_id, True)


def _may_wake(tx: Reader, actor_id: str, recipient_id: str, addressed: bool) -> bool:
    if not is_external(tx, actor_id):
        return True
    if tx.query_one(
        "SELECT 1 FROM external_agent_wakes WHERE agent_id = ? AND lead_id = ?",
        (actor_id, recipient_id),
    ):
        return True
    if not addressed:
        return False
    row = tx.query_one("SELECT display_name FROM principals WHERE id = ?", (recipient_id,))
    name = recipient_id if row is None else str(row["display_name"])
    raise ApiError(
        "wake_not_allowed",
        f"Not saved. You may not wake {name}. The owner chooses whom you may wake.",
        {"agent": recipient_id},
    )


def store(
    tx: Tx, name: str, before: Limits, per_hour: int, added: list[str], removed: list[str]
) -> None:
    if per_hour != before.per_hour:
        entries = (
            Entry("external_agent_limits", INSERT, name),
            Entry("external_agent_limits", UPDATE, name, columns=frozenset({"per_hour"})),
        )
        with authorize(tx, IDENTITY, entries):
            tx.execute(
                "INSERT INTO external_agent_limits (agent_id, per_hour) VALUES (?, ?)"
                " ON CONFLICT (agent_id) DO UPDATE SET per_hour = excluded.per_hour",
                (name, per_hour),
            )
    for agent in added:
        with authorize(tx, IDENTITY, one_row("external_agent_wakes", INSERT, name, key=agent)):
            tx.execute(
                "INSERT INTO external_agent_wakes (agent_id, lead_id) VALUES (?, ?)", (name, agent)
            )
    for agent in removed:
        with authorize(tx, IDENTITY, one_row("external_agent_wakes", DELETE, name, key=agent)):
            tx.execute(
                "DELETE FROM external_agent_wakes WHERE agent_id = ? AND lead_id = ?", (name, agent)
            )


def gone(tx: Tx, name: str) -> tuple[Entry, ...]:
    """What the database takes along when the agent `name` is removed: its own number and list, and
    its place on the lists of others."""
    on_lists = tx.query("SELECT agent_id FROM external_agent_wakes WHERE lead_id = ?", (name,))
    return (
        Entry("external_agent_limits", DELETE, name),
        Entry("external_agent_wakes", DELETE, name),
        *(Entry("external_agent_wakes", DELETE, str(r["agent_id"]), name) for r in on_lists),
    )
