"""CL-925: what waits for an agent for longer than thirty minutes, from the server's own rows.

It asks what was NOT delivered, never whether somebody was woken for it. So it also holds when the
postman refuses its work or the watcher is dead. It is told in two places, for as long as it lasts:

* `page`: the notice above every page of an admin (it needs no watcher at all);
* `check`: one line to the coordinator, again every `LATE_S`, also when the last one could not be
  typed. It is a notice, not a delivery: it stands first and outside the queue it guards, and the
  watcher's program types it, only in an empty input field. Who gets it is a role somebody sets
  (`coordinator`). With nobody in it, or a line that did not arrive, the page says so."""

import json
import logging
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delivery_wait, identity_migration, needs_login, postman_state
from crewhub_loops.domain.common import Reader, clip
from crewhub_loops.domain.coordinator import coordinator_id
from crewhub_loops.domain.deliveries import (
    NOT_EXTERNAL,
    notify_coordinator,
    one_line,
    stalls_over,
)
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.domain.watchdog import WatchdogConfig
from crewhub_loops.timeutil import parse_iso, to_iso

logger = logging.getLogger(__name__)

LATE_S = 30 * 60  # waiting this long is late; and the line comes again after as long
SILENT_S = 6 * 60  # the watcher asks every few seconds, but one slow hand-out may take five minutes
STOPPED_S = 15 * 60  # an admin sees that the watcher itself is silent, long before `LATE_S`
CODE = "deliveries_late"  # the notice; its line is its `subject`
NAMED = 3  # agents the line names
IN_THE_WAY = {  # what holds a recipient (`delivery_wait`): beside its name, and without a name
    "input": ("input field full", "a receiver's input field is full"),
    "question": ("question open", "a receiver has an open question"),
    "unreachable": ("lane not reachable", "a receiver's lane is not reachable"),
    "missing": ("lane not there", "a receiver's lane is not there"),
}

# Since when it waits. A nudge is put off on purpose, again and again: it waits from then on.
_START = (
    "CASE WHEN reason = 'stalled' THEN max(created_at, COALESCE(next_attempt_at, ''))"
    " ELSE created_at END"
)


def _handed_out(reader: Reader) -> bool:
    """Was a delivery ever handed out? Then this installation has a watcher."""
    used = "SELECT 1 FROM deliveries WHERE attempted_session IS NOT NULL LIMIT 1"
    return reader.query_one(used) is not None


def silent_since(reader: Reader, now: datetime, watcher_asked_at: datetime) -> str | None:
    """CL-928: since when the watcher has not asked for work, once that is `STOPPED_S`; also when
    nothing waits yet. None while it asks, and where it has nobody to deliver to."""
    if (now - watcher_asked_at).total_seconds() < STOPPED_S or not _handed_out(reader):
        return None
    served = "SELECT 1 FROM agents WHERE role = 'lead' AND disabled = 0 AND external = 0 LIMIT 1"
    return None if reader.query_one(served) is None else to_iso(watcher_asked_at)


def _waiting(
    reader: Reader, now: datetime, chat: bool, cfg: WatchdogConfig | None
) -> list[sqlite3.Row]:
    """Per agent what is late, the longest wait first.

    Not here: scheduled runs and lane wakes (they wait for a lead at rest and have their own end),
    external agents (they fetch their own), an expired login (it has its own notice) and a reminder
    that is over (nobody has to read it, and without a postman nothing sweeps it). And nothing is
    late where no delivery was ever handed out: there is no watcher there.
    `chat` False: without the chat messages."""
    over = json.dumps([row["id"] for row in stalls_over(reader, now, cfg)])
    rows = reader.query(
        f"SELECT recipient_id, count(*) AS n, sum(reason = 'dm') AS chat, min({_START}) AS since"  # noqa: S608 - constants
        " FROM deliveries WHERE state IN ('pending', 'claimed') AND attempt_started_at IS NULL"
        f" AND reason NOT IN ('scheduled', 'lane') AND {NOT_EXTERNAL} AND {needs_login.HOLD_SQL}"
        " AND id NOT IN (SELECT value FROM json_each(?))"
        f" AND (? OR reason != 'dm') AND {_START} <= ? GROUP BY recipient_id ORDER BY since",
        (over, chat, to_iso(now - timedelta(seconds=LATE_S))),
    )
    return rows if rows and _handed_out(reader) else []


def _split(
    reader: Reader, now: datetime, *, chat: bool = True, cfg: WatchdogConfig | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(what is late, what stands still on purpose), per agent. An old name of a renamed agent
    counts for the new one: the claim moves it there. On purpose: the agent is switched off, or all
    delivery is paused while an agent gets a new name."""
    rows = _waiting(reader, now, chat, cfg)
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
        one["in_the_way"] = delivery_wait.reason(reader, one["agent"])
    return list(late.values()), list(apart.values())


def page(
    reader: Reader,
    now: datetime,
    watcher_asked_at: datetime,
    *,
    chat: bool,
    cfg: WatchdogConfig | None,
) -> dict[str, Any]:
    """For the web: what is late and why, what stands still on purpose, and whether the coordinator
    heard of it. `chat` only for an admin: an agent does not hear for whom chat waits."""
    late, apart = _split(reader, now, chat=chat, cfg=cfg)
    silent = (now - watcher_asked_at).total_seconds() > SILENT_S
    running = "not_picked_up" if postman_state.has_lane(reader) else "not_arriving"
    for one in late:
        one["why"] = "watcher_silent" if silent else running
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


def _line(reader: Reader, now: datetime, cfg: WatchdogConfig | None) -> str | None:
    """The coordinator's line: how many, since when, for whom, when each of them last got a ticket
    notice, and what is in its way. Chat is private: it is counted, without a name.
    More than 400 characters is not typed by the client, so then it names fewer agents."""
    found, _ = _split(reader, now, cfg=cfg)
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
            f"{one['count'] - one['chat']} for {clip(one_line(one['agent']), 30)} ("
            + (f"{IN_THE_WAY[one['in_the_way']][0]}, " if one["in_the_way"] else "")
            + f"last delivered {'never' if last is None else _utc(last)})"
        )
    said = f"{chat} chat"
    whys = sorted({f["in_the_way"] for f in found if f["chat"] and f["in_the_way"]})
    if whys:
        said += f" ({', '.join(IN_THE_WAY[why][1] for why in whys)})"
    start = (
        f"postman: NOT DELIVERED: {total} {'waits' if total == 1 else 'wait'} longer than"
        f" {LATE_S // 60} minutes, the oldest since {_utc(found[0]['since'])} UTC: "
    )
    end = ". Look first at the receiver's input field" + (
        ", then at the postman." if postman_state.has_lane(reader) else "."
    )
    line = ""
    for shown in range(len(parts), -1, -1):
        others = sum(f["count"] - f["chat"] for f in named[shown:])
        rest = [f"{others} for {'others' if shown else 'agents'}"] if others else []
        line = start + ", ".join(parts[:shown] + rest + ([said] if chat else [])) + end
        if len(line) <= 400:
            break
    return line


def check(db: Database, now: datetime, cfg: WatchdogConfig | None = None) -> None:
    """At each drain read. One notice stands open at a time and says what is so now; when it was
    closed, typed or not, the next one comes `LATE_S` after it was made. Nothing late: it goes."""
    line, last = _line(db, now, cfg), _last(db)
    if not _to_do(line, last, now) or coordinator_id(db) is None:
        return
    with write_tx(db) as tx:
        line, last = _line(tx, now, cfg), _last(tx)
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
