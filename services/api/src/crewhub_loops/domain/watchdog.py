"""Stall watchdog facts and decisions (CL-27 W2a; PLAN-crewhub-loops-watchdog §1.2-§1.4, §2.3).

Everything here reads or is pure; nothing writes and nothing calls herdr. W2b adds `tick`
(persistence, CAS, caps, events) on top of these pieces.

- `last_activity(_many)`: the newest stored timestamp from an allowlist of sources (§1.2).
- `exclusions`, `candidates`: which tickets are watched at all (§1.4).
- `observe_groups`, `attends`, `verdict`: what the stored team snapshot says about a ticket's
  lead and the lead's workers (§1.3). *Ticket-scoping inference, not proof.*
- `next_unattended_since`: continuity, so that time nobody observed never counts.
- `send_block_reasons` and the fact queries behind it (§1.4).
- `decide`: the decision table (§2.3) as one pure function.
"""

import json
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

from crewhub_loops.api.bus import Bus
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delivery_wait, nudge_policy, nudge_switch, plugin_answers
from crewhub_loops.domain.common import NOT_DELIVERED, Reader, create_deliveries, load_party
from crewhub_loops.domain.coordinator import coordinator_id
from crewhub_loops.domain.deliveries import notify, notify_coordinator
from crewhub_loops.domain.features import DEPLOY, REGISTRY, WATCHDOG_NUDGE, feature_enabled
from crewhub_loops.domain.progress import (
    key_pattern,
    snapshot_is_fresh,
    worker_leads,
)
from crewhub_loops.domain.routing import SMOKE_LABEL, Route, route_stalled
from crewhub_loops.domain.shadow_tap import ShadowLost
from crewhub_loops.domain.subtasks import open_children
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import parse_iso, to_iso, utcnow

Mode = Literal["off", "observe", "nudge"]

PLANNED_AGENT_MIN = (
    30  # CL-102: the thresholds (WatchdogConfig's defaults; the notice line names them)
)
PLANNED_COORDINATOR_MIN = 120
PLANNED_WINDOW_MIN = 30


@dataclass(frozen=True)
class WatchdogConfig:
    """The thresholds of §1.5, in the units the rules are written in."""

    mode: Mode = "observe"
    interval_s: int = 120
    unattended_min: int = 10
    quiet_min: int = 20
    renudge_min: int = 30
    max_nudges: int = 2
    escalate_after_nudge_min: int = 15
    agent_cap_per_hour: int = 3
    tick_cap: int = 5
    snapshot_max_age_s: int = 300
    restart_grace_s: int = 300  # W9: a restart within this gap keeps continuity; 0 = never
    planned_agent_min: int = PLANNED_AGENT_MIN  # CL-102: in Planned this long, the agent is told
    planned_coordinator_min: int = PLANNED_COORDINATOR_MIN  # ... and this long, the coordinator
    planned_window_min: int = (
        PLANNED_WINDOW_MIN  # at most one Planned notice per recipient per this
    )
    blocker_days: int = 3  # CL-159: a blocker that did not move in this long no longer silences

    @classmethod
    def from_settings(cls, s: Settings) -> "WatchdogConfig":
        return cls(
            mode=s.watchdog_mode,
            interval_s=s.watchdog_interval_s,
            unattended_min=s.stall_unattended_min,
            quiet_min=s.stall_quiet_min,
            renudge_min=s.stall_renudge_min,
            max_nudges=s.stall_max_nudges,
            escalate_after_nudge_min=s.stall_escalate_after_nudge_min,
            agent_cap_per_hour=s.stall_agent_cap_per_hour,
            tick_cap=s.stall_tick_cap,
            snapshot_max_age_s=s.snapshot_max_age_s,
            restart_grace_s=s.watchdog_restart_grace_s,
            blocker_days=s.stall_blocker_days,
        )


# Rule 9 (the coordinator's notice `stalled_unanswered`, its line and its drain) is W3b's. W3a
# shipped this False so no such row could exist before the drain could say it; from W3b on it is
# True.
ESCALATION = True

# A grouped alert names every ticket it carries, and the coordinator's client drops a line over 400
# characters. The variable parts of the lines are clipped (notification_lines.py), which leaves room
# for this many characters of comma-joined ticket keys per message. A lead's nudge is ONE delivery
# per tick (the caps count it once): the tickets that do not fit wait for the next message, like a
# ticket with an open delivery (send block `group_full`). Attention notices, which no cap counts,
# are split into several notices instead.
KEYS_BUDGET = 220
MAX_IDS_PER_QUERY = 500
MAX_CANDIDATES = 200
MAX_OPEN_EPISODES = 200  # open episodes processed per tick, on top of the candidates (rotating)
# W9: the restart grace is this many tick intervals after a short restart. In it nothing opens and
# nothing is sent, so an attended lane has the time to show up in a snapshot taken after the
# restart. It is a budget (`watchdog_restart.grace_until`): a further restart does not renew it.
RESTART_GRACE_TICKS = 2


def _ids_json(ids: Iterable[str]) -> str:
    return json.dumps(sorted(set(ids)))


def _chunks(ids: Iterable[str]) -> Iterator[str]:
    """The distinct ids as JSON lists of at most `MAX_IDS_PER_QUERY`, for `json_each(?)`."""
    unique = sorted(set(ids))
    for start in range(0, len(unique), MAX_IDS_PER_QUERY):
        yield json.dumps(unique[start : start + MAX_IDS_PER_QUERY])


# -- last activity (§1.2) ------------------------------------------------------------------------

# The allowlist, one SELECT per source. Delivery traffic, system comments, `tickets.updated_at` and
# anything the watchdog writes (`ticket_watch`, its events, its deliveries) are not in it.
_ACTIVITY_SQL = """
WITH ids AS (SELECT value AS id FROM json_each(?))
SELECT ticket_id, MAX(ts) AS ts FROM (
    SELECT t.id AS ticket_id, t.status_changed_at AS ts FROM tickets t JOIN ids ON ids.id = t.id
    UNION ALL
    SELECT h.ticket_id, h.ts FROM ticket_history h JOIN ids ON ids.id = h.ticket_id
        WHERE h.field IN ('status', 'assignee', 'waiting_on', 'body', 'title')
    UNION ALL
    SELECT c.ticket_id, c.created_at FROM comments c JOIN ids ON ids.id = c.ticket_id
        WHERE c.kind = 'normal'
    UNION ALL
    SELECT c.ticket_id, c.edited_at FROM comments c JOIN ids ON ids.id = c.ticket_id
        WHERE c.kind = 'normal' AND c.edited_at IS NOT NULL
    UNION ALL
    SELECT c.ticket_id, c.deleted_at FROM comments c JOIN ids ON ids.id = c.ticket_id
        WHERE c.kind = 'normal' AND c.deleted_at IS NOT NULL
    UNION ALL
    SELECT p.ticket_id, p.created_at FROM ticket_progress p JOIN ids ON ids.id = p.ticket_id
    UNION ALL
    SELECT a.ticket_id, a.bound_at FROM attachments a JOIN ids ON ids.id = a.ticket_id
        WHERE a.bound_at IS NOT NULL
) GROUP BY ticket_id
"""


_GITHUB_REF = re.compile(r"^([A-Za-z0-9-]+)/([\w.-]+)#(\d+)$", re.ASCII)


def link_identity(type_: str | None, ref: str | None, url: str | None = None) -> str:
    """One identity for "the same link target" whatever way it was written (the churn rule of §1.2).

    Web targets fold http/https, lower-case the host, drop a trailing slash, the query and the
    fragment; a GitHub target also lower-cases owner and repo, and its `owner/repo#n` ref equals
    its pull URL. Other refs (Linear keys, ticket keys) compare case-insensitively per type.
    """
    kind = (type_ or "").strip().lower()
    text = (ref or "").strip()
    match = _GITHUB_REF.match(text)
    if match:
        owner, repo, number = match.groups()
        return f"https://github.com/{owner.lower()}/{repo.lower()}/pull/{int(number)}"
    candidate = text if text.lower().startswith(("http://", "https://")) else (url or "").strip()
    if candidate.lower().startswith(("http://", "https://")) and (
        kind in ("url", "github_pr") or not text
    ):
        try:
            parts = urlsplit(candidate)
            host = (parts.hostname or "").lower()
            port = f":{parts.port}" if parts.port not in (None, 80, 443) else ""
        except ValueError:
            return f"{kind}:{text.casefold() or candidate.casefold()}"
        path = parts.path.rstrip("/")
        if host == "github.com":
            segments = path.split("/")
            path = "/".join(seg.lower() if i in (1, 2) else seg for i, seg in enumerate(segments))
        return f"https://{host}{port}{path}"
    return f"{kind}:{text.casefold()}"


def _link_activity(reader: Reader, chunk: str) -> dict[str, datetime]:
    """Per ticket: the newest of the *first* adds of each distinct link target, from live links and
    the durable `link.added` history together. Re-adding a seen target, or deleting one, never
    refreshes it; a genuinely new target does."""
    first: dict[tuple[str, str], datetime] = {}

    def see(ticket_id: str, identity: str, ts: str) -> None:
        moment = parse_iso(ts)
        key = (ticket_id, identity)
        if key not in first or moment < first[key]:
            first[key] = moment

    for r in reader.query(
        "SELECT ticket_id, type, ref, url, created_at FROM links"
        " WHERE ticket_id IN (SELECT value FROM json_each(?))",
        (chunk,),
    ):
        see(str(r["ticket_id"]), link_identity(r["type"], r["ref"], r["url"]), str(r["created_at"]))
    for r in reader.query(
        "SELECT ticket_id, new, ts FROM ticket_history WHERE field = 'link.added'"
        " AND ticket_id IN (SELECT value FROM json_each(?))",
        (chunk,),
    ):
        try:
            value = json.loads(str(r["new"]))
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            identity = link_identity(value.get("type"), value.get("ref"), value.get("url"))
            see(str(r["ticket_id"]), identity, str(r["ts"]))
    out: dict[str, datetime] = {}
    for (ticket_id, _), moment in first.items():
        if ticket_id not in out or moment > out[ticket_id]:
            out[ticket_id] = moment
    return out


def _own_activity(reader: Reader, ids: Iterable[str]) -> dict[str, datetime]:
    out: dict[str, datetime] = {}
    for chunk in _chunks(ids):
        for r in reader.query(_ACTIVITY_SQL, (chunk,)):
            out[str(r["ticket_id"])] = parse_iso(str(r["ts"]))
        for ticket_id, moment in _link_activity(reader, chunk).items():
            if ticket_id in out and moment > out[ticket_id]:
                out[ticket_id] = moment
    return out


def last_activity_many(reader: Reader, ids: Iterable[str]) -> dict[str, datetime]:
    """Newest allowlisted timestamp per ticket id (unknown ids are absent). A deleted comment keeps
    its timestamps, so the clock never moves back.

    A parent's clock is the newest of its own and its OPEN subtasks' (CL-111 S3): a lead that waits
    on subtasks that are moving is not quiet. A Done, rejected or archived subtask no longer counts;
    a subtask has no subtasks, so there is one level to fold."""
    wanted = sorted(set(ids))
    out = _own_activity(reader, wanted)
    children = open_children(reader, [i for i in wanted if i in out])
    if children:
        theirs = _own_activity(reader, [str(c["id"]) for rows in children.values() for c in rows])
        for parent_id, rows in children.items():
            for c in rows:
                moment = theirs.get(str(c["id"]))
                if moment is not None and moment > out[parent_id]:
                    out[parent_id] = moment
    return out


def last_activity(reader: Reader, ticket_id: str) -> datetime:
    """The pure single-ticket form; `KeyError` for an unknown ticket."""
    return last_activity_many(reader, [ticket_id])[ticket_id]


# -- who is watched (§1.4) -----------------------------------------------------------------------

# `blocked_by` counts only a relation a PERSON created (T64): an agent that adds a blocker to its
# own ticket stays watched; the relation still shows as Blocked everywhere else.
EXCLUSION_REASONS = (
    "not_in_progress",
    "archived",
    "project_archived",
    "no_lead",
    "waiting_on_human",
    "parked",
    "blocked_by",
    "awaiting_deploy",
    "smoke",
    "held",
)

# The conditions that do not depend on the ticket being In progress, shared with the Planned rule
# (CL-102): a person is waited on, an endorsed blocker is open (below), the smoke label.
_WAITING_ON_HUMAN = (
    "EXISTS (SELECT 1 FROM principals w WHERE w.id = t.waiting_on_id AND w.kind = 'user')"
)
# CL-159: the watchdog's "blocked by": an open blocker silences the ticket when the relation was
# made by a person, or by a lead agent that is NOT the blocked ticket's own assignee (nobody hides
# its own standstill). It silences only while the blocker's chain is healthy (`unhealthy_blocked`).
# CL-766: the Planned rule takes the same endorsement (it was a person's relation only), without
# the chain-health condition, which the Planned rule never had.
_BLOCKED_ENDORSED = (
    "EXISTS (SELECT 1 FROM ticket_relations r JOIN tickets b ON b.id = r.blocker_id"
    " JOIN principals c ON c.id = r.created_by"
    " LEFT JOIN agents ca ON ca.principal_id = c.id"
    " WHERE r.blocked_id = t.id AND {NOT_DELIVERED}"
    " AND (c.kind = 'user' OR (c.kind = 'agent' AND ca.role = 'lead' AND ca.disabled = 0"
    " AND c.id IS NOT t.assignee_id)))"
).replace("{NOT_DELIVERED}", NOT_DELIVERED)
_SMOKE_LABELLED = (
    "EXISTS (SELECT 1 FROM ticket_labels tl JOIN labels l ON l.id = tl.label_id"
    " WHERE tl.ticket_id = t.id AND l.name = 'smoke')"
)
# A subtask is hidden with its root (CL-111 S3): a smoke or archived root hides its family.
_ROOT_SMOKE = _SMOKE_LABELLED.replace("tl.ticket_id = t.id", "tl.ticket_id = t.parent_id")

# A subtask of a HELD parent is held with it (CL-111 S3): ONE predicate for stall detection, the
# send-time revalidation and the Planned rule.
_HELD_FAMILY = (
    "t.parent_id IS NOT NULL AND EXISTS (SELECT 1 FROM tickets pr WHERE pr.id = t.parent_id"
    " AND pr.held_at IS NOT NULL)"
)
# The label says "waiting for the deploy" only where the project has Deploy on; elsewhere nobody
# rolls the ticket out from here, so it stays watched.
_DEPLOY_ON = "t.project_id IN (SELECT value FROM json_each(:deploying))"
_EXCLUSION_CASE = """CASE
    WHEN t.status != 'in_progress' THEN 'not_in_progress'
    WHEN t.archived_at IS NOT NULL THEN 'archived'
    WHEN t.parent_id IS NOT NULL AND EXISTS (SELECT 1 FROM tickets pr WHERE pr.id = t.parent_id
                                             AND pr.archived_at IS NOT NULL) THEN 'archived'
    WHEN p.archived_at IS NOT NULL THEN 'project_archived'
    WHEN NOT EXISTS (SELECT 1 FROM agents a JOIN principals ap ON ap.id = a.principal_id
                     WHERE a.principal_id = t.assignee_id AND a.role = 'lead' AND a.disabled = 0
                       AND a.external = 0 AND ap.kind = 'agent') THEN 'no_lead'
    WHEN {WAITING_ON_HUMAN}
        THEN 'waiting_on_human'
    WHEN t.parked_until IS NOT NULL AND t.parked_until > :park_now THEN 'parked'
    WHEN {BLOCKED_ENDORSED} AND t.id NOT IN (SELECT value FROM json_each(:unhealthy))
        THEN 'blocked_by'
    WHEN EXISTS (SELECT 1 FROM ticket_labels tl JOIN labels l ON l.id = tl.label_id
                 WHERE tl.ticket_id = t.id AND l.id = 'lb_awaiting_deploy')
        AND {DEPLOY_ON} THEN 'awaiting_deploy'
    WHEN {SMOKE_LABELLED} THEN 'smoke'
    WHEN t.parent_id IS NOT NULL AND {ROOT_SMOKE} THEN 'smoke'
    WHEN {HELD_FAMILY} THEN 'held'
END"""
_EXCLUSION_CASE = (
    _EXCLUSION_CASE.replace("{WAITING_ON_HUMAN}", _WAITING_ON_HUMAN)
    .replace("{BLOCKED_ENDORSED}", _BLOCKED_ENDORSED)
    .replace("{SMOKE_LABELLED}", _SMOKE_LABELLED)
    .replace("{ROOT_SMOKE}", _ROOT_SMOKE)
    .replace("{HELD_FAMILY}", _HELD_FAMILY)
    .replace("{DEPLOY_ON}", _DEPLOY_ON)
)

