"""CL-312 step 7 (a): the time trigger "a ticket has been quiet for N minutes in <status>".

`tick` is called by the watchdog runner after its own tick. It writes without a person's request and
holds the database write lock while it works, so the WHOLE pass is bounded, not only the events:
  * ONE write transaction per tick, which `automation_run.run` then plans and applies as for every
    other event (savepoint per automation, the action caps, the never list);
  * the pass reads at most `MAX_SCAN` tickets, visits at most `MAX_PAIRS` (project, status, minutes)
    pairs (read a page at a time, in key order), handles at most `MAX_PER_TICK` events and stops
    scanning at half of `TICK_SECONDS`; the queued hooks have the other half (`tx.automation_
    deadline`; what they did not reach is offered again next tick). Whichever limit comes first
    ends the pass and the NEXT tick continues: each pair keeps its own keyset cursor and the
    starting pair moves on after EVERY visit (round robin), so a pair with more to read never holds
    the others. The cursors live in this process: after a restart the scan starts again
    from the oldest, which is harmless (the work is idempotent);
  * only projects whose automations switch is ON and only for an `on` quiet rule; never a ticket
    that is archived, Done, held, or that waits on a person (a question asked is not neglect);
  * "quiet" is the last activity of PEOPLE (`people_activity`): the newest time per source, each one
    a MAX or a LIMIT 1 on an index (migration 081), never a history, with the time checked between
    the sources of one ticket; rows `system` wrote do not count, so an automation's own trace does
    not restart the stretch. The postman's 'stalled' clock (`watchdog.last_activity_many`) is not
    touched by any of this;
  * a ticket counts against the cap only when some `on` rule of the pair matches it (the rule's
    filters) and has no run row for the stretch's event. The run row IS the evaluation and is
    durable: written by the hook for a run, a failed run and (CL-424) a rule that `stopAfter`
    kept back, so a rule never comes back every tick, and a hook that rolled back leaves none,
    so the next tick tries again;
  * an event whose hook keeps failing (or was deferred) is offered again with a growing back-off in
    ticks (2, 4 ... 64): it is never abandoned and never blocks the tickets behind it;
  * idempotent per rule, ticket and stretch: ONE `ticket.quiet` event per (ticket, status, minutes,
    last activity); a rule switched on later still runs on that event (the UNIQUE (automation,
    event) row stops a second run for the rules that already ran).
"""

import json
import logging
import sqlite3
import time
from collections import OrderedDict
from datetime import datetime, timedelta

from crewhub_loops.api.bus import Bus
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automations as rules
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.domain.watchdog import link_identity
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso, parse_iso, to_iso

log = logging.getLogger(__name__)
MAX_PER_TICK = 20  # quiet events handled per tick across all projects
MAX_SCAN = 200  # tickets read per tick across all pairs
SCAN_PER_PAIR = 100  # tickets read per (project, status, minutes) pair per visit
MAX_PAIRS = 10  # pairs visited per tick; the rotation does the rest
ACTIVITY_BATCH = 25  # tickets whose activity is read before the batch's events are handled
MAX_CHILDREN = 50  # open subtasks folded into a ticket's clock; more = the ticket is not decided
LINK_ROWS_MAX = 500  # link rows read per ticket and kind; more = the ticket is not decided
TICK_SECONDS = 1.0  # the whole tick: scanning gets the first half, the queued hooks the rest
BACKOFF_MAX = 64  # ticks
OFFERED_KEPT = 5000
SYSTEM = "system"

# which tickets a quiet rule may act on (besides its project, status and the rule itself): ONE text,
# used by the scan and by the check a waiting notice must still pass
TICKET_SCOPE = (
    "tickets.archived_at IS NULL AND tickets.held_at IS NULL AND (tickets.waiting_on_id IS NULL"
    " OR tickets.waiting_on_id NOT IN (SELECT principal_id FROM users))"
)

