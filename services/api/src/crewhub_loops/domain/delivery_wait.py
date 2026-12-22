"""CL-925: a recipient that is in the way is HELD; its deliveries wait, in order, and are not tried.

A full input field, an open question, a herdr that does not answer and a lane that herdr does not
know say something about the recipient, not about one delivery. So one look settles it for all: the
recipient is held for `HOLD_S` and nothing for it is due until then (`HOLD_SQL`, next to the hold of
an expired login). A wait is no failed try and never ends by itself, except for a lane that stays
missing (`deliveries.unroutable`). Scheduled runs are not part of this: they have their own tries
and their own end, and can go to another lane than the recipient's.

One record per recipient, JSON in `meta` under `delivery_wait:<agent>`:
  since         the first obstruction of this stretch; cleared when a line can be typed again
  why           the last obstruction, the client's code
  until         the next look
  missingSince  herdr did not know the lane at any look since then: seconds of the computer's
                running clock, which no correction of the time moves
  missingIn     the herdr session where it was looked for; another session starts it again
  told          the coordinator heard of it: the id of the notice, `SAID` when it may not be
                withdrawn any more, `LOGGED` while nobody holds the role. It ends when a line is
                typed or nothing waits any more

`check` (each drain read, once a minute) removes a record when nothing waits or the login expired,
and tells the coordinator ONE time, with one fixed line, about a wait of `LATE_S`. A record that is
left behind or damaged holds nobody: a hold counts only while it ends within `HOLD_S` from now. And
a stretch lasts only while somebody looks (`_live`): a lead that works is not looked at for its lane
wakes, and one old look says nothing about its field."""

import json
import sqlite3
import time
from datetime import datetime, timedelta

from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import Reader, clip
from crewhub_loops.domain.coordinator import coordinator_id
from crewhub_loops.domain.delivery_text import one_line
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.timeutil import iso_after, parse_iso, to_iso

_running = time.monotonic  # one place, so a test can drive it

HOLD_S = 5 * 60  # one look per recipient in this time
PATIENCE_S = 10 * 60  # a missing lane is given up, the sender of a chat message sees why it waits
LATE_S = 30 * 60  # the coordinator hears it
LATE_CODE, GIVEN_UP_CODE = (
    "deliveries_wait",
    "deliveries_given_up",
)  # notices; the line is `subject`
SAID, LOGGED = "said", "logged"

PREFIX = "delivery_wait:"
_KEYS = "key >= 'delivery_wait:' AND key < 'delivery_wait;'"  # `;` follows `:`, so the prefix
HELD_SQL = (  # the CASE keeps `json_extract` away from text that is no JSON (it would be an error)
    f"(SELECT substr(key, {len(PREFIX) + 1}) FROM meta WHERE {_KEYS}"  # noqa: S608 - constants
    " AND CASE WHEN json_valid(value) THEN json_extract(value, '$.until') > :now"
    " AND json_extract(value, '$.until') <= :hold_end ELSE 0 END)"
)
HOLD_SQL = f"(reason = 'scheduled' OR recipient_id NOT IN {HELD_SQL})"
# Waiting to be typed, and since when: made, requeued or put off on purpose, whichever is last.
_WAITING = (
    "state IN ('pending', 'claimed') AND attempt_started_at IS NULL AND reason != 'scheduled'"
)
_START = "max(created_at, COALESCE(next_attempt_at, ''))"

WHY = {
    "input_obstructed": "input field not free",
    "agent_blocked": "question open",
    "session_down": "lane not reachable",
    "agent_missing": "lane not reachable",
    "project_archived": "project archived",
    "route_refused": "address of the lane not valid",
}
FOR_SENDER = {
    "input_obstructed": "input",
    "agent_blocked": "question",
    "session_down": "unreachable",
    "agent_missing": "missing",
}
Record = dict[str, str]


def hold_params(now: datetime) -> dict[str, str]:
    return {"now": to_iso(now), "hold_end": iso_after(HOLD_S, base=now)}


def _ago(now: datetime, seconds: float) -> str:
    return to_iso(now - timedelta(seconds=seconds))


def _parse(value: object) -> Record:
    try:
        found = json.loads(str(value))
    except ValueError:
        return {}
    if not isinstance(found, dict):
        return {}
    record = {k: v for k, v in found.items() if isinstance(v, str)}
    try:
        for name in ("since", "until"):
            parse_iso(record.get(name, "2026-01-01T00:00:00.000Z"))
        float(record.get("missingSince", "0"))
    except ValueError:
        return {}
    return record


def _records(reader: Reader) -> dict[str, Record]:
    rows = reader.query(f"SELECT key, value FROM meta WHERE {_KEYS}")  # noqa: S608 - a constant
    return {str(r["key"])[len(PREFIX) :]: _parse(r["value"]) for r in rows}