# in `meta`: the first tick with that rule, and the last one while Deploy was on by default
LABEL_WATCHED_SINCE = "watchdog_label_watched_since"
DEPLOY_DEFAULT_ON = "watchdog_deploy_default_on"


def _deploying(reader: Reader) -> str:
    """The projects with Deploy on, asked as the button asks it (the default included), as JSON.
    Only those with a labelled ticket In progress: for no other project does it matter."""
    found = reader.query(
        "SELECT DISTINCT t.project_id FROM tickets t JOIN ticket_labels tl ON tl.ticket_id = t.id"
        " WHERE t.status = 'in_progress' AND tl.label_id = 'lb_awaiting_deploy'"
    )
    ids = [str(r["project_id"]) for r in found]
    return json.dumps([i for i in ids if feature_enabled(reader, i, DEPLOY)])


def _watched_again(tx: Tx, ids: Iterable[str], now: datetime) -> dict[str, datetime]:
    """The tickets of `ids` with the label in a project without Deploy, and since when they are
    watched: the first tick that watched them at all, or the moment Deploy was switched off. What
    was quiet before that was never watched, so it does not count and nothing is told at once."""
    tx.execute(
        "INSERT OR IGNORE INTO meta (key, value, updated_at) VALUES (?, ?, ?)",
        (LABEL_WATCHED_SINCE, to_iso(now), to_iso(now)),
    )
    if REGISTRY[DEPLOY].default:
        tx.execute(
            "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES (?, ?, ?)",
            (DEPLOY_DEFAULT_ON, to_iso(now), to_iso(now)),
        )
    moments = {
        str(r["key"]): parse_iso(str(r["value"]))
        for r in tx.query(
            "SELECT key, value FROM meta WHERE key IN (?, ?)",
            (LABEL_WATCHED_SINCE, DEPLOY_DEFAULT_ON),
        )
    }
    first = moments[LABEL_WATCHED_SINCE]
    no_row = max(moments.values())  # no switch of its own: off since the default is off
    out: dict[str, datetime] = {}
    for chunk in _chunks(ids):
        for r in tx.query(
            "SELECT t.id, (SELECT f.updated_at FROM project_features f"  # noqa: S608
            " WHERE f.project_id = t.project_id AND f.key = :deploy) AS off_since"
            " FROM tickets t JOIN ticket_labels tl ON tl.ticket_id = t.id"
            " WHERE t.id IN (SELECT value FROM json_each(:ids))"
            f" AND tl.label_id = 'lb_awaiting_deploy' AND NOT {_DEPLOY_ON}",
            {"deploy": DEPLOY, "ids": chunk, "deploying": _deploying(tx)},
        ):
            off = _opt(r["off_since"])
            out[str(r["id"])] = no_row if off is None else max(first, off)
    return out


MAX_CHAIN = 12  # hops down a chain of blockers the health check looks (never the whole graph)


def unhealthy_blocked(
    reader: Reader, now: datetime, cfg: WatchdogConfig, seeds: Iterable[str] | None = None
) -> set[str]:
    """CL-159: the tickets whose open blockers do NOT silence the stalled check, as a standstill
    must stay visible somewhere in a chain. A blocker is unhealthy when it is itself stalled (an
    open episode), when it has not moved for `cfg.blocker_days`, or when one of ITS open blockers is
    unhealthy (A blocked by B blocked by C, C stalled: B and A count again). The chain follows every
    open relation, whoever made it: a stalled ticket is a standstill whoever linked it.

    The graph is read level by level from `seeds` (the blocked tickets asked about; `None` = every
    blocked ticket), one query per level and at most `MAX_CHAIN` levels, so the work is that of the
    neighbourhood asked about, never of the whole table; each ticket is visited once (a stored
    cycle ends). A blocker beyond `MAX_CHAIN` hops is not looked at. Returns the BLOCKED tickets
    that have an unhealthy blocker."""
    open_sql = (
        "SELECT r.blocked_id, r.blocker_id FROM ticket_relations r"  # noqa: S608
        " JOIN tickets b ON b.id = r.blocker_id WHERE " + NOT_DELIVERED
    )
    level_sql = open_sql + " AND r.blocked_id IN (SELECT value FROM json_each(?))"  # noqa: S608
    blockers: dict[str, list[str]] = {}
    if seeds is None:
        for r in reader.query(open_sql):
            blockers.setdefault(str(r["blocked_id"]), []).append(str(r["blocker_id"]))
        seed_ids = set(blockers)
    else:
        seed_ids = {str(i) for i in seeds}
        frontier = set(seed_ids)
        seen: set[str] = set()
        for _ in range(MAX_CHAIN):
            frontier -= seen
            if not frontier:
                break
            seen |= frontier
            nxt: set[str] = set()
            for chunk in _chunks(frontier):
                for r in reader.query(level_sql, (chunk,)):
                    blockers.setdefault(str(r["blocked_id"]), []).append(str(r["blocker_id"]))
                    nxt.add(str(r["blocker_id"]))
            frontier = nxt
    if not blockers:
        return set()
    involved = sorted(set(blockers) | {b for bs in blockers.values() for b in bs})
    stalled = {
        str(w["ticket_id"])
        for chunk in _chunks(involved)
        for w in reader.query(
            "SELECT ticket_id FROM ticket_watch WHERE state IS NOT NULL"
            " AND ticket_id IN (SELECT value FROM json_each(?))",
            (chunk,),
        )
    }
    limit = now - timedelta(days=cfg.blocker_days)
    old = {tid for tid, ts in last_activity_many(reader, involved).items() if ts < limit}
    # a ticket is unhealthy when it, or anything it waits on, is stalled or idle: one pass backwards
    # from the stalled and idle ones along the relations
    waiters: dict[str, list[str]] = {}
    for blocked, bs in blockers.items():
        for blocker in bs:
            waiters.setdefault(blocker, []).append(blocked)
    bad = set(stalled | old)
    todo = list(bad)
    while todo:
        for waiter in waiters.get(todo.pop(), ()):
            if waiter not in bad:
                bad.add(waiter)
                todo.append(waiter)
    return {blocked for blocked in seed_ids if any(b in bad for b in blockers.get(blocked, ()))}


def exclusions(
    reader: Reader,
    ids: Iterable[str],
    *,
    now: datetime | None = None,
    cfg: WatchdogConfig | None = None,
    unhealthy: set[str] | None = None,
) -> dict[str, str | None]:
    """Why each ticket is not watched (one of `EXCLUSION_REASONS`), `None` when it is a candidate.
    The first matching reason in the order of the tuple wins. `now` is the tick's clock: a park is
    in force while its end is after it (the SQL never reads the clock). `unhealthy` is the tick's
    own `unhealthy_blocked` (built once for the tick); without it the chains of `ids` are read."""
    wanted = sorted(set(ids))
    if not wanted:
        return {}
    at = now or datetime.now(tz=UTC)
    health = (
        unhealthy
        if unhealthy is not None
        else unhealthy_blocked(reader, at, cfg or WatchdogConfig(), wanted)
    )
    marked, deploying = json.dumps(sorted(health)), _deploying(reader)
    out: dict[str, str | None] = {}
    for chunk in _chunks(wanted):
        for r in reader.query(
            f"SELECT t.id, {_EXCLUSION_CASE} AS reason FROM tickets t"  # noqa: S608
            " JOIN projects p ON p.id = t.project_id"
            " WHERE t.id IN (SELECT value FROM json_each(:ids))",
            {
                "ids": chunk,
                "park_now": to_iso(at),
                "unhealthy": marked,
                "deploying": deploying,
            },
        ):
            out[str(r["id"])] = None if r["reason"] is None else str(r["reason"])
    return out


def candidates(
    reader: Reader,
    limit: int = MAX_CANDIDATES,
    *,
    now: datetime | None = None,
    cfg: WatchdogConfig | None = None,
    unhealthy: set[str] | None = None,
) -> list[sqlite3.Row]:
    """In-progress tickets that are not excluded, at most `limit` (1..200). They rotate: the ones
    evaluated longest ago come first (`ticket_watch.observed_at` ascending, never-seen first, then
    the oldest entry into In progress): every candidate is visited, even with more than `limit`."""
    if not 1 <= limit <= MAX_CANDIDATES:
        raise ValueError(f"limit must be 1..{MAX_CANDIDATES}")
    at = now or datetime.now(tz=UTC)
    health = (
        unhealthy
        if unhealthy is not None
        else unhealthy_blocked(reader, at, cfg or WatchdogConfig())
    )
    return reader.query(
        "SELECT t.* FROM tickets t JOIN projects p ON p.id = t.project_id"  # noqa: S608
        " LEFT JOIN ticket_watch w ON w.ticket_id = t.id"
        f" WHERE t.status = 'in_progress' AND {_EXCLUSION_CASE} IS NULL"
        " ORDER BY w.observed_at IS NOT NULL, w.observed_at, t.status_changed_at, t.id"
        " LIMIT :limit",
        {
            "limit": limit,
            "park_now": to_iso(at),
            "unhealthy": json.dumps(sorted(health)),
            "deploying": _deploying(reader),
        },
    )


def open_episodes(reader: Reader, limit: int = MAX_OPEN_EPISODES) -> list[sqlite3.Row]:
    """Open states (`ticket_watch.state`), at most `limit`, so a tick's work under the write lock is
    bounded whatever the table holds. They rotate like the candidates: the ones evaluated longest
    ago first (never-evaluated first: a reset clears `observed_at`), and every visit stamps
    `observed_at` (`_observe`), so every open episode is reached and resolved, `limit` per tick."""
    if limit < 1:
        raise ValueError("limit must be >= 1")
    return reader.query(
        "SELECT * FROM ticket_watch WHERE state IS NOT NULL"
        " ORDER BY observed_at IS NOT NULL, observed_at, ticket_id LIMIT ?",
        (limit,),
    )


# -- attending (§1.3) ----------------------------------------------------------------------------

KNOWN_STATUSES = frozenset({"working", "idle", "done", "blocked"})


@dataclass(frozen=True)
class Member:
    """One lane of a ticket's group, from the stored snapshot."""

    name: str
    status: str
    pane: str | None
    keys: frozenset[str]  # ticket keys named in its status line
    is_lead: bool


@dataclass(frozen=True)
class Group:
    """The assignee lead and its workers as the snapshot shows them, or why it cannot say."""

    lead: str
    session: str | None = None
    pane: str | None = None  # the lead's own pane
    members: tuple[Member, ...] = ()
    unavailable: str | None = None  # a reason code; then no verdict is drawn


def _lead_sessions(reader: Reader, leads: Sequence[str]) -> dict[str, str]:
    return {
        str(r["principal_id"]): str(r["herdr_session"])
        for chunk in _chunks(leads)
        for r in reader.query(
            "SELECT principal_id, herdr_session FROM agents"
            " WHERE principal_id IN (SELECT value FROM json_each(?))",
            (chunk,),
        )
    }


def observe_groups(
    reader: Reader, leads: Iterable[str], *, now: datetime, cfg: WatchdogConfig
) -> dict[str, Group]:
    """One `Group` per lead. Unavailable (a reason code, no verdict) when the snapshot is missing,
    stale or has a negative age, the lead's session or lane is absent, or a member is `unknown`."""
    wanted = sorted(set(leads))
    if not wanted:
        return {}

    def none(reason: str) -> dict[str, Group]:
        return {lead: Group(lead, unavailable=reason) for lead in wanted}

    row = reader.query_one("SELECT ts, received_at, payload FROM team_snapshot WHERE id = 1")
    if row is None:
        return none("snapshot_missing")
    try:
        age = now - parse_iso(str(row["received_at"] or row["ts"]))
    except ValueError:  # the empty ts of "never reported"
        return none("snapshot_missing")
    if not snapshot_is_fresh(age, timedelta(seconds=cfg.snapshot_max_age_s)):
        return none("snapshot_stale")
    sessions = json.loads(str(row["payload"])).get("sessions", [])
    by_session = {str(s.get("name")): s for s in sessions}
    homes = _lead_sessions(reader, wanted)
    maps = worker_leads(reader, ([str(a["name"]) for a in s.get("agents", [])] for s in sessions))
    workers = {str(s.get("name")): m for s, m in zip(sessions, maps, strict=True)}
    pattern = key_pattern(str(r["key"]) for r in reader.query("SELECT key FROM projects"))

    out: dict[str, Group] = {}
    for lead in wanted:
        session = homes.get(lead)
        if session is None:
            out[lead] = Group(lead, unavailable="lead_unregistered")
            continue
        snap = by_session.get(session)
        if snap is None:
            out[lead] = Group(lead, session=session, unavailable="session_missing")
            continue
        members: list[Member] = []
        lane = None
        for a in snap.get("agents", []):
            name = str(a["name"])
            if name != lead and workers.get(session, {}).get(name) != lead:
                continue
            line = str(a.get("contextLine") or "")
            member = Member(
                name=name,
                status=str(a.get("status")),
                pane=None if a.get("paneId") is None else str(a["paneId"]),
                keys=frozenset(pattern.findall(line)) if pattern else frozenset(),
                is_lead=name == lead,
            )
            members.append(member)
            if member.is_lead:
                lane = member
        if lane is None:
            out[lead] = Group(lead, session=session, unavailable="lane_missing")
        elif any(m.status not in KNOWN_STATUSES for m in members):
            out[lead] = Group(lead, session, lane.pane, tuple(members), "member_unknown")
        else:
            out[lead] = Group(lead, session, lane.pane, tuple(members))
    return out


def open_ticket_keys(reader: Reader, leads: Iterable[str]) -> dict[str, frozenset[str]]:
    """Keys of each lead's open tickets: assigned to it, not Done, not archived."""
    wanted = sorted(set(leads))
    out: dict[str, set[str]] = {lead: set() for lead in wanted}
    for chunk in _chunks(wanted):
        for r in reader.query(
            "SELECT assignee_id, key FROM tickets WHERE status != 'done' AND archived_at IS NULL"  # noqa: S608
            " AND assignee_id IN (SELECT value FROM json_each(?))",
            (chunk,),
        ):
            out[str(r["assignee_id"])].add(str(r["key"]))
    return {lead: frozenset(keys) for lead, keys in out.items()}