Pair = tuple[str, str, int]  # project id, status, minutes
PairKey = tuple[str, str, str]  # the same, minutes as the stored text (the order of the SQL)
_cursors: dict[Pair, tuple[str, str]] = {}  # the last (status_changed_at, id) read, per pair
_after: list[PairKey | None] = [None]  # the last pair visited: the next pass starts after it
_tick_no = [0]
MAX_OWED = 200  # notices kept owed; beyond it the oldest is dropped (one log line)
_limits: dict[tuple[str, str], None] = {}  # (ticket, reason) met and NOT yet said, oldest first
_said: set[tuple[str, str]] = set()  # already said AND committed by this process
_to_say: list[tuple[str, str]] = []  # inserted in the running transaction, not yet committed
# an event offered to the hook: (ticket, since, minutes, status) -> (attempts, not before tick)
_offered: OrderedDict[tuple[str, str, int, str], tuple[int, int]] = OrderedDict()


def reset() -> None:
    """Forget the cursors, the rotation and the back-offs (a restart does the same). What was
    evaluated is NOT kept here: it is the rule's run row (see `_handle`), so it survives."""
    _cursors.clear()
    _after[0] = None
    _tick_no[0] = 0
    _limits.clear()
    _said.clear()
    _to_say.clear()
    _offered.clear()


def _deadlines(start: float) -> tuple[float, float]:
    """(when scanning stops, when the queued hooks stop): one budget for the whole tick."""
    return start + TICK_SECONDS / 2, start + TICK_SECONDS


def tick(db: Database, bus: Bus | None, *, now: datetime) -> int:
    """One pass; returns how many quiet events it handled. Never raises into the watchdog."""
    try:
        scan_until, hook_until = _deadlines(time.monotonic())
        with write_tx(db, bus) as tx:
            tx.automation_deadline = hook_until  # the hook stops starting events after this
            _tick_no[0] += 1
            handled = _pass(tx, now, scan_until)
        _said.update(_to_say)  # said only once the transaction with the comment has COMMITTED
        for done in _to_say:  # ...and only then no longer owed
            _limits.pop(done, None)
        _to_say.clear()
        return handled
    except Exception:
        _to_say.clear()  # the comment was rolled back with the rest: the next tick says it again
        log.exception("automations: the quiet pass failed; it tries again next tick")
        return 0


def _pairs(tx: Tx, after: PairKey | None, limit: int) -> list[PairKey]:
    """One page of the pairs that have an `on` quiet rule, in key order, after `after`."""
    where = "" if after is None else " AND (a.project_id, a.when_from, a.when_to) > (?, ?, ?)"
    rows = tx.query(
        "SELECT a.project_id, a.when_from AS status, a.when_to AS minutes"  # noqa: S608
        " FROM automations a JOIN automation_settings s ON s.project_id = a.project_id"
        " JOIN projects p ON p.id = a.project_id"
        " WHERE a.when_type = 'quiet' AND a.state = 'on' AND a.deleted_at IS NULL"
        f" AND s.enabled = 1 AND p.archived_at IS NULL{where}"
        " GROUP BY a.project_id, a.when_from, a.when_to"
        " ORDER BY a.project_id, a.when_from, a.when_to LIMIT ?",
        (*(after or ()), limit),
    )
    return [(str(r["project_id"]), str(r["status"]), str(r["minutes"])) for r in rows]


def _rules_of(tx: Tx, pair: Pair) -> list[rules.RuleView]:
    return [
        rules._rule_view(row)
        for row in tx.query(
            "SELECT * FROM automations WHERE project_id = ? AND when_type = 'quiet'"
            " AND state = 'on' AND deleted_at IS NULL AND when_from = ? AND when_to = ?",
            (pair[0], pair[1], str(pair[2])),
        )
    ]


def _pass(tx: Tx, now: datetime, stop_at: float) -> int:
    page = _pairs(tx, _after[0], MAX_PAIRS)
    if len(page) < MAX_PAIRS:  # the end of the list: continue from its start
        page += [k for k in _pairs(tx, None, MAX_PAIRS - len(page)) if k not in page]
    scan, handled = MAX_SCAN, 0
    for key in page:
        if scan <= 0 or handled >= MAX_PER_TICK or time.monotonic() >= stop_at:
            break
        read, did = _visit(
            tx, now, (key[0], key[1], int(key[2])), min(SCAN_PER_PAIR, scan), stop_at, handled
        )
        scan -= read
        handled += did
        _after[0] = key  # round robin: the next pass starts AFTER this pair, finished or not
    _say_limits(tx)
    return handled


