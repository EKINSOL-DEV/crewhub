"""CL-925: what waits for an agent for longer than thirty minutes, from the server's own rows.

It asks what was NOT delivered, never whether somebody was woken for it. So it also holds when the
postman refuses its work or the watcher is dead. It is told in two places, for as long as it lasts:

* `page`: the notice above every page of an admin (it needs no watcher at all);
* `check`: one line to the coordinator, again every `LATE_S`, also when the last one could not be
  typed. It is a notice, not a delivery: it stands first and outside the queue it guards, and the
  watcher's program types it, only in an empty input field. Who gets it is a role somebody sets
  (`coordinator`). With nobody in it, or a line that did not arrive, the page says so."""

import logging
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import identity_migration, needs_login
from crewhub_loops.domain.common import Reader, clip
from crewhub_loops.domain.coordinator import coordinator_id
from crewhub_loops.domain.deliveries import NOT_EXTERNAL, notify_coordinator, one_line
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import parse_iso, to_iso

logger = logging.getLogger(__name__)

LATE_S = 30 * 60  # waiting this long is late; and the line comes again after as long
SILENT_S = 6 * 60  # the watcher asks every few seconds, but one slow hand-out may take five minutes
CODE = "deliveries_late"  # the notice; its line is its `subject`
NAMED = 3  # agents the line names

# Since when it waits. A nudge is put off on purpose, again and again: it waits from then on.
_START = (
    "CASE WHEN reason = 'stalled' THEN max(created_at, COALESCE(next_attempt_at, ''))"
    " ELSE created_at END"
)


def _waiting(reader: Reader, now: datetime) -> list[sqlite3.Row]:
    """Per agent what is late, the longest wait first.

    Not here: scheduled runs and lane wakes (they wait for a lead at rest and have their own end),
    external agents (they fetch their own) and an expired login (it has its own notice). And
    nothing is late where no delivery was ever handed out: there is no watcher there."""
    rows = reader.query(
        f"SELECT recipient_id, count(*) AS n, sum(reason = 'dm') AS chat, min({_START}) AS since"  # noqa: S608 - constants
        " FROM deliveries WHERE state IN ('pending', 'claimed') AND attempt_started_at IS NULL"
        f" AND reason NOT IN ('scheduled', 'lane') AND {NOT_EXTERNAL} AND {needs_login.HOLD_SQL}"
        f" AND {_START} <= ? GROUP BY recipient_id ORDER BY since",
        (to_iso(now - timedelta(seconds=LATE_S)),),
    )
    used = "SELECT 1 FROM deliveries WHERE attempted_session IS NOT NULL LIMIT 1"
    return rows if rows and reader.query_one(used) is not None else []