def attends(member: Member, ticket_key: str, open_keys: frozenset[str]) -> bool:
    """A working worker (`<stem>-*`) always attends its lead's tickets (amendment 3b: a busy
    short-lived worker never produces a notice). The lead itself attends when it is `working` and
    its status line names T's key, or names none of its open tickets (no key, or only other
    people's keys): the conservative fallback, a keyless working lead attends every ticket."""
    if member.status != "working":
        return False
    if not member.is_lead:
        return True
    return ticket_key in member.keys or not (member.keys & open_keys)


VerdictKind = Literal["unavailable", "attended", "attention", "unattended"]


@dataclass(frozen=True)
class Verdict:
    kind: VerdictKind
    reason: str | None = None  # the unavailable reason


def verdict(group: Group, ticket_key: str, open_keys: frozenset[str]) -> Verdict:
    """§1.3: unavailable > attended > attention (nobody working, a member blocked) > unattended
    (every member idle/done, or members working but none attends T)."""
    if group.unavailable is not None:
        return Verdict("unavailable", group.unavailable)
    if any(attends(m, ticket_key, open_keys) for m in group.members):
        return Verdict("attended")
    statuses = {m.status for m in group.members}
    if "working" not in statuses and "blocked" in statuses:
        return Verdict("attention")
    return Verdict("unattended")


def next_unattended_since(
    prev_unattended_since: datetime | None,
    *,
    prev_session: str | None,
    prev_pane: str | None,
    prev_assignee: str | None,
    session: str | None,
    pane: str | None,
    assignee: str,
    kind: VerdictKind,
    now: datetime,
    first_tick: bool = False,
    clock_jumped: bool = False,
    run_gap: bool = False,
) -> datetime | None:
    """Continuity (§1.3). `None` = attended or reset. A reset happens when the watchdog's own run
    continuity broke (`first_tick`: a start that is not a short restart, see `short_restart`;
    `clock_jumped`; `run_gap`: see `run_gap_exceeded`), on a reassignment or a change of the
    lead's session or pane, and while monitoring is unavailable. It is set to `now` at the first
    unattended observation after a reset. A ticket that rotation skipped for a few ticks keeps
    its `unattended_since`: the gap is the watchdog's, not the ticket's.

    A reset must reach every ticket, not only the ones the resetting tick visited: `tick` clears
    the continuity columns of all `ticket_watch` rows in the same transaction (`_reset_continuity`),
    so a ticket that rotation skips starts over from `None` when it is next visited. Nothing here
    compares timestamps to decide that: a clock that jumped backwards would defeat it."""
    if kind != "unattended":
        return None
    reset = (
        first_tick
        or clock_jumped
        or run_gap
        or prev_unattended_since is None
        or prev_assignee != assignee
        or prev_session != session
        or prev_pane != pane
    )
    return now if reset else prev_unattended_since


def run_gap_exceeded(reader: Reader, now: datetime, cfg: WatchdogConfig) -> bool:
    """The watchdog itself missed ticks: its last completed run (any outcome but `error`) is older
    than 3 x the interval. Time nobody observed must not count, so every ticket's continuity
    resets. This is the run's continuity (`watchdog_runs`), not a ticket's: rotation skips tickets
    on purpose."""
    row = reader.query_one(
        "SELECT started_at FROM watchdog_runs WHERE outcome != 'error' ORDER BY id DESC LIMIT 1"
    )
    if row is None:
        return False  # never ran: the first tick after a start resets anyway
    return now - parse_iso(str(row["started_at"])) > timedelta(seconds=3 * cfg.interval_s)


def short_restart(reader: Reader, now: datetime, cfg: WatchdogConfig) -> bool:
    """W9: the first tick after a start follows a run that COMMITTED at most
    `restart_grace_s` ago (a deploy). Then `ticket_watch` is what that run observed and the gap
    is short enough to count as observed: continuity stays. Anything else does not qualify: no
    run yet, a last run that failed (`error`: what it saw is unknown), a gap over the window
    (missed ticks) or a clock that moved backwards."""
    if cfg.restart_grace_s <= 0:
        return False
    last = reader.query_one(
        "SELECT started_at, outcome FROM watchdog_runs ORDER BY id DESC LIMIT 1"
    )
    if last is None or last["outcome"] == "error":
        return False
    gap = now - parse_iso(str(last["started_at"]))
    return timedelta(0) <= gap <= timedelta(seconds=cfg.restart_grace_s)


def grace_window(cfg: WatchdogConfig) -> timedelta:
    return timedelta(seconds=RESTART_GRACE_TICKS * cfg.interval_s)


def note_start(tx: Tx, now: datetime, cfg: WatchdogConfig, *, kept: bool) -> None:
    """W9: write down a start (the first committed tick of a process). A short restart (`kept`)
    opens a grace window of `grace_window`, unless it belongs to a chain of restarts: a window
    was opened before and the start before this one is at most `restart_grace_s` old. A restart
    in a chain keeps the `grace_until` and the `chain_started_at` it found: both holds
    (`restart_hold`) are anchored to the chain's FIRST restart, so restarting again and again,
    however fast, cannot hold the watchdog back for longer than one window. A start that cleared
    the continuity has no grace: nothing it could open is older than the start itself."""
    row = tx.query_one(
        "SELECT started_at, chain_started_at, grace_until FROM watchdog_restart WHERE id = 1"
    )
    until: str | None = None
    anchor = to_iso(now)
    if kept:
        since = None if row is None else now - parse_iso(str(row["started_at"]))
        chained = (
            row is not None
            and since is not None
            and row["grace_until"] is not None
            and timedelta(0) <= since <= timedelta(seconds=cfg.restart_grace_s)
        )
        if chained and row is not None:
            until, anchor = str(row["grace_until"]), str(row["chain_started_at"])
        else:
            until = to_iso(now + grace_window(cfg))
    tx.execute(
        "INSERT INTO watchdog_restart (id, started_at, kept, chain_started_at, grace_until)"
        " VALUES (1, ?, ?, ?, ?)"
        " ON CONFLICT (id) DO UPDATE SET started_at = excluded.started_at,"
        " kept = excluded.kept, chain_started_at = excluded.chain_started_at,"
        " grace_until = excluded.grace_until",
        (to_iso(now), int(kept), anchor, until),
    )


def restart_hold(reader: Reader, now: datetime) -> str | None:
    """W9: why nothing may open or be sent in this tick after a short restart, or None.
    `grace`: the grace window is not over. `snapshot`: the stored snapshot was received before the
    chain's first restart (or at that very moment), so it cannot say who is attended now; a lane
    may have come back since. The boundary is the chain's first restart, not the last one: a
    boundary that moved with every restart would hold a process that restarts faster than it
    ticks for ever. Once the window is over, any snapshot newer than the chain's start counts. A
    snapshot that stays older than that turns stale and then monitoring is unavailable
    (`snapshot_problem`), so this hold is bounded too."""
    row = reader.query_one(
        "SELECT chain_started_at, kept, grace_until FROM watchdog_restart WHERE id = 1"
    )
    if row is None or not row["kept"]:
        return None
    if row["grace_until"] is not None and now < parse_iso(str(row["grace_until"])):
        return "grace"
    snap = reader.query_one("SELECT ts, received_at FROM team_snapshot WHERE id = 1")
    if snap is None:
        return "snapshot"
    try:
        received = parse_iso(str(snap["received_at"] or snap["ts"]))
    except ValueError:
        return "snapshot"
    return "snapshot" if received <= parse_iso(str(row["chain_started_at"])) else None


# -- send_blocked (§1.4) -------------------------------------------------------------------------

OPEN_DELIVERY_STATES = ("pending", "claimed", "uncertain")


def open_delivery_tickets(reader: Reader, ids: Iterable[str]) -> set[str]:
    """Tickets with a delivery still in `pending`/`claimed`/`uncertain` (any reason). Not one that
    waits long for a recipient that is in the way (CL-925): that may last for days."""
    waits = json.dumps(delivery_wait.outwaited(reader, utcnow()))
    marks = ", ".join("?" for _ in OPEN_DELIVERY_STATES)
    found: set[str] = set()
    for chunk in _chunks(ids):
        for r in reader.query(
            f"SELECT DISTINCT ticket_id FROM deliveries WHERE state IN ({marks})"  # noqa: S608
            " AND ticket_id IS NOT NULL AND ticket_id IN (SELECT value FROM json_each(?))"
            " AND id NOT IN (SELECT value FROM json_each(?))",
            (*OPEN_DELIVERY_STATES, chunk, waits),
        ):
            found.add(str(r["ticket_id"]))
        # a grouped nudge (CL-76) is one delivery on its owner ticket; the other tickets it carries
        # are attached through `ticket_watch.delivery_id`
        for r in reader.query(
            "SELECT w.ticket_id FROM ticket_watch w JOIN deliveries d ON d.id = w.delivery_id"  # noqa: S608
            f" WHERE d.state IN ({marks}) AND w.ticket_id IN (SELECT value FROM json_each(?))"
            " AND d.id NOT IN (SELECT value FROM json_each(?))",
            (*OPEN_DELIVERY_STATES, chunk, waits),
        ):
            found.add(str(r["ticket_id"]))
    return found


def stall_nudges_since(reader: Reader, since: datetime) -> dict[str, int]:
    """Stall nudges per recipient created since `since` (an `obsolete` one was never sent)."""
    return {
        str(r["recipient_id"]): int(r["n"])
        for r in reader.query(
            "SELECT recipient_id, count(*) AS n FROM deliveries"
            " WHERE ticket_id IS NOT NULL AND reason = 'stalled' AND state != 'obsolete'"
            " AND created_at >= ?"
            " GROUP BY recipient_id",
            (to_iso(since),),
        )
    }


def send_block_reasons(
    *,
    open_delivery: bool,
    last_stall_nudge_at: datetime | None,
    agent_nudges_last_hour: int,
    tick_nudges: int,
    now: datetime,
    cfg: WatchdogConfig,
    joins_group: bool = False,
    group_full: bool = False,
) -> tuple[str, ...]:
    """Why a nudge must wait; empty = free to send (the rules are `nudge_policy`'s, pure; this
    only hands them the caps of the configuration)."""
    return nudge_policy.send_block_reasons(
        open_delivery=open_delivery,
        last_stall_nudge_at=last_stall_nudge_at,
        agent_nudges_last_hour=agent_nudges_last_hour,
        tick_nudges=tick_nudges,
        now=now,
        agent_cap_per_hour=cfg.agent_cap_per_hour,
        tick_cap=cfg.tick_cap,
        joins_group=joins_group,
        group_full=group_full,
    )


# -- the decision table (§2.3) -------------------------------------------------------------------

Action = Literal["none", "resume", "onset_attention", "onset_stalled", "nudge", "escalate"]
Resolution = Literal["activity", "attending", "excluded", "reassigned"]


@dataclass(frozen=True)
class Facts:
    """Everything `decide` needs for one ticket (W2b fills it from the queries, `ticket_watch`)."""

    now: datetime
    cfg: WatchdogConfig
    verdict: Verdict
    last_activity: datetime
    state: Literal["stalled", "attention"] | None = None
    excluded: str | None = None
    reassigned: bool = False
    unattended_since: datetime | None = None
    detected_at: datetime | None = None
    nudges: int = 0
    last_nudge_at: datetime | None = None
    nudge_delivery_state: str | None = None
    nudge_delivery_updated_at: datetime | None = None
    escalated: bool = False
    send_blocked: bool = False


@dataclass(frozen=True)
class Decision:
    """`nudge` on an `onset_stalled`: the nudge goes out in the onset tick (shares its event)."""

    action: Action = "none"
    resolution: Resolution | None = None
    nudge: bool = False


NONE = Decision()


def _last_nudge_at(w: sqlite3.Row | None, waited: sqlite3.Row | None) -> datetime | None:
    """`waited`: the delivery of a nudge that can have waited for the plugin that decides. The time
    to the next one then starts when it went, not when it was made."""
    made = _opt(None if w is None else w["last_nudge_at"])
    if made is None or waited is None or waited["state"] not in ("forwarded", "uncertain"):
        return made
    return max(made, _opt(waited["updated_at"]) or made)


def _may_nudge(f: Facts) -> bool:
    return nudge_policy.may_nudge(
        mode=f.cfg.mode,
        send_blocked=f.send_blocked,
        nudges=f.nudges,
        max_nudges=f.cfg.max_nudges,
        now=f.now,
        last_nudge_at=f.last_nudge_at,
        renudge_min=f.cfg.renudge_min,
    )


def decide(f: Facts) -> Decision:
    """The table of §2.3, rules in order; pure. Rules 1 and 3 do not need the snapshot, 2 and 4 do,
    and rule 5 (monitoring unavailable) stops everything that would open or advance a state."""
    available = f.verdict.kind != "unavailable"
    if f.state is not None:
        if f.excluded is not None:  # 1
            return Decision("resume", "excluded")
        if f.reassigned:
            return Decision("resume", "reassigned")
        if available and f.verdict.kind == "attended":  # 2
            return Decision("resume", "attending")
        if f.state == "stalled" and f.detected_at is not None and f.last_activity > f.detected_at:
            return Decision("resume", "activity")  # 3
        if f.state == "attention" and available and f.verdict.kind != "attention":
            return Decision("resume", "attending")  # 4
    if not available:  # 5
        return NONE
    if f.excluded is not None or f.reassigned:
        return NONE  # not a candidate: nothing opens
    if f.state is None:
        if f.verdict.kind == "attention":  # 6: on sight (amendment 3b), like poll-lanes
            return Decision("onset_attention")
        if f.verdict.kind == "unattended" and f.unattended_since is not None:  # 7
            unattended = f.now - f.unattended_since >= timedelta(minutes=f.cfg.unattended_min)
            quiet = f.now - f.last_activity >= timedelta(minutes=f.cfg.quiet_min)
            if unattended and quiet:
                return Decision("onset_stalled", nudge=_may_nudge(f))
        return NONE
    if f.state == "stalled" and f.cfg.mode == "nudge":  # 8 and 9: `nudge_policy`'s (pure)
        step = nudge_policy.stalled_step(
            unattended=f.verdict.kind == "unattended",  # never into an approval dialog (Q3)
            may=lambda: _may_nudge(f),  # asked only when rule 8 needs it (as it always was)
            nudges=f.nudges,
            max_nudges=f.cfg.max_nudges,
            now=f.now,
            delivery_state=f.nudge_delivery_state,
            delivery_updated_at=f.nudge_delivery_updated_at,
            escalate_after_min=f.cfg.escalate_after_nudge_min,
            escalated=f.escalated,
        )
        if step != "none":
            return Decision(step)
    return NONE  # 10


# -- one tick (§2.2): persistence, apply, events ---------------------------------------------------

# Open states of live tickets only (In progress, not archived, project not archived), so the tick's
# counters, /api/health and /api/watchdog agree; a row whose ticket has since left is resumed by the
# next tick and is not counted meanwhile.
_LIVE_OPEN_COUNTS = (
    "SELECT w.state AS state, count(*) AS n FROM ticket_watch w"
    " JOIN tickets t ON t.id = w.ticket_id JOIN projects p ON p.id = t.project_id"
    " WHERE w.state IS NOT NULL AND t.status = 'in_progress' AND t.archived_at IS NULL"
    " AND p.archived_at IS NULL GROUP BY w.state"
)
SYSTEM = "system"
RUNS_KEPT = 2000
_HOUR = timedelta(hours=1)