def _visit(
    tx: Tx, now: datetime, pair: Pair, limit: int, stop_at: float, handled: int
) -> tuple[int, int]:
    """Read up to `limit` tickets of the pair after its cursor. (tickets read, events handled)."""
    project_id, status, minutes = pair
    cutoff = now - timedelta(minutes=minutes)
    after = _cursors.get(pair, ("", ""))
    tickets = tx.query(
        "SELECT id, key, status_changed_at FROM tickets WHERE project_id = ? AND status = ?"  # noqa: S608
        f" AND {TICKET_SCOPE} AND status_changed_at <= ?"
        " AND (status_changed_at > ? OR (status_changed_at = ? AND id > ?))"
        " ORDER BY status_changed_at, id LIMIT ?",
        (project_id, status, to_iso(cutoff), after[0], after[0], after[1], limit),
    )
    if len(tickets) < limit:
        _cursors.pop(pair, None)  # the end of the pair: the next visit starts at its first ticket
    elif tickets:
        _cursors[pair] = (str(tickets[-1]["status_changed_at"]), str(tickets[-1]["id"]))
    members = _rules_of(tx, pair)
    did = 0
    for at in range(0, len(tickets), ACTIVITY_BATCH):
        batch = tickets[at : at + ACTIVITY_BATCH]
        if time.monotonic() >= stop_at:  # time is up before this batch: resume at it next visit
            _cursors[pair] = (str(batch[0]["status_changed_at"]), "")
            return at, did
        found: list[tuple[datetime, sqlite3.Row]] = []
        out_of_time: sqlite3.Row | None = None
        for ticket in batch:
            try:
                since = people_activity(tx, str(ticket["id"]), stop_at)
            except UndecidedError:  # too much to read for this one: left alone, the rest go on
                continue
            except OutOfTimeError:  # between two sources of one ticket
                out_of_time = ticket
                break
            if since is not None and since <= cutoff:
                found.append((since, ticket))
        # the tickets already found quiet are ACTED ON before anything stops: a slow ticket behind
        # them can never starve them
        quiet = sorted(found, key=lambda item: (item[0], str(item[1]["id"])))  # ties: by id
        for index, (since, ticket) in enumerate(quiet):
            if handled + did >= MAX_PER_TICK:  # not the clock: what was FOUND is acted on
                # step the cursor back to the oldest not handled (what was handled is found
                # again and costs nothing: its run rows exist)
                oldest = min(str(t["status_changed_at"]) for _, t in quiet[index:])
                _cursors[pair] = (oldest, "")
                return at + len(batch), did
            if _handle(tx, pair, members, str(ticket["id"]), str(ticket["key"]), since):
                did += 1
        if out_of_time is not None:  # resume at the ticket that ran out of time
            _cursors[pair] = (str(out_of_time["status_changed_at"]), "")
            return at + len(found), did
    return len(tickets), did


class OutOfTimeError(Exception):
    """The tick's scanning time ran out between two reads of one ticket."""


def _latest(tx: Tx, sql: str, params: tuple[object, ...]) -> datetime | None:
    row = tx.query_one(sql, params)
    return None if row is None or row[0] is None else parse_iso(str(row[0]))


class UndecidedError(Exception):
    """A ticket with more open subtasks than the bound allows: not decided (and said once)."""


