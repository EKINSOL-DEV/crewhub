"""CL-929: many ordinary comments that wait for one agent are typed as ONE line.

The claim still hands out one delivery, the oldest one that is due. When that is an ordinary
comment or mention and more than `ALONE` of them wait for its recipient, its line says how many
there are and names the command that lists them. The others are COVERED by that line: they stay
`pending`, and only when the line is confirmed as typed do they end `forwarded` with it, each with
its own event and its own place in the history. So a line that fails, or that nobody is sure of,
costs none of them: they wait on, and a next line counts them again. While the line is in somebody's
hands nothing else for this recipient is claimed (`deliveries._IN_HAND_SQL`).

Which ones: what settling calls ordinary, plus those on a ticket that waits on the agent (nothing is
lost here, the agent is told to read them). Everything else keeps its own line: an answer, a
question card, what an automation asks, what a person wrote after a question of this agent, every
other kind.

One record per recipient, JSON in `meta` under `delivery_summary:<agent>`: the attempt and the ids
it covers. The next line replaces it, and it counts for its own attempt only."""

import json
import sqlite3
from datetime import datetime
from typing import TYPE_CHECKING

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import deliveries
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import to_iso

if TYPE_CHECKING:
    from crewhub_loops.domain.watchdog import WatchdogConfig

ALONE = 10  # up to this many each have their own line
PREFIX = "delivery_summary:"


def _ordinary(row: sqlite3.Row, kept: str | None) -> bool:
    return kept is None or (kept == "waits_on_agent" and not row["after_question"])


def line(
    tx: Tx,
    row: sqlite3.Row,
    attempt_id: str,
    session: str,
    now: datetime,
    cfg: "WatchdogConfig | None",
) -> str | None:
    """The one line for `row` (about to be claimed) and all it covers; None: it gets its own."""
    recipient, moment = str(row["recipient_id"]), to_iso(now)
    waits = tx.query_one(
        "SELECT count(*) AS n FROM deliveries WHERE recipient_id = ? AND state = 'pending'"
        " AND reason IN ('comment', 'mention')",
        (recipient,),
    )
    if row["reason"] not in ("comment", "mention") or waits is None or waits["n"] <= ALONE:
        return None
    found = [
        d
        for d, kept in deliveries.sort_out(tx, recipient)
        if _ordinary(d, kept)
        and (d["next_attempt_at"] or "") <= moment
        and deliveries.may_go(tx, d, session, now, cfg)
    ][: deliveries.SETTLE_LIMIT]
    ids = [str(d["id"]) for d in found]
    if len(ids) <= ALONE or row["id"] not in ids:
        return None
    tx.execute(
        "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (PREFIX + recipient, json.dumps({"attempt": attempt_id, "ids": ids}), moment),
    )
    tickets = len({d["ticket_id"] for d in found})
    return (
        f"postman: [ev {row['event_seq']}] {len(ids)} comments on {tickets}"
        f" ticket{'' if tickets == 1 else 's'} wait for you."
        f" List them with: crewhub queue --line {row['event_seq']}"
    )


def _covered(reader: Reader, row: sqlite3.Row) -> list[str]:
    """The ids the line of this delivery's current attempt covers, itself included."""
    record = reader.query_one(
        "SELECT value FROM meta WHERE key = ?", (PREFIX + str(row["recipient_id"]),)
    )
    try:
        found = {} if record is None else json.loads(record["value"])
        return found["ids"] if row["attempt_id"] and found["attempt"] == row["attempt_id"] else []
    except (ValueError, KeyError, TypeError):  # no record, or a damaged one: it covers nothing
        return []


def typed(tx: Tx, row: sqlite3.Row) -> list[sqlite3.Row]:
    """The line of `row` was typed: what it covered and what still waits, now part of its attempt.
    One that ended in the meantime, or is in another attempt, is left as it is."""
    ids = json.dumps(_covered(tx, row))
    tx.execute(
        "UPDATE deliveries SET attempt_id = ?, attempted_session = ?, attempt_started_at = ?"
        " WHERE state = 'pending' AND id IN (SELECT value FROM json_each(?))",
        (row["attempt_id"], row["attempted_session"], row["attempt_started_at"], ids),
    )
    return tx.query(
        "SELECT * FROM deliveries WHERE state = 'pending' AND attempt_id = ?"
        " AND id IN (SELECT value FROM json_each(?)) ORDER BY rowid",
        (row["attempt_id"], ids),
    )


def of_line(reader: Reader, agent_id: str, event_seq: int) -> list[sqlite3.Row]:
    """`crewhub queue --line N`: the caller's own deliveries that the line `[ev N]` stands for."""
    row = reader.query_one(
        "SELECT * FROM deliveries WHERE recipient_id = ? AND event_seq = ?", (agent_id, event_seq)
    )
    if row is None:
        raise ApiError("not_found", "No line with this number was sent to you")
    return reader.query(
        "SELECT * FROM deliveries WHERE recipient_id = ? AND (id = ? OR attempt_id = ?"
        " OR id IN (SELECT value FROM json_each(?))) ORDER BY rowid",
        (agent_id, row["id"], row["attempt_id"], json.dumps(_covered(reader, row))),
    )


def since(reader: Reader, rows: list[sqlite3.Row]) -> dict[str, str]:
    """Per ticket, when the oldest comment of `rows` was written. A time and not that comment's id:
    comments are read thread by thread, so a new reply in an old thread stands before it."""
    found = reader.query(
        "SELECT ticket_id, min(created_at) AS at FROM comments"
        " WHERE id IN (SELECT value FROM json_each(?)) GROUP BY ticket_id",
        (json.dumps([row["comment_id"] for row in rows]),),
    )
    return {str(row["ticket_id"]): str(row["at"]) for row in found}