@dataclass
class TickResult:
    """What one tick did; the counters land in `watchdog_runs`."""

    outcome: Literal["ok", "partial", "unavailable", "clock_reset", "error"] = "ok"
    started_at: datetime | None = None
    candidates: int = 0
    stalled: int = 0  # open `stalled` states after the tick
    attention: int = 0  # open `attention` states after the tick
    nudged: int = 0
    escalated: int = 0
    resumed: int = 0
    suppressed_keyless: int = 0  # attended only by a keyless working lead (§1.3's fallback)
    unmonitored: int = (
        0  # candidates whose group was unavailable (unknown lead, missing lane or session)
    )
    opened: int = 0
    planned_agent: int = 0  # CL-102: notices to agents about tickets in Planned (not persisted)
    planned_coordinator: int = 0  # ... and to the coordinator


def snapshot_problem(reader: Reader, now: datetime, cfg: WatchdogConfig) -> str | None:
    """`snapshot_missing` / `snapshot_stale` when the stored snapshot cannot be used, else None."""
    row = reader.query_one("SELECT ts, received_at FROM team_snapshot WHERE id = 1")
    if row is None:
        return "snapshot_missing"
    try:
        age = now - parse_iso(str(row["received_at"] or row["ts"]))
    except ValueError:
        return "snapshot_missing"
    if not snapshot_is_fresh(age, timedelta(seconds=cfg.snapshot_max_age_s)):
        return "snapshot_stale"
    return None


def _rows_by_id(reader: Reader, table: str, key: str, ids: Iterable[str]) -> dict[str, sqlite3.Row]:
    out: dict[str, sqlite3.Row] = {}
    for chunk in _chunks(ids):
        for r in reader.query(
            f"SELECT * FROM {table} WHERE {key} IN (SELECT value FROM json_each(?))",  # noqa: S608
            (chunk,),
        ):
            out[str(r[key])] = r
    return out


def _opt(value: object) -> datetime | None:
    return None if value is None else parse_iso(str(value))


def _child_attended(
    children: Iterable[sqlite3.Row],
    groups: dict[str, Group],
    keys: dict[str, frozenset[str]],
    excluded: dict[str, str | None],
) -> bool:
    """CL-111 S3: some In-progress subtask is attended by the lane group of the lead that holds it
    (the same verdict a ticket of that lead would get). Only a subtask the watchdog itself would
    watch counts (`excluded[id] is None`: an enabled LEAD holds it, not a router or a disabled
    agent), so an unwatched holder never hides a stall. Planned, Review and unassigned subtasks
    never attend a parent, and a lead nobody could look at (no verdict) does not either."""
    for c in children:
        lead = None if c["assignee_id"] is None else str(c["assignee_id"])
        group = groups.get(lead) if lead is not None and c["status"] == "in_progress" else None
        if (
            group is not None
            and excluded.get(str(c["id"]), "missing") is None
            and verdict(group, str(c["key"]), keys.get(lead or "", frozenset())).kind == "attended"
        ):
            return True
    return False


def children_attend(
    reader: Reader, parent_ids: Iterable[str], *, now: datetime, cfg: WatchdogConfig
) -> set[str]:
    """The parents (of `parent_ids`) that an In-progress subtask's lane attends right now. The
    send-time twin of the tick's check: a queued parent nudge is revalidated against it."""
    kids = open_children(reader, parent_ids)
    leads = {
        str(c["assignee_id"])
        for rows in kids.values()
        for c in rows
        if c["status"] == "in_progress" and c["assignee_id"] is not None
    }
    if not leads:
        return set()
    groups = observe_groups(reader, leads, now=now, cfg=cfg)
    keys = open_ticket_keys(reader, leads)
    excluded = exclusions(
        reader, [str(c["id"]) for rows in kids.values() for c in rows], now=now, cfg=cfg
    )
    return {pid for pid, rows in kids.items() if _child_attended(rows, groups, keys, excluded)}


def _keyless_only(group: Group, ticket_key: str) -> bool:
    """Attended, but by no lane that names this ticket: the keyless fallback did it."""
    return not any(m.status == "working" and ticket_key in m.keys for m in group.members)


def tick(
    db: Database,
    bus: Bus | None,
    *,
    now: datetime,
    cfg: WatchdogConfig,
    first_tick: bool = False,
    force_reset: bool = False,
    grace: bool = False,
    sink: list[Any] | None = None,
) -> TickResult:
    """One pass in one `write_tx` (§2.2). A failed tick rolls back whole; `record_error` writes
    its row afterwards. Never calls herdr.

    A `nudge` decision creates its delivery in this transaction (mode `nudge` only, §2.4); mode
    `observe` (the default) sends and notifies nothing.

    `first_tick` is the first tick after a start: a reset, unless it is a short restart (W9,
    `short_restart`), which keeps continuity. `force_reset` is the runner's own knowledge of a
    reset that no committed tick applied yet. After a short restart nothing opens and nothing is
    sent while `restart_hold` says so (the grace window, and until a snapshot received after the
    restart is there); a resolution still is applied. The window and the start are in the
    database, not in the caller: a restart cannot renew them. `grace` holds this one tick
    whatever the database says.

    `sink` (CL-859 W3e-2): the shadow's list. When given, the tick only APPENDS to it what the
    shadow will ask the built-in later (the question and core's own answer); it reads and changes
    nothing else, and an item that cannot be built is dropped. Whoever passes it hands it over
    after the commit; a rolled-back tick's list is thrown away. What the shadow wants to know of
    Planned tickets that are not due yet is read here after the commit (CL-917)."""
    began = time.perf_counter()
    _persist_reset_intent(db, now=now, cfg=cfg, first_tick=first_tick, force_reset=force_reset)
    with write_tx(db, bus) as tx:
        result = _tick(
            tx,
            now=now,
            cfg=cfg,
            first_tick=first_tick,
            force_reset=force_reset,
            grace=grace,
            sink=sink,
        )
        took = timedelta(seconds=time.perf_counter() - began)
        _record_run(
            tx, result, finished_at=now + took
        )  # the real duration: finished_at > started_at
    if sink is not None:
        _look_up_early(db, sink)
    return result


@dataclass(frozen=True)
class ShadowRaw:
    """What the tick hands the shadow for one ticket, as plain frozen values (CL-859 W3e-2a): the
    facts the decision was made from, core's decision, and the send gate as it stood. The shadow
    turns it into its question after the commit (`watchdog/shadow_setup.py`); this module knows
    nothing of the hooks."""

    ticket_key: str
    project_id: str
    facts: Facts
    decision: Decision
    gate: dict[str, Any]


@dataclass(frozen=True)
class ShadowGrouping:
    """A tick's flat candidates before partitioning and the ordered groups core formed.
    No transaction, rows or send operation travels with this comparison."""

    kind: str
    now: datetime
    recipient: str  # coordinator role for coordinator notices, otherwise per member
    members: tuple[tuple[str, str, str | None, str | None], ...]  # key, lead, project, delivery
    groups: tuple[tuple[str, tuple[str, ...]], ...]  # recipient and ordered keys, including repeats


_GroupMember = tuple[str, str, str | None, str | None]


def _delivery_members(rows: list[tuple[sqlite3.Row, str | None]]) -> Iterator[_GroupMember]:
    for row, delivery in rows:
        yield str(row["key"]), str(row["assignee_id"]), str(row["project_id"]), delivery


def _shadow_grouping(
    sink: list[Any],
    now: datetime,
    kind: str,
    recipient: str,
    candidates: Iterable[_GroupMember],
    groups: Iterable[tuple[str, Iterable[sqlite3.Row]]],
) -> None:
    """Only multi-ticket batches exercise grouping. Compare at the queue boundary, before
    dispatch, notification deduplication or Planned windows can suppress a group. The line
    comparison remains separate and uses the tickets still live when the line is rendered."""
    try:
        members = tuple(candidates)
        if len(members) < 2:
            return
        answer = tuple((who, tuple(str(r["key"]) for r in part)) for who, part in groups)
        sink.append(ShadowGrouping(kind, now, recipient, members, answer))
    except Exception:  # noqa: BLE001 - count a lost comparison, never fail the tick
        sink.append(ShadowLost("compose_nudge", f"group_{kind}"))


def shadow_observation_kind(facts: Facts, action: Action) -> str:
    """Only a live pass through rules 8 and 9 can prove a held intervention.
    Older `none` counts also include observe-only projects and missing observations."""
    if (
        action == "none"
        and facts.state == "stalled"
        and facts.cfg.mode == "nudge"
        and facts.verdict.kind in ("unattended", "attention")
    ):
        return "stalled_held"
    return action


def _shadow_observation(
    sink: list[Any], t: Any, facts: Facts, decision: Decision, gate: dict[str, Any]
) -> None:
    """Keep the original gate even when an open episode gets no intervention.
    Skip idle candidates with no open state. A lost comparison never fails the tick."""
    if decision.action == "none" and facts.state is None:
        return
    try:
        sink.append(ShadowRaw(str(t["key"]), str(t["project_id"]), facts, decision, dict(gate)))
    except Exception:  # noqa: BLE001 - never a tick's problem, but never silent: a counted loss
        sink.append(ShadowLost("on_observation", shadow_observation_kind(facts, decision.action)))


def _plugins_step(
    tx: Tx, t: Any, facts: Facts, decision: Decision, gate: dict[str, Any]
) -> Decision:
    """CL-859: what the plugin does about this stall, once it decides. Core has found the stall
    and still opens and closes its state; only rules 7 (does the nudge go at once), 8 and 9 are
    the plugin's. No answer: nothing is sent, the state stays."""
    onset = decision.action == "onset_stalled"
    held = shadow_observation_kind(facts, decision.action) == "stalled_held"
    if not (onset or held or decision.action in ("nudge", "escalate")):
        return decision
    answer = plugin_answers.ask(
        plugin_answers.NUDGES,
        lambda: ShadowRaw(str(t["key"]), str(t["project_id"]), facts, decision, dict(gate)),
        tx,
    )
    if onset:
        return replace(decision, nudge=answer == "nudge")
    if answer == "nudge":
        return Decision("nudge")
    return Decision("escalate") if answer == "escalate" else NONE


def reset_detected(
    reader: Reader, now: datetime, cfg: WatchdogConfig, first_tick: bool = False
) -> bool:
    """A restart that is not a short one, a run gap or a clock jump (also backwards). Clocks are
    compared with the last COMMITTED observation: an `error` row is no observation, so a failed
    tick can neither hide a backward jump nor move the baseline.

    The first tick after a start is judged by `short_restart` alone (the window is
    `restart_grace_s`, whatever the interval); every later tick by `run_gap_exceeded`."""
    prev = reader.query_one(
        "SELECT started_at FROM watchdog_runs WHERE outcome != 'error' ORDER BY id DESC LIMIT 1"
    )
    if prev is not None and now < parse_iso(str(prev["started_at"])):
        return True  # the clock jumped backwards
    if first_tick:
        return not short_restart(reader, now, cfg)
    return run_gap_exceeded(reader, now, cfg)


def _persist_reset_intent(
    db: Database, *, now: datetime, cfg: WatchdogConfig, first_tick: bool, force_reset: bool = False
) -> None:
    """Write a detected reset down in its own small committed transaction, BEFORE the tick's own. If
    the tick rolls back, the intent survives whatever the clock does afterwards (it may have caught
    up by the retry) and whatever the runner remembers; only a committed tick removes it."""
    if force_reset or reset_detected(db, now, cfg, first_tick):
        with write_tx(db) as tx:
            tx.execute(
                "INSERT OR IGNORE INTO watchdog_reset_pending (id, detected_at) VALUES (1, ?)",
                (to_iso(now),),
            )