def _link_clock(tx: Tx, ticket_id: str) -> datetime | None:
    """The newest FIRST add of a distinct link target (re-adding a seen target, or deleting one,
    never refreshes it), from the live links and the durable `link.added` rows together: the
    postman's rule. It is NEVER computed from a cut read: a window that drops a target's rows
    can make a recent add disappear and the ticket look quiet when it is not. So both reads are
    bounded by an index (081: `idx_links_ticket_created`, `idx_history_link_added`) and a ticket
    with more than `LINK_ROWS_MAX` rows of EITHER kind is `UndecidedError`: no quiet rule fires on
    it, and the ticket says why once (`_say_limits`)."""
    first: dict[str, datetime] = {}

    def see(identity: str, moment: datetime) -> None:
        if identity not in first or moment < first[identity]:
            first[identity] = moment

    live = tx.query(
        "SELECT type, ref, url, created_at FROM links WHERE ticket_id = ?"
        " ORDER BY created_at LIMIT ?",
        (ticket_id, LINK_ROWS_MAX + 1),
    )
    added = tx.query(
        "SELECT new, ts FROM ticket_history WHERE ticket_id = ? AND field = 'link.added'"
        " ORDER BY id LIMIT ?",
        (ticket_id, LINK_ROWS_MAX + 1),
    )
    if len(live) > LINK_ROWS_MAX or len(added) > LINK_ROWS_MAX:
        _owe((ticket_id, "links"))
        raise UndecidedError
    for r in live:
        see(link_identity(r["type"], r["ref"], r["url"]), parse_iso(str(r["created_at"])))
    for r in added:
        try:
            value = json.loads(str(r["new"]))
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            see(
                link_identity(value.get("type"), value.get("ref"), value.get("url")),
                parse_iso(str(r["ts"])),
            )
    return max(first.values()) if first else None


_LIMIT_WORDS = {
    "links": "Quiet automations cannot decide this ticket: it has more than 500 link rows.",
    "children": "Quiet automations cannot decide this ticket: it has more than 50 open subtasks.",
}


def _owe(key: tuple[str, str]) -> None:
    """A notice is owed until it has been said. The set is bounded: past `MAX_OWED` the oldest
    is dropped, with one line in the log (repeated failures cannot grow it without end)."""
    _limits.pop(key, None)
    _limits[key] = None
    while len(_limits) > MAX_OWED:
        dropped = next(iter(_limits))
        del _limits[dropped]
        log.warning("automations: too many limit notices owed; dropped the oldest (%s)", dropped[1])


def _eligible(tx: Tx, ticket_id: str) -> bool:
    """Is the ticket still one a quiet rule acts on: the project active with its automations
    switch on, an `on` quiet rule for the ticket's status, and the scan's own `TICKET_SCOPE`
    (not archived, not held, not waiting on a person)."""
    return (
        tx.query_one(
            "SELECT 1 FROM tickets JOIN projects p ON p.id = tickets.project_id"  # noqa: S608
            " JOIN automation_settings s ON s.project_id = tickets.project_id AND s.enabled = 1"
            " JOIN automations a ON a.project_id = tickets.project_id"
            " AND a.when_type = 'quiet' AND a.state = 'on' AND a.deleted_at IS NULL"
            f" AND a.when_from = tickets.status WHERE tickets.id = ? AND p.archived_at IS NULL"
            f" AND {TICKET_SCOPE} LIMIT 1",
            (ticket_id,),
        )
        is not None
    )


def _still_true(tx: Tx, ticket_id: str, reason: str) -> bool:
    """A notice that waited for a retry is said only if it is still true AND the ticket is still
    one a quiet rule acts on (rule on, ticket open and in its scope); else it is dropped."""
    if not _eligible(tx, ticket_id):
        return False
    if reason == "children":
        rows = tx.query(
            "SELECT 1 FROM tickets WHERE parent_id = ? AND status != 'done'"
            " AND archived_at IS NULL LIMIT ?",
            (ticket_id, MAX_CHILDREN + 1),
        )
        return len(rows) > MAX_CHILDREN
    live = tx.query(
        "SELECT 1 FROM links WHERE ticket_id = ? LIMIT ?", (ticket_id, LINK_ROWS_MAX + 1)
    )
    added = tx.query(
        "SELECT 1 FROM ticket_history WHERE ticket_id = ? AND field = 'link.added' LIMIT ?",
        (ticket_id, LINK_ROWS_MAX + 1),
    )
    return len(live) > LINK_ROWS_MAX or len(added) > LINK_ROWS_MAX