def _record(reader: Reader, agent_id: str) -> Record:
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (PREFIX + agent_id,))
    return {} if row is None else _parse(row["value"])


def _told(record: Record) -> Record:
    return {"told": record["told"]} if "told" in record else {}


def _live(record: Record, now: datetime) -> Record:
    """The record while its last look is recent (the hold and as long again); else only `told`. As
    much on the other side: a clock that was set back a little does not start the wait again."""
    recent = _ago(now, HOLD_S) <= record.get("until", "") <= iso_after(2 * HOLD_S, base=now)
    return record if recent else _told(record)


def _save(tx: Tx, agent_id: str, record: Record, now: datetime) -> None:
    if not record:
        tx.execute("DELETE FROM meta WHERE key = ?", (PREFIX + agent_id,))
        return
    tx.execute(
        "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (PREFIX + agent_id, json.dumps(record), to_iso(now)),
    )


def started_waiting(row: sqlite3.Row) -> str:
    """`_START` of one row."""
    return max(str(row["created_at"]), str(row["next_attempt_at"] or ""))


def hold(tx: Tx, agent_id: str, why: str, now: datetime, session: str = "") -> bool:
    """One look found the recipient in the way. True when its lane was missing from this `session`
    at every look for `PATIENCE_S`."""
    record, moment = _live(_record(tx, agent_id), now), to_iso(now)
    record |= {
        "since": min(record.get("since", moment), moment),
        "why": why,
        "until": iso_after(HOLD_S, base=now),
    }
    first, last = float(record.pop("missingSince", "-1")), _running()
    if record.pop("missingIn", None) != session or not 0 <= first <= last:  # (a restarted computer)
        first = last
    if why == "agent_missing":
        record |= {"missingSince": str(first), "missingIn": session}
    _save(tx, agent_id, record, now)
    return why == "agent_missing" and last - first >= PATIENCE_S


def seen(tx: Tx, agent_id: str, now: datetime) -> None:
    """The lane is there (its lead works, another process types to it): when it was missing, that
    stretch is over."""
    record = _record(tx, agent_id)
    if "missingSince" in record:
        _save(tx, agent_id, _told(record), now)


def free(tx: Tx, agent_id: str, now: datetime) -> None:
    """A line can be typed: the stretch is over, and the next one is told again. A notice nobody
    read yet is withdrawn."""
    record = _record(tx, agent_id)
    if record:
        _withdraw(tx, record)
        _save(tx, agent_id, {}, now)


def _withdraw(tx: Tx, record: Record) -> bool:
    """Take back the notice of this stretch while nobody read it (`SAID` is no id of one)."""
    gone = tx.execute(
        "DELETE FROM notifications WHERE id = ? AND sent_at IS NULL AND claimed_at IS NULL",
        (record.get("told"),),
    )
    return gone.rowcount == 1


def waiting_of(tx: Tx, agent_id: str, now: datetime, current: str) -> list[sqlite3.Row]:
    """What waits for the recipient for `PATIENCE_S` itself (and is in no other sender's hands than
    `current`'s): this ends when its lane is given up."""
    return tx.query(
        f"SELECT * FROM deliveries WHERE recipient_id = ? AND {_WAITING}"  # noqa: S608 - constants
        f" AND (state = 'pending' OR id = ?) AND {_START} <= ? ORDER BY rowid",
        (agent_id, current, _ago(now, PATIENCE_S)),
    )


def outwaited(reader: Reader, now: datetime) -> list[str]:
    """Deliveries that wait for `PATIENCE_S` for a recipient that is in the way as long. Nothing
    else waits for them: not the archive of their project, not the next nudge on their ticket."""
    limit = _ago(now, PATIENCE_S)
    agents = [a for a, r in _records(reader).items() if _live(r, now).get("since", "~") <= limit]
    if not agents:
        return []
    rows = reader.query(
        f"SELECT id FROM deliveries WHERE {_WAITING} AND state = 'pending'"  # noqa: S608 - constants
        f" AND {_START} <= ? AND recipient_id IN (SELECT value FROM json_each(?))",
        (limit, json.dumps(agents)),
    )
    return [str(r["id"]) for r in rows]


def for_sender(reader: Reader, delivery: sqlite3.Row | None, now: datetime) -> str | None:
    """Why this one chat message still waits, for whoever may read it; None before `PATIENCE_S`.
    A lane that is not there is said as soon as this message itself was tried: its sender heard that
    at once before it was held."""
    if (
        delivery is None
        or delivery["state"] not in ("pending", "claimed")
        or delivery["attempt_started_at"] is not None
    ):
        return None
    record = _live(_record(reader, str(delivery["recipient_id"])), now)
    if record.get("why") == delivery["last_error"] == "agent_missing":
        return "missing"
    limit = _ago(now, PATIENCE_S)
    if started_waiting(delivery) > limit or record.get("since", "~") > limit:
        return None
    return FOR_SENDER.get(record.get("why", ""))