def _tick(
    tx: Tx,
    *,
    now: datetime,
    cfg: WatchdogConfig,
    first_tick: bool,
    force_reset: bool = False,
    grace: bool = False,
    sink: list[Any] | None = None,
) -> TickResult:
    base_cfg = cfg
    result = TickResult(started_at=now)
    pending = tx.query_one("SELECT 1 FROM watchdog_reset_pending") is not None
    reset = pending or force_reset or reset_detected(tx, now, cfg, first_tick)
    problem = snapshot_problem(tx, now, cfg)
    if reset:
        result.outcome = "clock_reset"  # continuity restarts, nothing opens, sends or resumes
    elif problem is not None:
        result.outcome = "unavailable"
    if reset or problem is not None:
        _reset_continuity(tx)  # every row, atomically with this tick: unobserved time never counts
    if reset:
        tx.execute(
            "DELETE FROM watchdog_reset_pending"
        )  # applied: this tick's commit ends the intent
    if first_tick:
        note_start(tx, now, cfg, kept=not reset)
    elif reset:
        tx.execute("UPDATE watchdog_restart SET kept = 0, grace_until = NULL")  # no grace is left
    grace = grace or restart_hold(tx, now) is not None

    health = unhealthy_blocked(tx, now, cfg)  # the blocker chains, read ONCE for this tick
    picked = candidates(tx, MAX_CANDIDATES, now=now, cfg=cfg, unhealthy=health)
    result.candidates = len(picked)
    open_rows = open_episodes(tx)
    ids = sorted({str(r["id"]) for r in picked} | {str(r["ticket_id"]) for r in open_rows})
    tickets = _rows_by_id(tx, "tickets", "id", ids)
    watch = _rows_by_id(tx, "ticket_watch", "ticket_id", ids)
    excluded = exclusions(tx, ids, now=now, cfg=cfg, unhealthy=health)
    activity = last_activity_many(tx, ids)
    again = _watched_again(tx, ids, now)
    leads = {str(t["assignee_id"]) for t in tickets.values() if t["assignee_id"] is not None}
    # CL-111 S3: a parent is attended while the lane of a lead that holds one of its In-progress
    # subtasks attends that subtask; their leads are observed too.
    kids = open_children(tx, [i for i, t in tickets.items() if t["parent_id"] is None])
    leads |= {
        str(c["assignee_id"])
        for rows in kids.values()
        for c in rows
        if c["status"] == "in_progress" and c["assignee_id"] is not None
    }
    groups = observe_groups(tx, leads, now=now, cfg=cfg)
    keys = open_ticket_keys(tx, leads)
    kid_excluded = exclusions(
        tx,
        [str(c["id"]) for rows in kids.values() for c in rows],
        now=now,
        cfg=cfg,
        unhealthy=health,
    )
    with_delivery = open_delivery_tickets(tx, ids)
    sent_last_hour = stall_nudges_since(tx, now - _HOUR)
    deliveries = _rows_by_id(
        tx, "deliveries", "id", [str(w["delivery_id"]) for w in watch.values() if w["delivery_id"]]
    )

    nudging = nudge_switch.intervening_projects(tx)
    observe_only = replace(cfg, mode="observe")
    plugins_turn = plugin_answers.decides(plugin_answers.NUDGES)
    if plugins_turn and sink is None:
        sink = []  # the plugin is asked from the same values a shadow collects; nobody reads this
    # CL-76: what one lead is told in this tick is one message, so the nudges and the attention
    # notices are collected per lead here and applied after the loop.
    # Keyed by (lead, project): the send-time checks and the `watchdog_nudge` switch are the owner
    # ticket's project's, so a group never spans projects.
    nudge_groups: dict[tuple[str, str], list[_Nudge]] = {}
    nudge_chars: dict[tuple[str, str], int] = {}  # characters of keys in each group so far
    attention_groups: dict[tuple[str, str], list[_Ctx]] = {}
    escalations: dict[str, list[_Ctx]] = {}  # by delivery: its tickets that reach rule 9 together
    # Keep the actual visit order, before setdefault can bring interleaved tickets together.
    stall_rows: list[tuple[sqlite3.Row, str | None]] | None = [] if sink is not None else None
    attention_rows: list[tuple[sqlite3.Row, str | None]] | None = [] if sink is not None else None
    unanswered_rows: list[tuple[sqlite3.Row, str | None]] | None = [] if sink is not None else None

    def waiting_since(ticket_id: str) -> tuple[str, int, str]:
        return _waiting_key(watch.get(ticket_id), str(tickets[ticket_id]["key"]), to_iso(now))

    for ticket_id in sorted(ids, key=waiting_since):
        t, w = tickets[ticket_id], watch.get(ticket_id)
        # CHL_WATCHDOG_MODE=nudge acts only for a project that switched `watchdog_nudge` on. Every
        # other project behaves as observe (states visible, nothing sent), also mid-episode.
        enabled = str(t["project_id"]) in nudging
        cfg = base_cfg if enabled else observe_only
        lead = None if t["assignee_id"] is None else str(t["assignee_id"])
        why = excluded.get(ticket_id)
        group = groups.get(lead) if lead is not None and why is None else None
        v = (
            Verdict("unavailable", why or "no_lead")
            if group is None
            else verdict(group, str(t["key"]), keys.get(lead or "", frozenset()))
        )
        if v.kind in ("unattended", "attention") and _child_attended(
            kids.get(ticket_id, ()), groups, keys, kid_excluded
        ):
            v = Verdict("attended")  # its subtasks are being worked on: no notice for the parent
        if group is not None and v.kind == "unavailable":
            result.unmonitored += (
                1  # a candidate nobody could look at: lead unknown, lane or session missing
            )
        if group is not None and v.kind == "attended" and _keyless_only(group, str(t["key"])):
            result.suppressed_keyless += 1
        before = _opt(None if w is None else w["unattended_since"])
        start = again.get(ticket_id)
        if start is not None:
            activity[ticket_id] = max(activity[ticket_id], start)
            before = None if before is not None and before < start else before
            fresh = now - start < timedelta(minutes=cfg.quiet_min)
            if fresh and v.kind == "attention" and (w is None or w["state"] is None):
                v = Verdict("attended")  # its lane may have waited long before: not on sight
        since = next_unattended_since(
            before,
            prev_session=None if w is None else w["observed_session"],
            prev_pane=None if w is None else w["observed_pane"],
            prev_assignee=None if w is None else w["observed_assignee"],
            session=None if group is None else group.session,
            pane=None if group is None else group.pane,
            assignee=lead or "",
            kind=v.kind,
            now=now,
            first_tick=reset,  # a long restart, run gap, clock jump or pending intent: start over
        )
        _observe(tx, ticket_id, group, lead, since, now)
        if reset:
            continue
        state = None if w is None else w["state"]
        reassigned = (
            state is not None
            and w is not None
            and w["observed_assignee"] is not None
            and w["observed_assignee"] != lead
        )
        delivery = (
            None if w is None or not w["delivery_id"] else deliveries.get(str(w["delivery_id"]))
        )
        gate: dict[str, Any] | None = None
        # on_observation is project-scoped. Use this tick's switch snapshot: a project that
        # opted out has no hook to compare, but a missing hook for an enabled project must count.
        if sink is None or not enabled:
            blocked = bool(
                send_block_reasons(
                    open_delivery=ticket_id in with_delivery,
                    last_stall_nudge_at=_opt(None if w is None else w["last_stall_nudge_at"]),
                    agent_nudges_last_hour=sent_last_hour.get(lead or "", 0)
                    + sum(1 for k in nudge_groups if k[0] == lead),
                    tick_nudges=result.nudged + len(nudge_groups),
                    now=now,
                    cfg=cfg,
                    joins_group=(lead, str(t["project_id"])) in nudge_groups,
                    group_full=nudge_chars.get((str(lead), str(t["project_id"])), 0)
                    + len(str(t["key"]))
                    + 1
                    > KEYS_BUDGET
                    and (str(lead), str(t["project_id"])) in nudge_groups,
                )
            )
        else:  # a shadow collects: the SAME values, kept for it (a test pins that they agree)
            gate = dict(
                open_delivery=ticket_id in with_delivery,
                last_stall_nudge_at=_opt(None if w is None else w["last_stall_nudge_at"]),
                agent_nudges_last_hour=sent_last_hour.get(lead or "", 0)
                + sum(1 for k in nudge_groups if k[0] == lead),
                tick_nudges=result.nudged + len(nudge_groups),
                joins_group=(lead, str(t["project_id"])) in nudge_groups,
                group_full=nudge_chars.get((str(lead), str(t["project_id"])), 0)
                + len(str(t["key"]))
                + 1
                > KEYS_BUDGET
                and (str(lead), str(t["project_id"])) in nudge_groups,
            )
            blocked = bool(send_block_reasons(now=now, cfg=cfg, **gate))
        facts = Facts(
            now=now,
            cfg=cfg,
            verdict=v,
            last_activity=activity[ticket_id],
            state=state,
            excluded=why,
            reassigned=reassigned,
            unattended_since=since,
            detected_at=_opt(None if w is None else w["detected_at"]),
            nudges=0 if w is None else int(w["nudges"]),
            last_nudge_at=_last_nudge_at(w, delivery if plugins_turn else None),
            nudge_delivery_state=None if delivery is None else str(delivery["state"]),
            nudge_delivery_updated_at=None if delivery is None else _opt(delivery["updated_at"]),
            escalated=w is not None and w["escalated_at"] is not None,
            send_blocked=blocked,
        )
        decision = decide(facts)
        if sink is not None and gate is not None:
            _shadow_observation(sink, t, facts, decision, gate)
        if grace and decision.action != "resume":
            # W9: the picture may predate the restart. Continuity is kept and a resolution is
            # applied, but nothing opens and nothing is sent while the restart holds it.
            continue
        if plugins_turn and gate is not None:
            decision = _plugins_step(tx, t, facts, decision, gate)
        episode = 0 if w is None else int(w["episode"])
        ctx = _Ctx(tx, t, w, group, episode, activity[ticket_id], now, cfg)
        if decision.action == "resume" and decision.resolution is not None:
            result.resumed += _resume(ctx, decision.resolution)
        elif decision.action == "onset_stalled":
            routes = _stall_routes(ctx) if decision.nudge else []
            opened, seq = _onset(ctx, "stalled", nudge=bool(routes))
            result.opened += opened
            if opened and routes and seq is not None:  # the nudge shares the onset event
                if stall_rows is not None:
                    stall_rows.append((t, None))
                _queue_nudge(nudge_groups, nudge_chars, _Nudge(ctx, episode + 1, routes, seq))
        elif decision.action == "onset_attention":
            opened = _onset(ctx, "attention")[0]
            result.opened += opened
            if opened and cfg.mode == "nudge":
                if attention_rows is not None:
                    attention_rows.append((t, None))
                attention_groups.setdefault((str(lead), str(t["project_id"])), []).append(
                    replace(ctx, episode=episode + 1)
                )
        elif decision.action == "escalate" and ESCALATION:
            if w is not None and _escalation_due(ctx, delivery):
                if unanswered_rows is not None:
                    unanswered_rows.append((t, str(w["delivery_id"])))
                escalations.setdefault(str(w["delivery_id"]), []).append(ctx)
        elif (
            ESCALATION
            and _reached_coordinator_already(cfg, state, w, delivery)
            and _still_eligible(ctx, delivery)  # the current episode's own delivery, still watched
        ):
            _mark_escalated(ctx)
        elif decision.action == "nudge":
            routes = _stall_routes(ctx)
            if routes:
                if stall_rows is not None:
                    stall_rows.append((t, None))
                _queue_nudge(nudge_groups, nudge_chars, _Nudge(ctx, episode, routes))

    chunks: list[list[_Ctx]] | None = [] if sink is not None else None
    for nudges in nudge_groups.values():
        result.nudged += _send_group_nudge(tx, nudges)
    for members in attention_groups.values():
        _notify_attention(tx, members, chunks)
    for members in escalations.values():
        result.escalated += _notify_unanswered(tx, members)
    if sink is not None and stall_rows:
        _shadow_grouping(
            sink,
            now,
            "stall",
            "",
            _delivery_members(stall_rows),
            (
                (part[0].routes[0].recipient_id, (n.ctx.ticket for n in part))
                for part in nudge_groups.values()
            ),
        )
    if sink is not None and attention_rows and chunks is not None:
        _shadow_grouping(
            sink,
            now,
            "attention",
            "coordinator",
            _delivery_members(attention_rows),
            (("coordinator", (c.ticket for c in chunk)) for chunk in chunks),
        )
    if sink is not None and unanswered_rows:
        _shadow_grouping(
            sink,
            now,
            "unanswered",
            "coordinator",
            _delivery_members(unanswered_rows),
            (("coordinator", (c.ticket for c in part)) for part in escalations.values()),
        )
    if not reset and not grace:
        result.planned_agent, result.planned_coordinator = planned_pass(
            tx, now=now, cfg=base_cfg, nudging=nudging, sink=sink
        )
    else:
        _prune_planned_notices(tx)

    counts = {str(r["state"]): int(r["n"]) for r in tx.query(_LIVE_OPEN_COUNTS)}
    result.stalled, result.attention = counts.get("stalled", 0), counts.get("attention", 0)
    if result.outcome == "ok" and result.unmonitored:
        # Not a healthy tick: some candidates (or all of them) had no group to look at.
        result.outcome = "unavailable" if result.unmonitored >= result.candidates else "partial"
    return result


# -- tickets that sit in Planned (CL-102) ---------------------------------------------------------

PLANNED_AGENT_CODE = "planned_stale"
PLANNED_COORDINATOR_CODE = "planned_stale_late"
PLANNED_CODES = frozenset({PLANNED_AGENT_CODE, PLANNED_COORDINATOR_CODE})
MAX_PLANNED = (
    5000  # tickets one pass can report, oldest entry first: the rest wait for the next window
)
PLANNED_SHOWN = 5  # keys a notice names; the others are counted ("+M more")

# A Planned ticket is not watched for stalls (nobody works on it yet), so its own, smaller rule: the
# three exclusions that do not depend on the status, and an assignee that can be told. CL-766: a
# park in force silences it as it silences the stall check (`:park_now`, the caller's clock: the SQL
# never reads one), and a blocker counts when a person made it OR a lead that is not the ticket's
# assignee, as in In progress (`_BLOCKED_ENDORSED`; nobody hides its own standstill). The stall
# check's chain-health condition is not added: a Planned blocker never had it.
_PLANNED_EXCLUSION = (
    """CASE
    WHEN {WAITING_ON_HUMAN} THEN 'waiting_on_human'
    WHEN t.parked_until IS NOT NULL AND t.parked_until > :park_now THEN 'parked'
    WHEN {BLOCKED_ENDORSED} THEN 'blocked_by'
    WHEN {SMOKE_LABELLED} THEN 'smoke'
    WHEN t.parent_id IS NOT NULL AND {ROOT_SMOKE} THEN 'smoke'
    WHEN t.parent_id IS NOT NULL AND EXISTS (SELECT 1 FROM tickets pr WHERE pr.id = t.parent_id
                                             AND pr.archived_at IS NOT NULL) THEN 'archived'
    WHEN {HELD_FAMILY} THEN 'held'
END""".replace("{WAITING_ON_HUMAN}", _WAITING_ON_HUMAN)
    .replace("{BLOCKED_ENDORSED}", _BLOCKED_ENDORSED)
    .replace("{SMOKE_LABELLED}", _SMOKE_LABELLED)
    .replace("{ROOT_SMOKE}", _ROOT_SMOKE)
    .replace("{HELD_FAMILY}", _HELD_FAMILY)
)


_TELLABLE = (
    "EXISTS (SELECT 1 FROM agents a JOIN principals ap ON ap.id = a.principal_id"
    " WHERE a.principal_id = t.assignee_id AND a.role = 'lead' AND a.disabled = 0"
    " AND a.external = 0"
    " AND ap.kind = 'agent' AND a.herdr_session IS NOT NULL AND a.herdr_session != '')"
)
_PLANNED_DUE = """SELECT t.id, t.key, t.assignee_id, t.status_changed_at AS since,
           {TELLABLE} AS tellable
    FROM tickets t JOIN projects p ON p.id = t.project_id
    WHERE t.status = 'planned' AND t.archived_at IS NULL AND t.held_at IS NULL
      AND p.archived_at IS NULL AND t.assignee_id IS NOT NULL AND t.status_changed_at <= :agent_cut
      AND t.project_id IN (SELECT value FROM json_each(:nudging))
      AND EXISTS (SELECT 1 FROM principals ap WHERE ap.id = t.assignee_id AND ap.kind = 'agent')
      AND {EXCLUSION} IS NULL
      AND (
        ({TELLABLE} AND NOT EXISTS (SELECT 1 FROM planned_notice n WHERE n.ticket_id = t.id
             AND n.since = t.status_changed_at AND n.level = 'agent'
             AND n.recipient_id = t.assignee_id))
        OR (t.status_changed_at <= :late_cut AND t.assignee_id != :lead AND NOT EXISTS (
             SELECT 1 FROM planned_notice n WHERE n.ticket_id = t.id
             AND n.since = t.status_changed_at AND n.level = 'coordinator'
             AND n.recipient_id = :lead))
      )
    ORDER BY t.status_changed_at, t.id LIMIT :most""".replace("{TELLABLE}", _TELLABLE).replace(
    "{EXCLUSION}", _PLANNED_EXCLUSION
)


# The two levels have independent cutoffs and eligibility. The extra row
# records overflow without counting an excluded ticket towards either limit.
MAX_EARLY = 200
# Bound comparison work even if every candidate is parked.
# An incomplete scan is always recorded as lost and cannot qualify a switch.
_MAX_EARLY_PAGES = 4
# Filter already notified tickets by their exact episode and recipient before
# ordering. They can otherwise fill many pages after a threshold change.
_EARLY_AGENT = """NOT EXISTS (
    SELECT 1 FROM planned_notice n WHERE n.ticket_id = t.id AND n.since = t.status_changed_at
    AND n.level = 'agent' AND n.recipient_id = t.assignee_id)"""
_EARLY_COORD = """:lead != '' AND t.assignee_id != :lead AND NOT EXISTS (
    SELECT 1 FROM planned_notice n WHERE n.ticket_id = t.id AND n.since = t.status_changed_at
    AND n.level = 'coordinator' AND n.recipient_id = :lead)"""

# The more expensive exclusions run on one ordered page at a time. Return
# excluded rows too, so a page with no eligible tickets still has a cursor.
_EARLY_PAGE = """SELECT t.id, t.key, t.assignee_id, t.status_changed_at AS since,
        (EXISTS (SELECT 1 FROM principals ap WHERE ap.id = t.assignee_id AND ap.kind = 'agent')
         AND {EXCLUSION} IS NULL AND {TELLABLE}) AS eligible
    FROM (
        SELECT t.id, t.status_changed_at FROM tickets t
        WHERE t.status = 'planned' AND t.archived_at IS NULL AND t.held_at IS NULL
          AND t.assignee_id IS NOT NULL AND {BOUND}
          AND t.project_id IN (SELECT p.id FROM projects p JOIN json_each(:nudging) j
                               ON p.id = j.value WHERE p.archived_at IS NULL)
          AND {UNTOLD}
        ORDER BY t.status_changed_at, t.id LIMIT :page_size
    ) AS ordered CROSS JOIN tickets t ON t.id = ordered.id
    ORDER BY ordered.status_changed_at, ordered.id""".replace("{EXCLUSION}", _PLANNED_EXCLUSION)