def _say_limits(tx: Tx) -> None:
    """A limit that was met is said ONCE on the ticket (a comment by `system`, which is not
    activity): never a silent skip. It counts as said (`_said`) only after the transaction has
    COMMITTED (`tick`); a notice that could not be written (or whose transaction failed) stays in
    `_limits` and is retried on the NEXT tick whether or not the ticket is read again; a restart
    finds the comment itself. Each comment has its own savepoint: a
    failing insert is logged and tried again next tick, and costs the rest of the pass nothing."""
    from crewhub_loops.domain.tickets import plain_doc  # noqa: PLC0415 - small helper

    for ticket_id, reason in list(_limits):
        if (ticket_id, reason) in _said or not _still_true(tx, ticket_id, reason):
            _limits.pop((ticket_id, reason), None)  # said before, or no longer so
            continue
        text = _LIMIT_WORDS[reason]
        if tx.query_one(
            "SELECT 1 FROM comments WHERE ticket_id = ? AND author_id = ? AND body_text = ?",
            (ticket_id, SYSTEM, text),
        ):
            _to_say.append((ticket_id, reason))  # already on the ticket
            continue
        tx.execute("SAVEPOINT quiet_say")
        try:
            comment_id = new_id(PREFIXES["comment"])
            tx.execute(
                "INSERT INTO comments (id, ticket_id, root_id, author_id, kind, body_json,"
                " body_text, created_at) VALUES (?, ?, ?, ?, 'normal', ?, ?, ?)",
                (
                    comment_id,
                    ticket_id,
                    comment_id,
                    SYSTEM,
                    dumps(plain_doc(text)),
                    text,
                    now_iso(),
                ),
            )
            tx.emit(
                "comment.created",
                actor_id=SYSTEM,
                ticket_id=ticket_id,
                payload={"commentId": comment_id, "parentId": None},
            )
            tx.execute("RELEASE SAVEPOINT quiet_say")
            _to_say.append((ticket_id, reason))
        except Exception:
            log.exception("automations: the limit comment could not be written; next tick")
            tx.execute("ROLLBACK TO SAVEPOINT quiet_say")
            tx.execute("RELEASE SAVEPOINT quiet_say")


def people_activity(
    tx: Tx, ticket_id: str, stop_at: float, *, children: bool = True
) -> datetime | None:
    """A ticket's last activity as PEOPLE made it (rows written by `system` do not count: an
    automation's own trace must not restart the stretch it answers): the newest time per source,
    each one read on an index with a MAX or a LIMIT 1, never a history. `OutOfTimeError` between two
    sources when `stop_at` passed. An open subtask's activity counts for its parent (a lead that
    waits on subtasks that are moving is not quiet). None: the ticket is gone.
    `UndecidedError`: more than `MAX_CHILDREN` open subtasks (the ticket is left alone and says
    so once; never answered wrongly). The postman's own
    clock (`watchdog.last_activity_many`) is not touched by any of this."""
    reads = (
        (
            "SELECT status_changed_at FROM tickets WHERE id = ?",
            (ticket_id,),
        ),
        (
            "SELECT ts FROM ticket_history WHERE ticket_id = ?"
            " AND field IN ('status', 'assignee', 'waiting_on', 'body', 'title')"
            " AND actor_id <> 'system' ORDER BY id DESC LIMIT 1",
            (ticket_id,),
        ),
        (
            "SELECT MAX(created_at) FROM comments WHERE ticket_id = ? AND kind = 'normal'"
            " AND author_id <> 'system'",
            (ticket_id,),
        ),
        (
            "SELECT MAX(edited_at) FROM comments WHERE ticket_id = ? AND kind = 'normal'"
            " AND author_id <> 'system' AND edited_at IS NOT NULL",
            (ticket_id,),
        ),
        (
            "SELECT MAX(deleted_at) FROM comments WHERE ticket_id = ? AND kind = 'normal'"
            " AND author_id <> 'system' AND deleted_at IS NOT NULL",
            (ticket_id,),
        ),
        (
            "SELECT created_at FROM ticket_progress WHERE ticket_id = ? AND agent_id <> 'system'"
            " ORDER BY id DESC LIMIT 1",
            (ticket_id,),
        ),
        (
            "SELECT MAX(bound_at) FROM attachments WHERE ticket_id = ? AND bound_at IS NOT NULL",
            (ticket_id,),
        ),
    )
    moments: list[datetime] = []
    for sql, params in reads:
        if time.monotonic() >= stop_at:
            raise OutOfTimeError
        moment = _latest(tx, sql, params)
        if moment is not None:
            moments.append(moment)
    if time.monotonic() >= stop_at:
        raise OutOfTimeError
    link = _link_clock(tx, ticket_id)
    if link is not None:
        moments.append(link)
    if not moments:
        return None
    if children:
        kids = tx.query(
            "SELECT id FROM tickets WHERE parent_id = ? AND status != 'done'"
            " AND archived_at IS NULL LIMIT ?",
            (ticket_id, MAX_CHILDREN + 1),
        )
        if len(kids) > MAX_CHILDREN:
            _owe((ticket_id, "children"))
            raise UndecidedError
        for kid in kids:
            theirs = people_activity(tx, str(kid["id"]), stop_at, children=False)
            if theirs is not None:
                moments.append(theirs)
    return max(moments)


