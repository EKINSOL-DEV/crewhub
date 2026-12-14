"""CL-344: a periodic check of the Planned / In Progress / Review tickets against what the lanes
really do.

`findings(reader, now)` is a pure READ: for every open ticket in those three columns it compares
the assignee, the wait-on and the last activity with the lane the assignee runs in (the lane
watch's observation, the CL-329 "needs login" rows). It reuses the lane watch's own words
(`lane_reads.label_of`: stale, session down) and the watchdog's ticket clock
(`watchdog.last_activity_many`); it adds no probe of its own.

`run_if_due` is the one writer: at most once an hour it stores the report (`meta`), and for
every finding that is NEW since the last report it posts ONE plain comment by `system` on the
ticket. It never moves a ticket, never changes an assignee or a wait: a deviation is reported, a
person (or a rule written elsewhere) decides.

A finding is only made on facts that are fresh: when the lane watch itself is silent for a host,
its lanes say nothing (the watcher's own outage has its own notice), so no lane finding is made
for them."""

import json
import logging
from datetime import datetime, timedelta
from typing import Any

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features, lane_reads, needs_login
from crewhub_loops.domain import watchdog as ticket_clock
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tickets import plain_doc
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso, parse_iso, to_iso

log = logging.getLogger(__name__)

META_KEY = "consistency_report"
INTERVAL = timedelta(hours=1)
QUIET_MIN = 30  # a lane idle this long, with a ticket silent this long, is "nobody is on it"
MAX_COMMENTS = 10  # per run; each comment is a delivery that can wake a lane
MAX_FINDINGS = 200  # a report is bounded; the line says when it was cut
SYSTEM = "system"

# code -> the sentence on the ticket (and in the report). Plain words; no screen text, no secret.
SENTENCES = {
    "no_assignee": "This ticket is In Progress but nobody is assigned to it.",
    "needs_login": (
        "{who}, who has this In Progress, needs to sign in again (Login expired): "
        "nobody is working on it."
    ),
    "lane_missing": "{who} has this In Progress but has no running lane right now.",
    "lane_limited": "{who} has this In Progress but its lane has hit a usage limit and waits.",
    "lane_quiet": (
        "{who} has this In Progress but its lane has been idle for {minutes} minutes "
        "and the ticket has been quiet as long."
    ),
    "review_answered": (
        "A person commented after this went to Review: read the comment "
        "(it may ask for more work, or approve)."
    ),
    "assignee_disabled": "{who}, who has this {column}, is switched off.",
    "waiting_on_disabled": "This ticket waits on {who}, who is switched off.",
}
COLUMN = {"planned": "Planned", "in_progress": "In Progress", "review": "In Review"}

_TICKETS = (
    "SELECT t.id, t.key, p.slug AS project, t.status, t.assignee_id, t.waiting_on_id,"
    " t.status_changed_at,"
    " a.kind AS a_kind, ag.disabled AS a_disabled, w.kind AS w_kind, wag.disabled AS w_agent_off,"
    " wu.disabled AS w_user_off"
    " FROM tickets t JOIN projects p ON p.id = t.project_id AND p.archived_at IS NULL"
    " LEFT JOIN principals a ON a.id = t.assignee_id"
    " LEFT JOIN agents ag ON ag.principal_id = t.assignee_id"
    " LEFT JOIN principals w ON w.id = t.waiting_on_id"
    " LEFT JOIN agents wag ON wag.principal_id = t.waiting_on_id"
    " LEFT JOIN users wu ON wu.principal_id = t.waiting_on_id"
    " WHERE t.archived_at IS NULL AND t.status IN ('planned', 'in_progress', 'review')"
    " ORDER BY t.key"
)


def _lanes(reader: Reader, now: datetime) -> dict[str, tuple[Any, bool]]:
    """{agent id: (its lane row, is the watcher stale for it)}; a `gone` lane is absent."""
    health = {str(h["host"]): h for h in reader.query("SELECT * FROM lane_watch_health")}
    out: dict[str, tuple[Any, bool]] = {}
    for row in reader.query("SELECT * FROM lane_observations WHERE status != 'gone'"):
        _, stale = lane_reads.label_of(row, health.get(str(row["host"])), now)
        out[str(row["name"])] = (row, stale)
    return out