_AGENT_PAGE = _EARLY_PAGE.replace("{UNTOLD}", _EARLY_AGENT).replace("{TELLABLE}", _TELLABLE)
_COORD_PAGE = _EARLY_PAGE.replace("{UNTOLD}", _EARLY_COORD).replace("{TELLABLE}", "1")
# `:park_now` is the time of the tick. This is read after its commit: a ticket that came into
# Planned since then is not of this pass.
_EARLY_FIRST = "t.status_changed_at > :cut AND t.status_changed_at <= :park_now"
_EARLY_NEXT = (
    "(t.status_changed_at, t.id) > (:since, :after_id) AND t.status_changed_at <= :park_now"
)


def _early_rows(db: Database, params: dict[str, object], *, coordinator: bool) -> list[sqlite3.Row]:
    """Collect the first eligible tickets and one overflow row, even across empty pages. Every page
    is a read of its own, so a write never waits for more than one."""
    page = _COORD_PAGE if coordinator else _AGENT_PAGE
    most = MAX_EARLY + 1
    bound = _EARLY_FIRST
    bindings = {**params, "page_size": most}
    eligible: list[sqlite3.Row] = []
    for _ in range(_MAX_EARLY_PAGES):
        rows = db.query(page.replace("{BOUND}", bound), bindings)
        for row in rows:
            if row["eligible"]:
                eligible.append(row)
                if len(eligible) == most:
                    return eligible
        if len(rows) < most:
            return eligible
        # The last raw row advances the cursor even if every row was excluded.
        bindings.update(since=rows[-1]["since"], after_id=rows[-1]["id"])
        bound = _EARLY_NEXT
    raise _IncompleteEarlyScanError


class _IncompleteEarlyScanError(Exception):
    """Comparison budget exhausted before the last candidate."""


def planned_pass(
    tx: Tx,
    *,
    now: datetime,
    cfg: WatchdogConfig,
    nudging: set[str],
    sink: list[Any] | None = None,
) -> tuple[int, int]:
    """Tickets that sit in Planned without moving to In progress: the assigned agent is told after
    `planned_agent_min` (30), the coordinator after `planned_coordinator_min` (120). Returns the
    notices made `(agent, coordinator)`, notices and not tickets.

    Like every notice of the watchdog it needs mode `nudge` and the project's `watchdog_nudge`
    switch: otherwise nothing is written (so a project that switches it on later is told about what
    is late then, not about what was late before). A ticket is left alone when it is held, waits on
    a person, is parked (CL-766), a blocker made by a person or by a lead other than its assignee
    is open, it carries the smoke label, or its assignee is not an agent. The agent is told only
    when it can be: an enabled lead with a herdr session (the stall nudge's own recipient rule,
    and a session to prompt); the coordinator is told after 2 h
    whatever the assignee is, as long as it is an agent, so a ticket whose agent cannot be reached
    is still reported. Each threshold is said once per ticket, per entry into Planned and per
    recipient: `planned_notice` is the record, keyed by the ticket, its `status_changed_at`, the
    level and the recipient, so a status change starts over (the old rows are pruned) and a ticket
    given to another lead inside Planned tells the new lead once.

    Rate limit: a recipient gets at most ONE Planned notice per `planned_window_min` (30), whatever
    its level or code, and none while an earlier one is still waiting to be said: a summary of
    every ticket that is due then ("7 tickets in Planned > 30 min: KEY, ... (+2 more)",
    five keys). All of them are recorded as reported by that one notice, so a deploy backlog of a
    thousand tickets is one notice, not a queue. A ticket that falls due while the window is open
    waits for the next summary; nothing is queued, the due tickets are only found again. The window
    is read from the notices themselves (`notifications.created_at` by recipient and code, the
    tick's clock). The due tickets are chosen in SQL (oldest entry first, at most `MAX_PLANNED`),
    so tickets that need nothing never fill the pass. The time counted is the time in Planned, not
    the time the ticket could be acted on. The coordinator is told about a ticket assigned to
    itself only once, as the agent.

    `sink` (CL-859 W3e-2b): the shadow's list; the pass only APPENDS to it what the built-in would
    be asked (`ShadowPlanned`), and reads nothing that decides."""
    _prune_planned_notices(tx)
    drop_stale_planned_notices(tx, now=to_iso(now))
    if cfg.mode != "nudge" or not nudging:
        return 0, 0
    cut = to_iso(now - timedelta(minutes=cfg.planned_coordinator_min))
    lead = coordinator_id(tx) or ""  # the coordinator is a role; none = no late notice, as no alert
    due = tx.query(
        _PLANNED_DUE,
        {
            "agent_cut": to_iso(now - timedelta(minutes=cfg.planned_agent_min)),
            "nudging": _ids_json(nudging),
            "park_now": to_iso(now),
            "late_cut": cut,
            "lead": lead,
            "most": MAX_PLANNED,
        },
    )
    by_agent: dict[str, list[sqlite3.Row]] = {}
    late: list[sqlite3.Row] = []
    agent_rows: list[_GroupMember] = []
    late_rows: list[_GroupMember] = []
    told = _planned_told(tx, [str(r["id"]) for r in due])
    for r in due:
        tid, since, who = str(r["id"]), str(r["since"]), str(r["assignee_id"])
        # Capture a single immutable member for both levels in the original SQL order.
        if sink is not None:
            member = (str(r["key"]), who, None, None)
        if r["tellable"] and (tid, since, "agent", who) not in told:
            if sink is not None:
                agent_rows.append(member)
            by_agent.setdefault(who, []).append(r)
        if since <= cut and lead and who != lead and (tid, since, "coordinator", lead) not in told:
            if sink is not None:
                late_rows.append(member)
            late.append(r)
    if plugin_answers.decides(plugin_answers.NUDGES):
        return _planned_by_plugin(tx, now=now, cfg=cfg, by_agent=by_agent, late=late, lead=lead)
    recent = _planned_recent(tx, now, timedelta(minutes=cfg.planned_window_min))
    # read BEFORE this pass writes its own notices; nothing at all without a shadow
    windows = None if sink is None else _shadow_windows(tx, sink)
    made_agent = 0
    # (level, the tickets) of each notice core made: references only, the shadow reads them
    made_parts: list[tuple[str, list[Any]]] | None = None if sink is None else []
    agent_groups = sorted(by_agent.items())
    for who, items in agent_groups:
        stored = _resolved(tx, who)
        if stored not in recent:
            made = _planned_notice(tx, now, who, PLANNED_AGENT_CODE, "agent", items)
            made_agent += made
            if made:
                recent.add(stored)
                if made_parts is not None:
                    made_parts.append(("agent", items))
    made_late = 0
    coordinator = _resolved(tx, lead) if lead else ""
    if late and coordinator and coordinator not in recent:
        made_late += _planned_notice(tx, now, lead, PLANNED_COORDINATOR_CODE, "coordinator", late)
        if made_late and made_parts is not None:
            made_parts.append(("coordinator", late))
    if sink is not None and windows is not None and made_parts is not None:
        _shadow_planned(
            tx, sink, now=now, cfg=cfg, by_agent=by_agent, made_parts=made_parts, late=late,
            lead=lead, windows=windows, nudging=nudging,
        )  # fmt: skip
    if sink is not None and agent_rows:
        _shadow_grouping(sink, now, "planned_agent", "", agent_rows, agent_groups)
    if sink is not None and late_rows:
        _shadow_grouping(sink, now, "planned_coordinator", lead, late_rows, [(lead, late)])
    return made_agent, made_late


def _planned_by_plugin(
    tx: Tx,
    *,
    now: datetime,
    cfg: WatchdogConfig,
    by_agent: dict[str, list[sqlite3.Row]],
    late: list[sqlite3.Row],
    lead: str,
) -> tuple[int, int]:
    """CL-859: the notices of this pass once the plugin decides. Core found the tickets that are
    due and can be told; the plugin picks those that are said now (the window and the one notice
    per recipient are its rules). Only a ticket core offered can be picked. No answer, or a
    history that cannot be read: no notice, and the tickets stay due."""
    windows = _shadow_windows(tx, [])
    if windows is None or not (by_agent or late):
        return 0, 0
    groups = [("agent", PLANNED_AGENT_CODE, who, rows) for who, rows in sorted(by_agent.items())]
    if late:
        groups.append(("coordinator", PLANNED_COORDINATOR_CODE, lead, late))

    def question() -> ShadowPlanned:
        rows: dict[str, list[tuple[str, str, str]]] = {"agent": [], "coordinator": []}
        for level, _, who, items in groups:
            stored = _resolved(tx, who)
            rows[level] += [(str(r["key"]), str(r["since"]), stored) for r in items]
        return ShadowPlanned(
            now=now,
            agent_min=cfg.planned_agent_min,
            coordinator_min=cfg.planned_coordinator_min,
            window_min=cfg.planned_window_min,
            agent=tuple(rows["agent"]),
            coordinator=tuple(rows["coordinator"]),
            windows=windows,
            made=frozenset(),
        )

    answer = plugin_answers.ask(plugin_answers.NUDGES, question, tx)
    picked = answer if isinstance(answer, frozenset) else frozenset()
    made = {"agent": 0, "coordinator": 0}
    for level, code, who, items in groups:
        said = [r for r in items if (str(r["key"]), level) in picked]
        if said:
            made[level] += _planned_notice(tx, now, who, code, level, said)
    return made["agent"], made["coordinator"]


@dataclass(frozen=True)
class ShadowPlanned:
    """What the Planned pass hands the shadow (CL-859 W3e-2b), plain frozen values: the tickets
    that were due for each notice (key, the entry into Planned, the recipient as `notify` stores
    it), each recipient's last Planned notice and whether one still waits, and which notices core
    made. The shadow turns it into its question after the commit."""

    now: datetime
    agent_min: int
    coordinator_min: int
    window_min: int
    agent: tuple[tuple[str, str, str], ...]  # (key, since, recipient)
    coordinator: tuple[tuple[str, str, str], ...]
    windows: dict[str, tuple[str | None, bool]]  # recipient -> (last tried at, one still waits)
    made: frozenset[tuple[str, str]]  # (ticket key, level) of every ticket core made a notice for
    # W3g-2b: the candidates BEFORE their threshold, same shape; the built-in must pass them over
    early_agent: tuple[tuple[str, str, str], ...] = ()
    early_coordinator: tuple[tuple[str, str, str], ...] = ()
    early_kinds: tuple[str, ...] = ()  # evidence from this pass, never additional comparisons


def _shadow_windows(tx: Tx, sink: list[Any] | None) -> dict[str, tuple[str | None, bool]] | None:
    """Each recipient's last Planned notice, as `_planned_recent` reads it (the SAME query), only
    when a shadow is collecting. Never raises, and never answers `{}` for history it could not
    read: that would say "nobody was told" and make the built-in's window wrong. A failed read is
    a counted loss and None (the pass then offers nothing)."""
    if sink is None:
        return None
    try:
        return {
            str(r["recipient_id"]): (None if r["at"] is None else str(r["at"]), bool(r["waiting"]))
            for r in tx.query(PLANNED_LAST_SQL, (PLANNED_AGENT_CODE, PLANNED_COORDINATOR_CODE))
        }
    except Exception:  # noqa: BLE001 - the shadow is never worth a tick
        sink.append(ShadowLost("on_planned_scan", "planned"))
        return None


def _shadow_planned(
    tx: Tx,
    sink: list[Any],
    *,
    now: datetime,
    cfg: WatchdogConfig,
    by_agent: dict[str, list[sqlite3.Row]],
    made_parts: list[tuple[str, list[Any]]],
    late: list[sqlite3.Row],
    lead: str,
    windows: dict[str, tuple[str | None, bool]],
    nudging: set[str],
) -> None:
    try:
        resolved: dict[str, str] = {}  # one alias lookup per distinct person, not per ticket

        def who_is(person: str) -> str:
            if person not in resolved:
                resolved[person] = _resolved(tx, person)
            return resolved[person]

        agent_groups = [(who_is(who), items) for who, items in sorted(by_agent.items())]
        agent = tuple(
            (str(r["key"]), str(r["since"]), recipient)
            for recipient, items in agent_groups
            for r in items
        )
        coordinator = who_is(lead) if lead else ""
        coordinator_due = tuple((str(r["key"]), str(r["since"]), coordinator) for r in late)
        made = frozenset((str(r["key"]), level) for level, rows in made_parts for r in rows)
        base = ShadowPlanned(
            now=now,
            agent_min=cfg.planned_agent_min,
            coordinator_min=cfg.planned_coordinator_min,
            window_min=cfg.planned_window_min,
            agent=agent,
            coordinator=coordinator_due,
            windows=windows,
            made=made,
        )
        sink.append(_EarlyLater(base, lead, coordinator, _ids_json(nudging)))
    except Exception:  # noqa: BLE001 - counted, never raised
        sink.append(ShadowLost("on_planned_scan", "planned"))


@dataclass(frozen=True)
class _EarlyLater:
    """The question of a Planned pass that still lacks the tickets that are not due yet: `tick`
    reads them after its commit (CL-917), for that can be many pages."""

    base: ShadowPlanned
    lead: str
    coordinator: str  # the lead as `notify` stores it
    nudging: str  # the projects of the pass, as JSON


def _look_up_early(db: Database, sink: list[Any]) -> None:
    """Puts the whole question where the pass left an `_EarlyLater`. Never raises: a question that
    cannot be completed is a counted loss, as it was inside the pass."""
    for at in reversed(range(len(sink))):
        if isinstance(later := sink[at], _EarlyLater):
            try:
                sink[at : at + 1] = _with_early(db, later)
            except _IncompleteEarlyScanError:
                sink[at] = ShadowLost("on_planned_scan", "planned_early_overflow")
            except Exception:  # noqa: BLE001 - counted, never raised
                sink[at] = ShadowLost("on_planned_scan", "planned")


def _with_early(db: Database, later: _EarlyLater) -> list[Any]:
    base = later.base
    shared = {"nudging": later.nudging, "park_now": to_iso(base.now)}
    young_agent = _early_rows(
        db,
        {**shared, "cut": to_iso(base.now - timedelta(minutes=base.agent_min))},
        coordinator=False,
    )
    young_coord = _early_rows(
        db,
        {
            **shared,
            "cut": to_iso(base.now - timedelta(minutes=base.coordinator_min)),
            "lead": later.lead,
        },
        coordinator=True,
    )
    # one alias lookup per distinct person, not per ticket
    people = {str(r["assignee_id"]) for r in young_agent[:MAX_EARLY]}
    with db.reading() as reader:
        stored = {person: _resolved(reader, person) for person in people}
    early_agent = tuple(
        (str(r["key"]), str(r["since"]), stored[str(r["assignee_id"])])
        for r in young_agent[:MAX_EARLY]
    )
    early_coordinator = tuple(
        (str(r["key"]), str(r["since"]), later.coordinator) for r in young_coord[:MAX_EARLY]
    )
    # A blocked recipient hides the threshold from the built-in. Keep the eligible
    # levels on the same question so each pass asks the built-in exactly once.
    early_kinds = tuple(
        kind
        for kind, rows, reserved in (
            ("planned_early_agent", early_agent, set()),
            ("planned_early_coord", early_coordinator, {r for _, _, r in base.agent}),
        )
        if any(_free(r, base.windows, base.window_min, base.now, reserved) for _, _, r in rows)
    )
    whole: list[Any] = [
        replace(
            base,
            early_agent=early_agent,
            early_coordinator=early_coordinator,
            early_kinds=early_kinds,
        )
    ]
    if len(young_agent) > MAX_EARLY or len(young_coord) > MAX_EARLY:
        # more than the cap: the comparison is incomplete, so the boot is not clean
        whole.append(ShadowLost("on_planned_scan", "planned_early_overflow"))
    return whole