def _handle(
    tx: Tx,
    pair: Pair,
    members: list[rules.RuleView],
    ticket_id: str,
    key: str,
    since: datetime,
) -> bool:
    """Emit the stretch's event once and queue it for the hook when a rule of the pair that
    matches this ticket has no run row for it. False: nothing to do (not counted)."""
    project_id, status, minutes = pair
    view = rules._ticket_view(tx, ticket_id)
    event_view = rules.EventView("quiet", 0, "", quiet_in=status, quiet_minutes=minutes)
    eligible = [r for r in members if rules._filter_reason(r, view, event_view) is None]
    if not eligible:
        return False
    stamp = to_iso(since)
    offered = (ticket_id, stamp, minutes, status)
    payload = {"status": status, "minutes": minutes, "since": stamp, "ticket": key}
    event = tx.query_one(
        "SELECT seq FROM events WHERE type = 'ticket.quiet' AND ticket_id = ?"
        " AND json_extract(payload, '$.since') = ? AND json_extract(payload, '$.minutes') = ?"
        " AND json_extract(payload, '$.status') = ? ORDER BY seq LIMIT 1",
        (ticket_id, stamp, minutes, status),
    )
    if event is None:
        tx.emit("ticket.quiet", actor_id=SYSTEM, ticket_id=ticket_id, payload=payload)
        _offer(offered, 0)
        return True  # `emit` queued the candidate for the hook
    # the evaluation is the rule's run row (a run, a skipped run, a failed run, or the row of a
    # rule that a `stopAfter` kept back): a rule without one for this event still has to run
    ran = {
        str(r["automation_id"])
        for r in tx.query(
            "SELECT automation_id FROM automation_runs WHERE event_seq = ?", (event["seq"],)
        )
    }
    if all(r.id in ran for r in eligible):
        _offered.pop(offered, None)
        return False
    previous = _offered.get(offered)
    if previous is not None and _tick_no[0] < previous[1]:
        return False  # offered before and not done: it waits its back-off, the tickets behind go on
    _offer(offered, 1 if previous is None else previous[0] + 1)
    tx.automation_candidates.append(
        {
            "seq": int(event["seq"]),
            "type": "ticket.quiet",
            "ticket_id": ticket_id,
            "project_id": project_id,
            "payload": payload,
        }
    )
    return True


def _offer(key: tuple[str, str, int, str], attempts: int) -> None:
    """Remember that the event went to the hook: if it comes back undone, wait 2, 4 ... 64 ticks."""
    _offered[key] = (attempts, _tick_no[0] + min(2**attempts, BACKOFF_MAX) if attempts else 0)
    _offered.move_to_end(key)
    while len(_offered) > OFFERED_KEPT:
        _offered.popitem(last=False)