def _persons_last_word(reader: Reader, ticket_id: str, since: str) -> bool:
    """The newest live comment on the ticket is a PERSON's and came after `since`."""
    row = reader.query_one(
        "SELECT p.kind FROM comments c JOIN principals p ON p.id = c.author_id"
        " WHERE c.ticket_id = ? AND c.deleted_at IS NULL AND c.kind = 'normal'"
        " ORDER BY c.created_at DESC, c.rowid DESC LIMIT 1",
        (ticket_id,),
    )
    if row is None or row["kind"] != "user":
        return False
    newer = reader.query_one(
        "SELECT 1 FROM comments c JOIN principals p ON p.id = c.author_id WHERE c.ticket_id = ?"
        " AND c.deleted_at IS NULL AND p.kind = 'user' AND c.created_at > ?",
        (ticket_id, since),
    )
    return newer is not None


def findings(reader: Reader, now: datetime) -> list[dict[str, Any]]:
    """Every deviation now, by ticket key: `{ticket, key, project, code, text}`."""
    tickets = reader.query(_TICKETS)
    activity = ticket_clock.last_activity_many(reader, [str(t["id"]) for t in tickets])
    lanes = _lanes(reader, now)
    login = needs_login.waiting_since(reader)
    out: list[dict[str, Any]] = []

    def add(t: Any, code: str, **words: object) -> None:
        text = SENTENCES[code].format(column=COLUMN[str(t["status"])], **words)
        out.append(
            {
                "ticket": str(t["id"]),
                "key": str(t["key"]),
                "project": str(t["project"]),
                "code": code,
                "text": text,
            }
        )

    for t in tickets:
        status, who = str(t["status"]), str(t["assignee_id"]) if t["assignee_id"] else None
        is_agent = t["a_kind"] == "agent"
        if is_agent and t["a_disabled"]:
            add(t, "assignee_disabled", who=who)
        if t["waiting_on_id"] and (t["w_agent_off"] or t["w_user_off"]):
            add(t, "waiting_on_disabled", who=str(t["waiting_on_id"]))
        if status == "review" and _persons_last_word(
            reader, str(t["id"]), str(t["status_changed_at"])
        ):
            add(t, "review_answered")
        if status != "in_progress":
            continue
        if who is None:
            add(t, "no_assignee")
            continue
        if not is_agent or t["a_disabled"]:
            continue
        if who in login:
            add(t, "needs_login", who=who)
            continue
        lane = lanes.get(who)
        if lane is None:
            if lanes or login:  # the lane watch has been heard from at all
                add(t, "lane_missing", who=who)
            continue
        row, stale = lane
        if stale:
            continue  # the watcher's own silence is told elsewhere; a stale lane proves nothing
        if row["signal_kind"] == "capacity":
            add(t, "lane_limited", who=who)
        elif row["status"] in ("idle", "done") and row["jobs_state"] != "positive":
            idle_min = int((now - parse_iso(str(row["status_since"]))).total_seconds() // 60)
            last = activity.get(str(t["id"]))
            quiet_min = int((now - last).total_seconds() // 60) if last else idle_min
            if idle_min >= QUIET_MIN and quiet_min >= QUIET_MIN:
                add(t, "lane_quiet", who=who, minutes=min(idle_min, quiet_min))
    return out[:MAX_FINDINGS]


def _stored(reader: Reader) -> dict[str, Any]:
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (META_KEY,))
    try:
        loaded = json.loads(str(row["value"])) if row is not None else {}
    except ValueError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def report(reader: Reader) -> dict[str, Any]:
    """The last stored report: `{at, count, line, findings}`; `at` is null before the first run."""
    stored = _stored(reader)
    raw = stored.get("findings")
    found: list[Any] = raw if isinstance(raw, list) else []
    return {
        "at": stored.get("at"),
        "count": len(found),
        "line": _line(len(found), stored.get("at")),
        "findings": found,
    }


def _line(count: int, at: object) -> str:
    if at is None:
        return "Ticket check: not run yet"
    return "Ticket check: all consistent" if count == 0 else f"Ticket check: {count} to look at"


def _comment(tx: Tx, ticket_id: str, text: str) -> None:
    comment_id = new_id(PREFIXES["comment"])
    tx.execute(
        "INSERT INTO comments (id, ticket_id, root_id, author_id, kind, body_json, body_text,"
        " created_at) VALUES (?, ?, ?, ?, 'normal', ?, ?, ?)",
        (
            comment_id,
            ticket_id,
            comment_id,
            SYSTEM,
            json.dumps(plain_doc(text), separators=(",", ":")),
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


def reset_moments(times: str, lead_min: int, now: datetime) -> list[datetime]:
    """The moments of today and yesterday (UTC) at which an extra run is due: each configured
    `HH:MM` and `lead_min` minutes before it. A bad entry is skipped, never an error."""
    out: list[datetime] = []
    for part in times.split(","):
        try:
            hour, minute = (int(x) for x in part.strip().split(":"))
            base = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        except ValueError:
            continue
        for day in (0, 1):
            moment = base - timedelta(days=day)
            out += [moment, moment - timedelta(minutes=lead_min)]
    return out


def due(last_at: str | None, now: datetime, reset_times: str, lead_min: int) -> bool:
    """Hourly, or a reset moment (or its lead) has passed since the last run."""
    if last_at is None:
        return True
    last = parse_iso(last_at)
    if now - last >= INTERVAL:
        return True
    return any(last < m <= now for m in reset_moments(reset_times, lead_min, now))


def run_if_due(
    db: Database,
    bus: Any,
    now: datetime,
    *,
    owner_user_id: str,
    force: bool = False,
    reset_times: str = "",
    reset_lead_min: int = 5,
) -> dict[str, Any] | None:
    """At most once an hour (`force` for a test or an explicit run): look, store the report,
    comment on what is NEW. Returns the report, or None when it was not due.

    The FIRST run (no report stored yet) only stores: a board with many old deviations would
    otherwise get a flood of comments, each a delivery that wakes a lane. After that a finding
    is told once; one that went away and came back is told again. At most `MAX_COMMENTS` per
    run: the rest stays untold, is counted in the log and is told by the next run.

    Comments are posted only while the global feature `consistency_comments` is `on` (default
    `off`: report only). While it is off every current finding counts as already seen, so turning
    it on comments on what is new AFTER that, never on the backlog."""
    comments_on = (
        features.global_feature_mode(db, features.CONSISTENCY_COMMENTS, owner_user_id=owner_user_id)
        == "on"
    )
    last = _stored(db)
    if not force and not due(last.get("at"), now, reset_times, reset_lead_min):
        return None
    with write_tx(db, bus) as tx:
        current = findings(tx, now)
        stored = _stored(tx)
        keys = [f"{f['ticket']}:{f['code']}" for f in current]
        if stored.get("at") is None or not comments_on:
            told = set(keys)  # report only: what is wrong is in the report, not on the tickets
        else:
            told = {k for k in stored.get("told", []) if isinstance(k, str)} & set(keys)
            fresh = [f for f, k in zip(current, keys, strict=True) if k not in told]
            for f in fresh[:MAX_COMMENTS]:
                _comment(tx, f["ticket"], f["text"])
                told.add(f"{f['ticket']}:{f['code']}")
            if len(fresh) > MAX_COMMENTS:
                log.info(
                    "consistency: %d findings wait for the next run", len(fresh) - MAX_COMMENTS
                )
        tx.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (
                META_KEY,
                json.dumps(
                    {"at": to_iso(now), "findings": current, "told": sorted(told)},
                    separators=(",", ":"),
                ),
                to_iso(now),
            ),
        )
    return report(db)