def _free(
    recipient: str,
    windows: dict[str, tuple[str | None, bool]],
    window_min: int,
    now: datetime,
    reserved: set[str],
) -> bool:
    """Whether the recipient could be told now: no notice waiting, none inside its window, and (for
    the coordinator) not just given an agent notice in this pass. Core's own rule, read the same."""
    if recipient in reserved:
        return False
    at, waiting = windows.get(recipient, (None, False))
    if waiting:
        return False
    if at is None:
        return True
    age = now - parse_iso(at)
    return not timedelta(0) <= age < timedelta(minutes=window_min)


# ONE query for "the last Planned notice by recipient": the pass's window and the shadow's copy
PLANNED_LAST_SQL = (
    "SELECT recipient_id, max(COALESCE(claimed_at, created_at)) AS at,"
    " max(sent_at IS NULL AND claimed_at IS NULL) AS waiting FROM notifications"
    " WHERE code IN (?, ?) GROUP BY recipient_id"
)


def _planned_recent(tx: Tx, now: datetime, window: timedelta) -> set[str]:
    """The recipients that may not get another Planned notice yet. The window is anchored to the
    last attempt to say one: the claim (`claimed_at`) when the drain took it, else its creation. So
    a notice that waited for a busy recipient and ended `uncertain` still holds the window from the
    moment it was tried, and the window stays after the outcome (forgetting the tickets does not
    forget the attempt). One that is still waiting to be said (unsent and unclaimed) blocks too: a
    recipient that cannot be reached gets no queue. A stamp from the future, a clock that ran
    ahead, counts as old. Keyed by the recipient as `notify` stored it (a renamed agent's
    successor)."""
    recent: set[str] = set()
    for r in tx.query(PLANNED_LAST_SQL, (PLANNED_AGENT_CODE, PLANNED_COORDINATOR_CODE)):
        age = now - parse_iso(str(r["at"]))
        if r["waiting"] or timedelta(0) <= age < window:
            recent.add(str(r["recipient_id"]))
    return recent


def _resolved(reader: Reader, agent_id: str) -> str:
    from crewhub_loops.domain import identity_migration  # it reaches back into this package

    return identity_migration.resolve_alias(reader, agent_id) or agent_id


def drop_stale_planned_notices(tx: Tx, *, now: str | None = None) -> int:
    """Unsent, unclaimed Planned notices that no longer name a single ticket (they all moved on, or
    nobody can be told any more) are deleted with their records: nobody would ever be shown them,
    and a record must not outlive a notice that said nothing."""
    dropped = 0
    for r in tx.query(
        "SELECT id, recipient_id FROM notifications WHERE code IN (?, ?)"
        " AND sent_at IS NULL AND claimed_at IS NULL",
        (PLANNED_AGENT_CODE, PLANNED_COORDINATOR_CODE),
    ):
        if not planned_members(tx, str(r["id"]), str(r["recipient_id"]), now=now):
            tx.execute("DELETE FROM planned_notice WHERE notification_id = ?", (r["id"],))
            tx.execute("DELETE FROM notifications WHERE id = ?", (r["id"],))
            dropped += 1
    return dropped


def _planned_told(tx: Tx, ids: list[str]) -> set[tuple[str, str, str, str]]:
    found: set[tuple[str, str, str, str]] = set()
    for chunk in _chunks(ids):
        for r in tx.query(
            "SELECT ticket_id, since, level, recipient_id FROM planned_notice"
            " WHERE ticket_id IN (SELECT value FROM json_each(?))",
            (chunk,),
        ):
            found.add(
                (str(r["ticket_id"]), str(r["since"]), str(r["level"]), str(r["recipient_id"]))
            )
    return found


def _planned_notice(
    tx: Tx, now: datetime, recipient: str, code: str, level: str, items: list[sqlite3.Row]
) -> int:
    """One notification for all of `items`, and the rows that say each of them was reported. Both in
    the tick's transaction: the tickets are marked and the notice exists, or neither. The key names
    the recipient, so a ticket told again to somebody else has a key of its own. The notice is
    stamped with the tick's clock (the rate limit counts by it)."""
    first = items[0]
    note = notify(
        tx,
        recipient_id=recipient,
        code=code,
        dedupe_key=f"p:{first['id']}:{first['since']}:{level}:{recipient}:{to_iso(now)}",
        ticket_id=str(first["id"]),
        to_coordinator=level
        == "coordinator",  # resolved to the coordinator of the day at drain time
    )
    if note is None:
        return 0
    stamp = to_iso(now)
    tx.execute("UPDATE notifications SET created_at = ? WHERE id = ?", (stamp, note))
    tx.executemany(
        "INSERT OR IGNORE INTO planned_notice"
        " (ticket_id, since, level, recipient_id, notification_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [(r["id"], r["since"], level, recipient, note, stamp) for r in items],
    )
    return 1


def _prune_planned_notices(tx: Tx) -> None:
    """A status change or an archival ends the episode: its rows go, so a ticket that comes back to
    Planned is counted from its new entry."""
    tx.execute(
        "DELETE FROM planned_notice WHERE NOT EXISTS (SELECT 1 FROM tickets t"
        " WHERE t.id = planned_notice.ticket_id AND t.status = 'planned'"
        " AND t.archived_at IS NULL AND t.status_changed_at = planned_notice.since)"
    )


_PLANNED_MEMBERS = (
    """SELECT t.id, t.key, t.assignee_id, n.since FROM planned_notice n
    JOIN tickets t ON t.id = n.ticket_id JOIN projects p ON p.id = t.project_id
    WHERE n.notification_id = :notification AND t.status = 'planned'
      AND t.status_changed_at = n.since
      AND t.archived_at IS NULL AND t.held_at IS NULL AND p.archived_at IS NULL
      AND t.assignee_id IS NOT NULL
      AND EXISTS (SELECT 1 FROM principals ap WHERE ap.id = t.assignee_id AND ap.kind = 'agent')
      AND {EXCLUSION} IS NULL
      AND (
        (n.level = 'agent' AND t.assignee_id = :recipient AND {TELLABLE})
        OR (n.level = 'coordinator' AND t.assignee_id != :recipient)
      )
      AND EXISTS (SELECT 1 FROM project_features f WHERE f.project_id = t.project_id
                  AND f.key = :feature AND {NUDGE_ON})
    ORDER BY n.since, t.key""".replace("{EXCLUSION}", _PLANNED_EXCLUSION)
    .replace("{TELLABLE}", _TELLABLE)
    .replace("{NUDGE_ON}", nudge_switch.on_sql("f.value"))
)


def planned_members(
    reader: Reader, notification_id: str, recipient_id: str, *, now: str | None = None
) -> list[sqlite3.Row]:
    """The tickets a Planned notice still speaks about: every condition that made it due is checked
    again, so a ticket that has since been held, started to wait on a person, got an endorsed
    blocker or the smoke label, been parked, left Planned, been archived (or its project), been
    given to another agent, or whose project switched nudging off, is not named. For the agent's
    notice the assignee is still the agent it went to and can still be told; for the coordinator's
    it is still an agent other than the coordinator itself. A park counts at `now` (the tick's
    clock; read here when the caller has none: the claim, the line), so a ticket parked since is
    not named (CL-766)."""
    return reader.query(
        _PLANNED_MEMBERS,
        {
            "notification": notification_id,
            "recipient": recipient_id,
            "feature": WATCHDOG_NUDGE,
            "park_now": now or to_iso(utcnow()),
        },
    )


def prune_planned_members(tx: Tx, notification_id: str, recipient_id: str) -> list[sqlite3.Row]:
    """At the claim: drop the tickets that no longer qualify from the notice, and with them their
    records (so a ticket that qualifies again later is reported again). Returns the ones that remain
    (each with its own project)."""
    valid = planned_members(tx, notification_id, recipient_id)
    tx.execute(
        "DELETE FROM planned_notice WHERE notification_id = ?"
        " AND ticket_id NOT IN (SELECT value FROM json_each(?))",
        (notification_id, _ids_json(str(r["id"]) for r in valid)),
    )
    return valid


def _reset_continuity(tx: Tx) -> None:
    """Forget what was observed, for every ticket (a restart that is not a short one, run gap,
    clock jump, blind spell). A
    ticket that rotation does not visit in this tick would otherwise keep `unattended_since` from
    before the reset. The assignee of an open state stays: reassignment detection needs it."""
    tx.execute(
        "UPDATE ticket_watch SET unattended_since = NULL, observed_at = NULL,"
        " observed_session = NULL, observed_pane = NULL,"
        " observed_assignee = CASE WHEN state IS NOT NULL THEN observed_assignee END"
    )


@dataclass(frozen=True)
class _Ctx:
    tx: Tx
    ticket: sqlite3.Row
    watch: sqlite3.Row | None
    group: Group | None
    episode: int
    last_activity: datetime
    now: datetime
    cfg: WatchdogConfig


def _observe(
    tx: Tx,
    ticket_id: str,
    group: Group | None,
    lead: str | None,
    since: datetime | None,
    now: datetime,
) -> None:
    """Continuity columns only; the stall columns are the apply steps' (CAS). The assignee an open
    episode was detected for stays until the episode resolves: a reassignment during a reset tick
    (which resolves nothing) must still be seen when resolution runs."""
    tx.execute(
        "INSERT INTO ticket_watch (ticket_id, observed_at, observed_session, observed_pane,"
        " observed_assignee, unattended_since, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(ticket_id) DO UPDATE SET observed_at = excluded.observed_at,"
        " observed_session = excluded.observed_session, observed_pane = excluded.observed_pane,"
        " observed_assignee = CASE WHEN ticket_watch.state IS NOT NULL"
        " AND ticket_watch.observed_assignee IS NOT NULL THEN ticket_watch.observed_assignee"
        " ELSE excluded.observed_assignee END,"
        " unattended_since = excluded.unattended_since, updated_at = excluded.updated_at",
        (
            ticket_id,
            to_iso(now),
            None if group is None else group.session,
            None if group is None else group.pane,
            lead,
            None if since is None else to_iso(since),
            to_iso(now),
        ),
    )


def _members(group: Group | None) -> list[dict[str, str]]:
    return [] if group is None else [{"name": m.name, "status": m.status} for m in group.members]


def _agent(ctx: _Ctx) -> str:
    if ctx.watch is not None and ctx.watch["observed_assignee"] is not None:
        return str(ctx.watch["observed_assignee"])
    return "" if ctx.ticket["assignee_id"] is None else str(ctx.ticket["assignee_id"])


def _onset(
    ctx: _Ctx, state: Literal["stalled", "attention"], *, nudge: bool = False
) -> tuple[int, int | None]:
    """A new episode (rule 6 or 7): the state and its event. The coordinator's notice of an
    attention episode (mode `nudge` only) is the tick's, one per lead (`_notify_attention`). CAS on
    (episode, no state): a concurrent tick opens nothing twice."""
    tx, tid, episode = ctx.tx, str(ctx.ticket["id"]), ctx.episode + 1
    cur = tx.execute(
        "UPDATE ticket_watch SET episode = ?, state = ?, detected_at = ?, quiet_since = ?,"
        " nudges = 0, last_nudge_at = NULL, delivery_id = NULL, delivery_recipient_id = NULL,"
        " escalated_at = NULL, escalation_notification_id = NULL, updated_at = ?"
        " WHERE ticket_id = ? AND episode = ? AND state IS NULL",
        (
            episode,
            state,
            to_iso(ctx.now),
            to_iso(ctx.last_activity),
            to_iso(ctx.now),
            tid,
            ctx.episode,
        ),
    )
    if cur.rowcount != 1:
        return 0, None
    seq = tx.emit(
        "ticket.stalled",
        actor_id=SYSTEM,
        ticket_id=tid,
        payload=_stall_payload(ctx, state, ctx.last_activity, episode, int(nudge)),
    )
    return 1, seq