def _split(reader: Reader, now: datetime) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(what is late, what stands still on purpose), per agent. An old name of a renamed agent
    counts for the new one: the claim moves it there. On purpose: the agent is switched off, or all
    delivery is paused while an agent gets a new name."""
    rows = _waiting(reader, now)
    if not rows:
        return [], []
    off = {str(r[0]) for r in reader.query("SELECT principal_id FROM agents WHERE disabled = 1")}
    paused = identity_migration.dispatch_paused(reader)
    late: dict[str, dict[str, Any]] = {}
    apart: dict[str, dict[str, Any]] = {}
    for row in rows:
        old = str(row["recipient_id"])
        agent = identity_migration.resolve_alias(reader, old) or old
        why = "off" if agent in off else "paused" if paused else None
        one = (late if why is None else apart).setdefault(
            agent, {"agent": agent, "count": 0, "chat": 0, "since": str(row["since"]), "why": why}
        )
        one["count"] += int(row["n"])
        one["chat"] += int(row["chat"])
    for one in late.values():
        one["delivered"] = _delivered(reader, one["agent"])
    return list(late.values()), list(apart.values())


def page(reader: Reader, now: datetime, watcher_asked_at: datetime) -> dict[str, Any]:
    """For an admin on the web: what is late and why, what stands still on purpose, and whether the
    coordinator heard of it."""
    late, apart = _split(reader, now)
    silent = (now - watcher_asked_at).total_seconds() > SILENT_S
    for one in late:
        one["why"] = "watcher_silent" if silent else "not_picked_up"
    last = _last(reader)
    if not late or coordinator_id(reader) is None:
        told = "nobody"
    elif (
        last is not None
        and last["outcome"] == "sent"
        and _made(last) >= to_iso(now - timedelta(seconds=2 * LATE_S))
    ):
        told = "told"
    else:
        told = "not_told"
    return {"late": late, "apart": apart, "coordinator": told}


def _delivered(reader: Reader, agent_id: str) -> str | None:
    """When a ticket notice was last typed to this agent. Per agent: what others get says nothing
    about the one that gets nothing. Chat goes another way, so it does not count."""
    row = reader.query_one(
        "SELECT max(attempt_started_at) AS at FROM deliveries WHERE recipient_id = ?"
        " AND state = 'forwarded' AND reason NOT IN ('dm', 'lane', 'scheduled')",
        (agent_id,),
    )
    return None if row is None or row["at"] is None else str(row["at"])


def _utc(value: str) -> str:
    return f"{parse_iso(value):%Y-%m-%d %H:%M}"


def _line(reader: Reader, now: datetime) -> str | None:
    """The coordinator's line: how many, since when, for whom, and when each of them last got a
    ticket notice. Chat is private: it is counted, without a name. At most 400 characters, or the
    client does not type it."""
    found, _ = _split(reader, now)
    if not found:
        return None
    total, chat = sum(int(f["count"]) for f in found), sum(int(f["chat"]) for f in found)
    named = sorted(
        (f for f in found if f["count"] > f["chat"]), key=lambda f: f["chat"] - f["count"]
    )
    parts = []
    for one in named[:NAMED]:
        last = one["delivered"]
        parts.append(
            f"{one['count'] - one['chat']} for {clip(one_line(one['agent']), 30)}"
            f" (last delivered {'never' if last is None else _utc(last)})"
        )
    if len(named) > NAMED:
        parts.append(f"{sum(f['count'] - f['chat'] for f in named[NAMED:])} for others")
    if chat:
        parts.append(f"{chat} chat")
    line = (
        f"postman: NOT DELIVERED: {total} {'waits' if total == 1 else 'wait'} longer than"
        f" {LATE_S // 60} minutes, the oldest since {_utc(found[0]['since'])} UTC: "
        + ", ".join(parts)
        + ". Look at the postman's terminal."
    )
    return line[:400]


def check(db: Database, now: datetime) -> None:
    """At each drain read. One notice stands open at a time and says what is so now; when it was
    closed, typed or not, the next one comes `LATE_S` after it was made. Nothing late: it goes."""
    line, last = _line(db, now), _last(db)
    if not _to_do(line, last, now) or coordinator_id(db) is None:
        return
    with write_tx(db) as tx:
        line, last = _line(tx, now), _last(tx)
        todo = _to_do(line, last, now)
        if todo == "new":
            notify_coordinator(tx, code=CODE, dedupe_key=f"late:{to_iso(now)}", subject=line)
        elif todo == "gone" and last is not None:
            tx.execute("DELETE FROM notifications WHERE id = ?", (last["id"],))
        elif todo == "changed" and last is not None:
            tx.execute("UPDATE notifications SET subject = ? WHERE id = ?", (line, last["id"]))
    if todo == "new":
        logger.warning("%s", line)


def _made(notice: sqlite3.Row) -> str:
    return str(notice["dedupe_key"]).removeprefix("late:")


def _last(reader: Reader) -> sqlite3.Row | None:
    return reader.query_one(
        "SELECT * FROM notifications WHERE dedupe_key >= 'late:' AND dedupe_key < 'late;'"
        " ORDER BY dedupe_key DESC LIMIT 1"
    )


def _to_do(line: str | None, last: sqlite3.Row | None, now: datetime) -> str | None:
    if (
        last is not None and last["claimed_at"] is None and last["sent_at"] is None
    ):  # nobody read it
        if line is None:
            return "gone"
        return None if line == last["subject"] else "changed"
    if line is None:
        return None
    # one of the future (the clock was set back) is no reason to wait
    made = None if last is None else _made(last)
    recent = made is not None and to_iso(now - timedelta(seconds=LATE_S)) < made <= to_iso(now)
    return None if recent else "new"