def _name(agent_id: str) -> str:
    return clip(one_line(agent_id), 40)


def given_up_line(agent_id: str, count: int, code: str) -> str:
    many = "1 notice" if count == 1 else f"{count} notices"
    return f"postman: for {_name(agent_id)}: {many} given up: {WHY.get(code, code)}"


def tell(tx: Tx, agent_id: str, now: datetime, *, too_old: bool = False) -> None:
    """One line to the coordinator, and to the log (nobody may hold the role, or the coordinator's
    own field may be the full one). Chat is not in it: it is private, its sender sees it at the
    message. `too_old`: a lane wake ends now because it waited too long. That line says what was,
    so it is not withdrawn and not looked at again (`still_so`)."""
    from crewhub_loops.domain.deliveries import notify_coordinator  # noqa: PLC0415 - import cycle

    record = _live(_record(tx, agent_id), now)
    told = record.get("told")
    line = _line(tx, agent_id, record, "waited" if too_old else "wait")
    if line is None:
        return
    if too_old and told not in (None, LOGGED) and not _withdraw(tx, record):
        return  # the coordinator heard of this stretch
    if too_old:
        line += "; a lane wake is too old now and ends"
    notice = notify_coordinator(
        tx,
        code=GIVEN_UP_CODE if too_old else LATE_CODE,
        dedupe_key=f"wait:{agent_id}:{to_iso(now)}",
        subject=line,
    )
    if told != LOGGED:
        tx.warnings.append(line)
    record["told"] = LOGGED if notice is None else SAID if too_old else notice
    _save(tx, agent_id, record, now)


def _line(reader: Reader, agent_id: str, record: Record, verb: str = "wait") -> str | None:
    """What the coordinator hears of a recipient; None when there is nothing to say."""
    waits = _waits(reader, agent_id)
    if "since" not in record or not waits["n"]:
        return None
    since = parse_iso(max(record["since"], str(waits["oldest"])))
    one = waits["n"] == 1
    if verb == "wait" and one:
        verb = "waits"
    return (
        f"postman: for {_name(agent_id)}: {waits['n']} notice{'' if one else 's'} {verb} since"
        f" {since:%Y-%m-%d %H:%M} UTC: {WHY.get(record.get('why', ''), 'not known')}"
    )


def still_so(tx: Tx, notice_id: str, now: datetime) -> bool:
    """At the claim of a `LATE_CODE` notice: does its recipient still wait? Then its line says what
    is so now. If not it goes, and `check` writes a new one when there is something to tell."""
    for agent_id, record in _records(tx).items():
        if record.get("told") == notice_id:
            if line := _line(tx, agent_id, _live(record, now)):
                tx.execute("UPDATE notifications SET subject = ? WHERE id = ?", (line, notice_id))
                return True
            del record["told"]
            _save(tx, agent_id, record, now)
    return False


def _waits(reader: Reader, agent_id: str) -> sqlite3.Row:
    row = reader.query_one(
        "SELECT count(*) AS everything, COALESCE(sum(reason != 'dm'), 0) AS n,"  # noqa: S608
        f" min(CASE WHEN reason != 'dm' THEN {_START} END) AS oldest"
        f" FROM deliveries WHERE recipient_id = ? AND {_WAITING}",
        (agent_id,),
    )
    assert row is not None
    return row


def _to_do(reader: Reader, now: datetime) -> tuple[list[str], list[str]]:
    """(records that are over, recipients to tell about)."""
    over, late, limit = [], [], _ago(now, LATE_S)
    for agent_id, record in _records(reader).items():
        waits = _waits(reader, agent_id)
        login = reader.query_one(
            "SELECT 1 FROM agent_login_state WHERE agent_id = ? AND cleared_at IS NULL", (agent_id,)
        )
        if not record or not waits["everything"] or login is not None:
            over.append(agent_id)
        elif (
            record.get("told", LOGGED) == LOGGED
            and ("told" not in record or coordinator_id(reader) is not None)
            and waits["n"]
            and max(_live(record, now).get("since", "~"), str(waits["oldest"])) <= limit
        ):
            late.append(agent_id)
    return over, late


def check(db: Database, now: datetime) -> None:
    """Once per drain read. A look that finds nothing to do writes nothing."""
    if not any(_to_do(db, now)):
        return
    with write_tx(db) as tx:
        over, late = _to_do(tx, now)
        for agent_id in over:
            _withdraw(tx, _record(tx, agent_id))
            _save(tx, agent_id, {}, now)
        for agent_id in late:
            tell(tx, agent_id, now)