def _stall_payload(
    ctx: _Ctx, reason: str, quiet_since: datetime, episode: int, nudge: int
) -> dict[str, object]:
    return {
        "ticket": str(ctx.ticket["key"]),
        "agent": "" if ctx.ticket["assignee_id"] is None else str(ctx.ticket["assignee_id"]),
        "episode": episode,
        "reason": reason,
        "quietSince": to_iso(quiet_since),
        "quietMinutes": max(0, int((ctx.now - quiet_since).total_seconds() // 60)),
        "members": _members(ctx.group),
        "nudge": nudge,
    }


def _stall_routes(ctx: _Ctx) -> list[Route]:
    """Who a nudge goes to: the assignee lead (`route_stalled`), nobody for a smoke ticket."""
    smoke = ctx.tx.query_one(
        "SELECT 1 FROM ticket_labels tl JOIN labels l ON l.id = tl.label_id"
        " WHERE tl.ticket_id = ? AND l.name = ?",
        (ctx.ticket["id"], SMOKE_LABEL),
    )
    return route_stalled(load_party(ctx.tx, ctx.ticket["assignee_id"]), smoke=smoke is not None)


@dataclass(frozen=True)
class _Nudge:
    """A nudge decided for one ticket, waiting for the tick to send its lead one message."""

    ctx: _Ctx
    episode: int
    routes: list[Route]
    seq: int | None = None  # an onset's own event, shared by the nudge


def _claim_nudge(n: _Nudge) -> int | None:
    """Nudge N (§2.4) of the episode for one ticket: the CAS on `nudges = N-1` first (a repeat finds
    it taken and sends nothing), then its event (an onset's own event is passed in as `seq`).
    Returns the event's seq, or None when the CAS was lost."""
    ctx, seq = n.ctx, n.seq
    tx, tid, w = ctx.tx, str(ctx.ticket["id"]), ctx.watch
    count = 1 if w is None or seq is not None else int(w["nudges"]) + 1
    stamp = to_iso(ctx.now)
    cur = tx.execute(
        "UPDATE ticket_watch SET nudges = ?, last_nudge_at = ?, last_stall_nudge_at = ?,"
        " updated_at = ? WHERE ticket_id = ? AND episode = ? AND state = 'stalled' AND nudges = ?",
        (count, stamp, stamp, stamp, tid, n.episode, count - 1),
    )
    if cur.rowcount != 1:
        return None
    if seq is None:
        quiet = _opt(None if w is None else w["quiet_since"]) or ctx.last_activity
        seq = tx.emit(
            "ticket.stalled",
            actor_id=SYSTEM,
            ticket_id=tid,
            payload=_stall_payload(ctx, "stalled", quiet, n.episode, count),
        )
    return seq


def _waiting_key(w: sqlite3.Row | None, key: str, now_iso: str) -> tuple[str, int, str]:
    """The order a tick visits tickets in: longest waiting first, then fewest nudges, then key.

    A message holds only so many tickets (KEYS_BUDGET), and the ones that did not fit must lead the
    next one, not lose to the same keys again. A ticket waits since its last nudge of THIS episode
    (`last_nudge_at`: onset and resume clear it, unlike `last_stall_nudge_at`, the cooldown that
    survives), else since its state opened, else since now. A ticket nudged in the tick its state
    opened ties with one held in that tick, and the held one (no nudge yet) goes first. Only the
    tickets visited in a tick are ordered: above MAX_OPEN_EPISODES the rotation decides who is
    seen."""
    since = None if w is None else w["last_nudge_at"] or w["detected_at"]
    return str(since or now_iso), 0 if w is None else int(w["nudges"]), key


def _queue_nudge(
    groups: dict[tuple[str, str], list[_Nudge]], chars: dict[tuple[str, str], int], nudge: _Nudge
) -> None:
    """File a nudge under its lead and project, counting the characters its key adds."""
    ticket = nudge.ctx.ticket
    group = (str(ticket["assignee_id"]), str(ticket["project_id"]))
    groups.setdefault(group, []).append(nudge)
    chars[group] = chars.get(group, 0) + len(str(ticket["key"])) + 1


def _pack[T](items: list[T], key: Callable[[T], str]) -> list[list[T]]:
    """Split in order into groups whose ticket keys, comma-joined, fit `KEYS_BUDGET`."""
    out: list[list[T]] = []
    used = 0
    for item in items:
        need = len(key(item)) + 1
        if not out or used + need > KEYS_BUDGET:
            out.append([])
            used = 0
        out[-1].append(item)
        used += need
    return out


def _send_group_nudge(tx: Tx, nudges: list[_Nudge]) -> int:
    """One delivery for everything one lead is nudged about in this tick (CL-76). Each ticket keeps
    its own CAS, counters and `ticket.stalled` event; the delivery sits on the first ticket that
    won its CAS (the order of the loop: longest waiting first) and the others are attached through
    `ticket_watch.delivery_id`. Returns the deliveries made (0 or 1: the tickets queued for one
    lead and project fit one message, `KEYS_BUDGET`)."""
    won = [(n, seq) for n in nudges if (seq := _claim_nudge(n)) is not None]
    return _make_group_delivery(tx, won) if won else 0


def _make_group_delivery(tx: Tx, won: list[tuple[_Nudge, int]]) -> int:
    owner, seq = won[0]
    stamp = to_iso(owner.ctx.now)
    made = create_deliveries(tx, seq, str(owner.ctx.ticket["id"]), owner.routes)
    if not made and not tx.dispatch_open():
        return 0  # dispatch gated (O1a): the nudge is counted, nothing is sent
    if not made:
        raise RuntimeError("a stall nudge was routed but no delivery was made")
    # the tick's clock, not the wall clock: the caps count deliveries by `created_at`
    tx.execute(
        "UPDATE deliveries SET created_at = ?, updated_at = ? WHERE id = ?", (stamp, stamp, made[0])
    )
    for n, _ in won:
        tx.execute(
            "UPDATE ticket_watch SET delivery_id = ?, delivery_recipient_id = ?"
            " WHERE ticket_id = ?",
            (made[0], owner.routes[0].recipient_id, n.ctx.ticket["id"]),
        )
    return 1


def _notify_attention(tx: Tx, members: list[_Ctx], chunks: list[list[_Ctx]] | None = None) -> None:
    """The coordinator's notices for the attention episodes one lead opened in this tick (CL-76):
    one per `KEYS_BUDGET` of keys. A notice sits on its first ticket; every ticket of it points at
    it through `ticket_watch.escalation_notification_id`, which is what the line lists. Every tick
    makes its own: the line is built when the drain lists the notice, so a ticket must never join
    one that may have been listed already."""
    for chunk in _pack(members, lambda c: str(c.ticket["key"])):
        if chunks is not None:
            chunks.append(chunk)
        first = chunk[0]
        tid = str(first.ticket["id"])
        note = notify_coordinator(
            tx,
            code="attention",
            dedupe_key=f"t:{tid}:{first.episode}:attention",
            ticket_id=tid,
        )
        if note is None:
            continue
        for ctx in chunk:
            tx.execute(
                "UPDATE ticket_watch SET escalated_at = ?, escalation_notification_id = ?"
                " WHERE ticket_id = ? AND episode = ?",
                (to_iso(ctx.now), note, ctx.ticket["id"], ctx.episode),
            )


def _resume(ctx: _Ctx, resolution: str) -> int:
    """Clear the state. The delivery is detached (its id stays in the event, for audit), an
    escalation nobody has read yet is deleted, and `last_stall_nudge_at` survives (cooldown)."""
    tx, w = ctx.tx, ctx.watch
    if w is None or w["state"] is None:
        return 0
    tid = str(ctx.ticket["id"])
    cur = tx.execute(
        "UPDATE ticket_watch SET state = NULL, detected_at = NULL, quiet_since = NULL,"
        " nudges = 0, last_nudge_at = NULL, delivery_id = NULL, delivery_recipient_id = NULL,"
        " escalated_at = NULL, escalation_notification_id = NULL, updated_at = ?"
        " WHERE ticket_id = ? AND episode = ? AND state = ?",
        (to_iso(ctx.now), tid, ctx.episode, w["state"]),
    )
    if cur.rowcount != 1:
        return 0
    if w["escalation_notification_id"] is not None and not tx.query_one(
        "SELECT 1 FROM ticket_watch WHERE escalation_notification_id = ?",
        (w["escalation_notification_id"],),
    ):  # a grouped notice stays while any other ticket of it is open (CL-76)
        tx.execute(
            "DELETE FROM notifications WHERE id = ? AND sent_at IS NULL AND claimed_at IS NULL",
            (w["escalation_notification_id"],),
        )
    since = _opt(w["detected_at"]) or ctx.now
    payload: dict[str, object] = {
        "ticket": str(ctx.ticket["key"]),
        "agent": _agent(ctx),
        "episode": ctx.episode,
        "resolution": resolution,
        "minutes": max(0, int((ctx.now - since).total_seconds() // 60)),
    }
    if w["delivery_id"] is not None:
        payload["deliveryId"] = str(w["delivery_id"])
    tx.emit("ticket.resumed", actor_id=SYSTEM, ticket_id=tid, payload=payload)
    return 1


def _reached_coordinator_already(
    cfg: WatchdogConfig, state: object, w: sqlite3.Row | None, delivery: sqlite3.Row | None
) -> bool:
    """The last nudge of a stalled episode ended `uncertain`/`unroutable`: the existing delivery
    path has told the coordinator already (§2.5), so the episode counts as escalated without a
    second row."""
    return (
        cfg.mode == "nudge"
        and state == "stalled"
        and w is not None
        and w["escalated_at"] is None
        and int(w["nudges"]) >= cfg.max_nudges
        and delivery is not None
        and str(delivery["state"]) in ("uncertain", "unroutable")
    )


def _mark_escalated(ctx: _Ctx) -> None:
    ctx.tx.execute(
        "UPDATE ticket_watch SET escalated_at = ?, updated_at = ?"
        " WHERE ticket_id = ? AND episode = ? AND state = 'stalled' AND escalated_at IS NULL",
        (to_iso(ctx.now), to_iso(ctx.now), ctx.ticket["id"], ctx.episode),
    )


def _still_eligible(ctx: _Ctx, delivery: sqlite3.Row | None) -> bool:
    """Rule 9's recheck just before the insert (§2.5): the episode is open and stalled, the delivery
    is the current episode's own last nudge (an older episode's never escalates), the ticket is
    still watched (not excluded) and still held by the lead the nudge went to."""
    w, tid = ctx.watch, str(ctx.ticket["id"])
    if (
        w is None
        or w["state"] != "stalled"
        or delivery is None
        or str(delivery["id"]) != w["delivery_id"]
    ):
        return False
    if delivery["reason"] != "stalled":
        return False
    if ctx.ticket["assignee_id"] != delivery["recipient_id"]:
        return False
    if delivery["ticket_id"] == tid:
        # a grouped delivery's event is the owner's; for the tickets attached to it,
        # `delivery_id` (cleared by every onset and resume) is what ties them to this episode
        event = ctx.tx.query_one(
            "SELECT json_extract(payload, '$.episode') AS episode FROM events WHERE seq = ?",
            (delivery["event_seq"],),
        )
        if event is None or event["episode"] != ctx.episode:
            return False
    return exclusions(ctx.tx, [tid], now=ctx.now, cfg=ctx.cfg).get(tid, "missing") is None


def _escalation_due(ctx: _Ctx, delivery: sqlite3.Row | None) -> bool:
    """Rule 9 for one ticket: it has a delivery and `_still_eligible` says so."""
    w = ctx.watch
    return w is not None and bool(w["delivery_id"]) and _still_eligible(ctx, delivery)


def _notify_unanswered(tx: Tx, members: list[_Ctx]) -> int:
    """Rule 9: the coordinator's notice of an unanswered stall, once per delivery and tick (CL-76):
    the tickets of a grouped nudge reach it together and share one notice, which they point at
    through `escalation_notification_id`. CAS on `escalated_at IS NULL`, unique by dedupe key;
    sending it is the drain's. A ticket that reaches it in a later tick (the first notice may be
    listed already) gets a notice of its own, without a delivery row: its line finds the delivery
    through the ticket. Returns the notices made."""
    first = members[0]
    w = first.watch
    assert w is not None
    delivery_id = str(w["delivery_id"])
    tid = str(first.ticket["id"])
    key = f"d:{delivery_id}:stalled_unanswered"
    note = notify_coordinator(
        tx,
        code="stalled_unanswered",
        dedupe_key=key,
        ticket_id=tid,
        delivery_id=delivery_id,
    ) or notify_coordinator(
        tx,
        code="stalled_unanswered",
        dedupe_key=f"{key}:{tid}:{first.episode}",
        ticket_id=tid,
    )
    made = 0
    for ctx in members:
        cur = tx.execute(
            "UPDATE ticket_watch SET escalated_at = ?, escalation_notification_id = ?,"
            " updated_at = ? WHERE ticket_id = ? AND episode = ? AND escalated_at IS NULL"
            " AND state = 'stalled'",
            (to_iso(ctx.now), note, to_iso(ctx.now), ctx.ticket["id"], ctx.episode),
        )
        made = made or int(cur.rowcount == 1 and note is not None)
    return made


def _record_run(tx: Tx, r: TickResult, *, finished_at: datetime) -> None:
    assert r.started_at is not None
    tx.execute(
        "INSERT INTO watchdog_runs (started_at, finished_at, outcome, candidates, stalled,"
        " attention, nudged, escalated, resumed, suppressed_keyless, unmonitored)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            to_iso(r.started_at),
            to_iso(finished_at),
            r.outcome,
            r.candidates,
            r.stalled,
            r.attention,
            r.nudged,
            r.escalated,
            r.resumed,
            r.suppressed_keyless,
            r.unmonitored,
        ),
    )
    tx.execute(
        "DELETE FROM watchdog_runs WHERE id <= (SELECT max(id) FROM watchdog_runs) - ?",
        (RUNS_KEPT,),
    )


def record_error(db: Database, *, now: datetime, exc: BaseException) -> None:
    """The `error` row of a failed tick, in its own transaction (the tick itself rolled back)."""
    with write_tx(db) as tx:
        tx.execute(
            "INSERT INTO watchdog_runs (started_at, finished_at, outcome, error)"
            " VALUES (?, ?, 'error', ?)",
            (to_iso(now), to_iso(now), type(exc).__name__),
        )
        tx.execute(
            "DELETE FROM watchdog_runs WHERE id <= (SELECT max(id) FROM watchdog_runs) - ?",
            (RUNS_KEPT,),
        )


# -- health (§2.6) -------------------------------------------------------------------------------


# CL-159: the tickets whose park is in force (Planned or In progress since CL-766, not archived, its
# end ahead): the stalled card says how many are silent on purpose, so a parked ticket is never
# invisible.
_PARKED_COUNT = (
    "SELECT count(*) AS n FROM tickets t JOIN projects p ON p.id = t.project_id"
    " WHERE t.status IN ('planned', 'in_progress') AND t.archived_at IS NULL"
    " AND p.archived_at IS NULL"
    " AND t.parked_until IS NOT NULL AND t.parked_until > ?"
)


def health(
    reader: Reader, *, mode: Mode, cfg: WatchdogConfig, now: datetime, started_at: datetime
) -> dict[str, Any]:
    """The informational `watchdog` object of `/api/health` (camelCase, see `WatchdogHealth`)."""
    last = reader.query_one("SELECT finished_at FROM watchdog_runs ORDER BY id DESC LIMIT 1")
    last_error = reader.query_one(
        "SELECT error FROM watchdog_runs WHERE outcome = 'error' ORDER BY id DESC LIMIT 1"
    )
    ok_since = reader.query_one("SELECT max(id) AS id FROM watchdog_runs WHERE outcome != 'error'")
    last_tick = _opt(None if last is None else last["finished_at"])
    latest_error_id = reader.query_one(
        "SELECT max(id) AS id FROM watchdog_runs WHERE outcome = 'error'"
    )
    # an error that a later good tick has followed is history, not a current problem
    current_error = (
        last_error is not None
        and latest_error_id is not None
        and (ok_since is None or ok_since["id"] is None or latest_error_id["id"] > ok_since["id"])
    )
    problem = snapshot_problem(reader, now, cfg)
    latest = reader.query_one(
        "SELECT candidates, unmonitored FROM watchdog_runs WHERE outcome != 'error'"
        " ORDER BY id DESC LIMIT 1"
    )
    partial = 0 if latest is None else int(latest["unmonitored"])
    pending = reader.query_one(
        "SELECT min(created_at) AS oldest FROM deliveries WHERE ticket_id IS NOT "
        "NULL AND state = 'pending'"
        " AND recipient_id NOT IN (SELECT principal_id FROM agents WHERE external = 1)"
    )
    oldest = _opt(None if pending is None else pending["oldest"])
    counts = {str(r["state"]): int(r["n"]) for r in reader.query(_LIVE_OPEN_COUNTS)}
    reference = last_tick or started_at
    return {
        "mode": mode,
        "lastTickAt": None if last_tick is None else to_iso(last_tick),
        "stopped": mode != "off" and now - reference > timedelta(seconds=3 * cfg.interval_s),
        "lastError": str(last_error["error"]) if current_error and last_error is not None else None,
        "monitoring": "unavailable:off"
        if mode == "off"
        else f"unavailable:{problem}"
        if problem is not None
        else f"partial:{partial}/{int(latest['candidates'])}"  # type: ignore[index]
        if partial
        else "ok",
        "transport": {
            "oldestPendingDeliveryS": None
            if oldest is None
            else max(0, int((now - oldest).total_seconds())),
            "unsentNotifications": int(
                reader.query_one(
                    "SELECT count(*) AS n FROM notifications"
                    " WHERE sent_at IS NULL AND outcome IS NULL"
                )["n"]  # type: ignore[index]
            ),
            "inputObstructed": int(
                reader.query_one(
                    "SELECT count(*) AS n FROM deliveries WHERE ticket_id IS NOT NULL AND state "
                    "= 'pending'"
                    " AND last_error = 'input_obstructed'"
                )["n"]  # type: ignore[index]
            ),
        },
        "openStalled": counts.get("stalled", 0),
        "openAttention": counts.get("attention", 0),
        "parked": int(reader.query_one(_PARKED_COUNT, (to_iso(now),))["n"]),  # type: ignore[index]
    }
