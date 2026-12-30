"""Deliveries: creation from routes, the state machine, notifications, queue (PLAN §1, §5).

States: pending -> claimed -> forwarded | uncertain | unroutable (or back to pending for a
retry). A claim is a CAS (single `BEGIN IMMEDIATE` writer) that sets a fresh `attempt_id` and a
120 s lease. Every state change writes its `delivery.updated` event, the system comment and, when
the coordinator must know, one `notifications` row (unique per delivery and code) in the same
transaction.

"Once per delivery and code" also holds across requeues: a delivery that fails again with the same
code after an operator requeued it does not alert the coordinator a second time (the operator who
requeues is watching it). A late receipt that turns `uncertain` into `forwarded` deletes the still
unsent `uncertain` notification in the same transaction, so the coordinator is not told about a send
that worked.
"""

import hashlib
import json
import logging
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, cast

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import comments as comments_service
from crewhub_loops.domain import (
    delivery_wait,
    dm,
    identity_migration,
    lane_marks,
    needs_login,
    plugin_answers,
    shadow_tap,
)
from crewhub_loops.domain.common import (
    Reader,
    clip,
    get_principal,
    has_subtasks,
    require_not_renamed,
)
from crewhub_loops.domain.coordinator import coordinator_id
from crewhub_loops.domain.delivery_kind_base import ClaimVerdict
from crewhub_loops.domain.delivery_text import MAX_DELIVERY_LINE, one_line
from crewhub_loops.domain.delivery_text import (
    WORKFLOW_SENTENCE as WORKFLOW_SENTENCE,  # noqa: PLC0414
)
from crewhub_loops.domain.delivery_text import with_workflow as _with_workflow  # noqa: F401
from crewhub_loops.domain.project_access import is_restricted
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.shadow_tap import ShadowDelivery
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.ids import PREFIXES, new_id

if TYPE_CHECKING:
    from crewhub_loops.domain.delivery_kinds import DeliveryKind
    from crewhub_loops.domain.watchdog import WatchdogConfig
from crewhub_loops.timeutil import iso_after, now_iso, parse_iso, to_iso, utcnow

# the names other modules and tests have always taken from here (the text moved to delivery_text)
__all__ = ["MAX_DELIVERY_LINE", "WORKFLOW_SENTENCE", "one_line"]

logger = logging.getLogger(__name__)

LEASE_SECONDS = 120
RETRY_DELAY_SECONDS = 300  # these two: scheduled runs only; for the others see `delivery_wait`
MAX_ATTEMPTS = 3
NOTIFICATION_LEASE_SECONDS = 120
OPEN_QUEUE_STATES = ("pending", "claimed", "uncertain", "forwarded")

# CL-314: the deliveries of an EXTERNAL agent (a bot on another machine, no lane) are never claimed
# by postman: they stay `pending` until the bot reads them in its queue and acks them
# (`mark_seen`), which settles the row as `forwarded` with this code, silently (no system comment,
# no notification).
PICKED_UP = "picked_up"
# The agent's card counts the ones still waiting after this long ("3 not picked up for a day").
EXTERNAL_COUNTER_AFTER_S = 24 * 60 * 60
NOT_EXTERNAL = (
    "recipient_id NOT IN (SELECT principal_id FROM agents WHERE external = 1)"  # postman's claim
)


def get_delivery(reader: Reader, delivery_id: str, *, viewer_id: str | None = None) -> sqlite3.Row:
    row = reader.query_one("SELECT * FROM deliveries WHERE id = ?", (delivery_id,))
    if row is None:
        raise ApiError("not_found", "Delivery not found")
    if viewer_id is not None and row["reason"] == "lane":
        # a lane wake is for its lead (and a human admin); the lists never show it (no ticket)
        admin = reader.query_one(
            "SELECT 1 FROM users WHERE principal_id = ? AND role = 'admin' AND disabled = 0",
            (viewer_id,),
        )
        if viewer_id != row["recipient_id"] and admin is None:
            raise ApiError("not_found", "Delivery not found")
    elif viewer_id is not None:
        dm.require_delivery_participant(reader, row, viewer_id)
    return row


# CL-925: who has a delivery in somebody's hands now, until its lease ends. Nothing else for them is
# claimed, so a second client cannot type the next line before this one. A lease that ends later
# than a hold can (the clock was set back) keeps nobody waiting: see `_LEASE_OVER_SQL`. Scheduled
# runs are not part of it: they can go to another lane than the recipient's.
_IN_HAND_SQL = (
    "(SELECT recipient_id FROM deliveries WHERE state = 'claimed' AND lease_until >= :now"
    " AND lease_until <= :hold_end AND reason != 'scheduled')"
)


# A lease is over when its time has passed, and also when it ends later than any lease can: then the
# clock was wrong when it was made, and nobody may wait until that moment comes (CL-932).
_LEASE_OVER_SQL = "(lease_until < :now OR lease_until > :hold_end)"


def _due_sql() -> str:
    return (
        "((state = 'pending' AND (next_attempt_at IS NULL OR next_attempt_at <= :now))"
        f" OR (state = 'claimed' AND {_LEASE_OVER_SQL} AND attempt_started_at IS NULL))"
    )


def dm_due(reader: Reader, *, now: datetime | None = None) -> bool:
    """Is a DM claimable now (the claim's own due rules, the same identity-migration freeze)?"""
    if identity_migration.dispatch_paused(reader):
        return False
    return bool(list_deliveries(reader, due=True, limit=1, now=now, transport=True, reason="dm"))


def list_deliveries(
    reader: Reader,
    *,
    state: str | None = None,
    due: bool = False,
    limit: int = 20,
    now: datetime | None = None,
    viewer_id: str | None = None,
    transport: bool = False,
    reason: str | None = None,
    skip_lane: bool = False,
    newest_first: bool = False,
) -> list[sqlite3.Row]:
    """Oldest first, or `newest_first` (not with `due`, which has its own order). `due` =
    claimable now (retry time passed, or a claim nobody started), and then in turn: the first of
    every recipient before the second of anybody, and among those who was tried longest ago
    (CL-925: hundreds for one never keep another one's waiting). Such a list that is full ends
    with the newest of all: the watcher wakes the postman when it sees one it did not see
    before, also when hundreds wait and the last wake-up was ignored.
    `reason` keeps only one kind (the postman's fast path asks for `dm`)."""
    clauses: list[str] = [] if transport else [dm.delivery_visibility_sql()]
    params: dict[str, object] = {
        **delivery_wait.hold_params(now or utcnow()),
        "limit": limit,
        "viewer": viewer_id,
    }
    if state is not None:
        clauses.append("state = :state")
        params["state"] = state
    if reason is not None:
        clauses.append("reason = :reason")
        params["reason"] = reason
    if skip_lane:  # a lane wake is drained only by the held transport (`reason='lane'`)
        clauses.append("reason != 'lane'")
    if due or transport:
        clauses.append(NOT_EXTERNAL)  # CL-314: nothing for an external agent is ever claimed
        # CL-329: an agent whose login expired takes nothing: its deliveries wait in order
        clauses.append(needs_login.HOLD_SQL)
    if due:
        clauses.append(delivery_wait.HOLD_SQL)  # CL-925: its field is full: one look for all
        clauses.append(_due_sql())
    if due and transport:  # a claim, or the question whether one would find something
        clauses.append(f"(reason = 'scheduled' OR recipient_id NOT IN {_IN_HAND_SQL})")
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    if due:
        rows = reader.query(
            "WITH due AS MATERIALIZED (SELECT rowid AS rid, recipient_id AS who,"  # noqa: S608
            f" row_number() OVER (PARTITION BY recipient_id ORDER BY rowid) AS nth"
            f" FROM deliveries{where}),"
            # any change of a row after it was made is a try, also one that was not typed: an agent
            # whose input field is full gives up its turn like everybody else
            " tried AS (SELECT recipient_id AS who, max(updated_at) AS at FROM deliveries"
            " WHERE recipient_id IN (SELECT who FROM due) AND updated_at > created_at"
            " AND updated_at <= :now GROUP BY recipient_id)"
            " SELECT d.* FROM due JOIN deliveries d ON d.rowid = due.rid"
            " LEFT JOIN tried ON tried.who = due.who"
            " ORDER BY due.nth, tried.at, due.rid LIMIT :limit",
            params,
        )
        if not transport and 1 < limit == len(rows):  # a claim takes in turn, and nothing else
            newest = reader.query(
                f"SELECT * FROM deliveries{where} ORDER BY rowid DESC LIMIT 1",  # noqa: S608
                params,
            )
            if newest[0]["id"] not in {row["id"] for row in rows}:
                rows[-1:] = newest
        return rows
    return reader.query(
        f"SELECT * FROM deliveries{where} ORDER BY rowid{' DESC' if newest_first else ''}"  # noqa: S608
        " LIMIT :limit",
        params,
    )


def automation_of(reader: Reader, event_seq: int) -> str | None:
    """The name of the automation that made the event, when it did (payload `automation`)."""
    row = reader.query_one("SELECT payload FROM events WHERE seq = ?", (event_seq,))
    try:
        found = json.loads(row["payload"]).get("automation") if row is not None else None
    except (ValueError, AttributeError):
        return None
    name = found.get("name") if isinstance(found, dict) else None
    if not isinstance(name, str) or not name:
        return None
    from crewhub_loops.domain.automations import display_name  # noqa: PLC0415 - one place for it

    return display_name(name) or None


def _kind(row: sqlite3.Row) -> "DeliveryKind":
    """The kind of a delivery row (CL-592.4); the kinds import this module, so import it here."""
    from crewhub_loops.domain.delivery_kinds import kind_of  # noqa: PLC0415

    return kind_of(str(row["reason"]))


def _route_message(
    reader: Reader,
    row: sqlite3.Row,
    public_url: str,
    now: datetime | None = None,
    cfg: "WatchdogConfig | None" = None,
) -> str:
    """`postman: [ev N] ticket AP-12 "Title" from owner in Acme Press: <url>` (one line, sanitised).
    The kind of the delivery's reason says how it reads (CL-592.4)."""
    return _kind(row).line(reader, row, public_url, now, cfg)


def _report_comment_message(reader: Reader, row: sqlite3.Row, public_url: str) -> str:
    """`postman: [ev N] comment on report 12: run crewhub report show --project acme-press 12
    --comments by owner (<url>#c-ID)` (CL-498), never over `MAX_DELIVERY_LINE`. Like the DM line it
    POINTS and carries no text of anyone: not the title, the summary or the comment, only the
    number, the project slug, the author's id and the ids, each made one line."""
    report = reader.query_one(
        "SELECT r.number, p.slug FROM reports r JOIN projects p ON p.id = r.project_id"
        " WHERE r.id = ?",
        (row["report_id"],),
    )
    event = reader.query_one("SELECT actor_id FROM events WHERE seq = ?", (row["event_seq"],))
    assert report is not None and event is not None
    slug, number = one_line(str(report["slug"])), int(report["number"])
    comment = one_line(str(row["report_comment_id"]))
    # The core always fits (the slug once, a number, fixed words); the author and the link are added
    # only while the whole line stays under the client's cap (`MAX_DELIVERY_LINE`), actor clipped.
    line = (
        f"postman: [ev {row['event_seq']}] comment on report {number}:"
        f" run crewhub report show --project {slug} {number} --comments"
    )
    by = f" by {clip(one_line(str(event['actor_id'])), 40)}"
    url = f" ({public_url.rstrip('/')}/p/{slug}/reports/{number}#c-{comment})"
    for extra in (by, url):
        if len(line) + len(extra) <= MAX_DELIVERY_LINE:
            line += extra
    return line


def stall_members(reader: Reader, row: sqlite3.Row) -> list[sqlite3.Row]:
    """The tickets a `stalled` delivery speaks about (CL-76): every ticket whose open stalled
    episode has it attached (`ticket_watch.delivery_id`), by key. One ticket unless the tick
    nudged several tickets of the same lead together."""
    return reader.query(
        "SELECT t.id, t.key, w.quiet_since, w.nudges FROM ticket_watch w"
        " JOIN tickets t ON t.id = w.ticket_id"
        " WHERE w.delivery_id = ? AND w.state = 'stalled' ORDER BY t.key",
        (row["id"],),
    )


def stall_live_members(
    reader: Reader,
    row: sqlite3.Row,
    now: datetime | None = None,
    cfg: "WatchdogConfig | None" = None,
) -> list[sqlite3.Row]:
    """`stall_members` that still have a reason to be named: still held by the recipient and
    watched, with no allowlisted activity since the nudge was made. The rest of the send-time rule
    (snapshot, switches) is `stall_send_check`'s; this part needs neither."""
    from crewhub_loops.domain.watchdog import last_activity_many

    created = parse_iso(str(row["created_at"]))
    out = []
    for m in stall_members(reader, row):
        tid = str(m["id"])
        active = last_activity_many(reader, [tid]).get(tid)
        if stall_delivery_valid(reader, row, tid, now, cfg) and (
            active is None or active <= created
        ):
            out.append(m)
    return out


HANDOFF_CODE = "milestone_handoff"
HANDOFF_WITHDRAWN = "handoff_withdrawn"
HANDOFF_STALE = "handoff_stale"


def _handoff_payload(reader: Reader, row: sqlite3.Row) -> dict[str, object] | None:
    """The parent event's payload when the delivery was made by a milestone hand-off (a
    `ticket.moved` with `code = milestone_handoff`), else `None`."""
    if row["reason"] != "planned":
        return None
    event = reader.query_one("SELECT payload FROM events WHERE seq = ?", (row["event_seq"],))
    payload = None if event is None else json.loads(event["payload"])
    if not isinstance(payload, dict) or payload.get("code") != HANDOFF_CODE:
        return None
    return payload


def _handoff_milestone(reader: Reader, row: sqlite3.Row) -> str | None:
    """`milestone CL-M3 "Checkout redesign", 12 tickets` for a hand-off's delivery, else `None`.

    Ids, the key, the count of the hand-off and the `one_line`, clipped, JSON-quoted title only:
    the milestone's description never reaches the prompt."""
    payload = _handoff_payload(reader, row)
    if payload is None:
        return None
    milestone = reader.query_one(
        "SELECT m.number, m.title, p.key AS project_key FROM milestones m"
        " JOIN projects p ON p.id = m.project_id WHERE m.id = ?",
        (payload.get("milestoneId"),),
    )
    if milestone is None:
        return None
    count = reader.query_one(
        "SELECT count(*) AS n FROM milestone_handoff_tickets WHERE handoff_id = ?",
        (payload.get("handoffId"),),
    )
    n = 0 if count is None else int(count["n"])
    key = one_line(f"{milestone['project_key']}-M{milestone['number']}")
    title = json.dumps(clip(one_line(str(milestone["title"])), 100), ensure_ascii=False)
    return f"milestone {key} {title}, {n} ticket{'' if n == 1 else 's'}"


REPORT_GONE = "report_gone"
INTAKE_OVER = "intake_over"  # `intake_notices.wake_over`
THREADS_OVER = "threads_over"  # `thread_notices.wake_over`


def report_comment_gone(reader: Reader, row: sqlite3.Row) -> str | None:
    """`report_gone` when the report or the comment of a `report_comment` delivery was deleted
    since: nothing is left to read, so it ends `obsolete` unsent."""
    found = reader.query_one(
        "SELECT 1 FROM reports r JOIN report_comments c ON c.report_id = r.id"
        " WHERE r.id = ? AND c.id = ? AND r.deleted_at IS NULL AND c.deleted_at IS NULL",
        (row["report_id"], row["report_comment_id"]),
    )
    return None if found is not None else REPORT_GONE


def generic_send_check(reader: Reader, row: sqlite3.Row) -> str | None:
    """The send-time check of a delivery about a ticket (and of a hand-off's delivery)."""
    from crewhub_loops.domain.features import MILESTONES, feature_enabled

    if (
        row["ticket_id"] is not None
        and has_subtasks(reader)
        and reader.query_one(  # CL-111 S3: held with its parent (again)
            "SELECT 1 FROM tickets t JOIN tickets pr ON pr.id = t.parent_id"
            " WHERE t.id = ? AND pr.held_at IS NOT NULL",
            (row["ticket_id"],),
        )
    ):
        return HANDOFF_STALE
    if _handoff_payload(reader, row) is None:
        return None
    handoff = reader.query_one(
        "SELECT h.milestone_id, h.withdrawn_at FROM milestone_handoff_tickets ht"
        " JOIN milestone_handoffs h ON h.id = ht.handoff_id WHERE ht.delivery_id = ?",
        (row["id"],),
    )
    if handoff is None:
        return HANDOFF_STALE
    if handoff["withdrawn_at"] is not None:
        return HANDOFF_WITHDRAWN
    ticket = reader.query_one(
        "SELECT t.milestone_id, t.status, t.assignee_id, t.archived_at, t.project_id,"
        " p.archived_at AS project_archived_at FROM tickets t"
        " JOIN projects p ON p.id = t.project_id WHERE t.id = ?",
        (row["ticket_id"],),
    )
    if (
        ticket is None
        or ticket["milestone_id"] != handoff["milestone_id"]
        or ticket["status"] != "planned"
        or ticket["archived_at"] is not None
        or ticket["assignee_id"] != row["recipient_id"]
        or ticket["project_archived_at"] is not None
        or not feature_enabled(reader, str(ticket["project_id"]), MILESTONES)
    ):
        return HANDOFF_STALE
    return None


STALL_OBSOLETE = "stall_resolved"
UNBLOCK_OBSOLETE = "blocked_again"
RECIPIENT_INELIGIBLE = "recipient_ineligible"
PROJECT_ARCHIVED = "project_archived"


def stall_delivery_valid(
    reader: Reader,
    row: sqlite3.Row,
    ticket_id: str | None = None,
    now: datetime | None = None,
    cfg: "WatchdogConfig | None" = None,
) -> bool:
    """Pre-send revalidation of a `stalled` delivery (PLAN-watchdog §2.4, T50-lite): its episode is
    still open with this delivery attached, and the ticket is still In progress, watched (not
    excluded: archived, project archived, waiting on a human, deploy or smoke label), and held by
    the recipient, who is still an enabled lead. Anything else = nothing left to nudge about.

    `ticket_id` asks about one ticket a grouped delivery carries (CL-76); default is its owner."""
    from crewhub_loops.domain.watchdog import exclusions  # watchdog imports this module

    tid = str(ticket_id or row["ticket_id"])
    watch = reader.query_one(
        "SELECT 1 FROM ticket_watch WHERE ticket_id = ? AND state = 'stalled' AND delivery_id = ?",
        (tid, row["id"]),
    )
    ticket = reader.query_one("SELECT assignee_id FROM tickets WHERE id = ?", (tid,))
    return (
        watch is not None
        and ticket is not None
        and ticket["assignee_id"] == row["recipient_id"]
        and exclusions(reader, [tid], now=now, cfg=cfg).get(tid, "missing") is None
    )


STALL_DEFER_SECONDS = 120


def stall_send_check(
    reader: Reader,
    row: sqlite3.Row,
    now: datetime,
    cfg: "WatchdogConfig | None" = None,
    *,
    ask: bool = True,
) -> Literal["ok", "obsolete", "defer"]:
    """Revalidate a `stalled` delivery against the CURRENT state, not the tick that made it (§2.4).

    - `obsolete`: the episode is gone or the ticket is no longer watched (`stall_delivery_valid`),
      allowlisted activity happened after the nudge was decided (a new comment, a status change),
      or a member of the lead's group attends it now.
    - `defer`: the group cannot be told (snapshot stale or missing, a lane or session missing) or
      it is in `attention` (nobody working, a member blocked: an idle lead with a blocked worker is
      that): a prompt must not go into an approval dialog or on a guess. Nothing is sent now.
    - `ok`: still unattended and still quiet.

    Before all of that: nudging must still be on. The tick decided under the switches of its time; a
    nudge queued before `CHL_WATCHDOG_MODE` left `nudge` or before the project's `watchdog_nudge`
    flag went off is `obsolete` at claim and at `/started` (no `cfg` = fail closed).

    `ask` False: by what the server itself knows. The plugin that decides is not asked, and what it
    could still refuse stays `ok`."""
    from crewhub_loops.domain.watchdog import (
        WatchdogConfig,
        children_attend,
        observe_groups,
        open_ticket_keys,
        verdict,
    )

    lead = str(row["recipient_id"])
    # A grouped delivery (CL-76) carries several tickets. It goes out while at least one of them
    # still has a reason (`ok`), waits while the rest can only be told later (`defer`) and is
    # obsolete when none is left. For one ticket this is the old rule.
    members = [
        (m, may_nudge(reader, str(m["id"]), cfg, ask=ask))
        for m in stall_live_members(reader, row, now, cfg)
    ]
    quiet = [m for m, may in members if may == "yes"]
    if not quiet:
        return "defer" if any(may == "later" for _, may in members) else "obsolete"
    group = observe_groups(reader, [lead], now=now, cfg=cfg or WatchdogConfig())[lead]
    keys = open_ticket_keys(reader, [lead])[lead]
    now_cfg = cfg or WatchdogConfig()
    # CL-111 S3: a parent whose In-progress subtask's lane attends it now needs no wake (the tick
    # applies the same rule; a lead resuming after the nudge was queued changes no timestamp).
    kid_attended = children_attend(reader, [str(m["id"]) for m in quiet], now=now, cfg=now_cfg)
    kinds = {
        "attended" if str(m["id"]) in kid_attended else verdict(group, str(m["key"]), keys).kind
        for m in quiet
    }
    if "unattended" in kinds:
        return "ok"
    return "defer" if kinds - {"attended"} else "obsolete"


def _shadow_delivery(
    reader: Reader, ticket_id: str, reason: str, mode: str | None, allowed: bool
) -> None:
    """CL-859 W3e-2d: hand the shadow one revalidation by mode (see `ShadowDelivery`). Called only
    with a shadow armed. `mode` is the one the caller's branch read (the same value, once);
    None (no config) = nothing to ask."""

    def make() -> object | None:
        found = reader.query_one("SELECT key, project_id FROM tickets WHERE id = ?", (ticket_id,))
        if mode is None or found is None:
            return None  # nothing to ask: not a loss
        return ShadowDelivery(
            reason, str(found["key"]), str(found["project_id"]), utcnow(), mode, allowed
        )

    shadow_tap.offer(make, "delivery_check", reason, in_tx=True)


def nudging_allowed(
    reader: Reader, ticket_id: str, cfg: "WatchdogConfig | None", reason: str = "stalled"
) -> bool:
    """`may_nudge` where only a yes counts."""
    return may_nudge(reader, ticket_id, cfg, reason) == "yes"


def may_nudge(
    reader: Reader,
    ticket_id: str,
    cfg: "WatchdogConfig | None",
    reason: str = "stalled",
    *,
    ask: bool = True,
) -> Literal["yes", "no", "later"]:
    """The server runs in mode `nudge` AND the ticket's project switched `watchdog_nudge` on.
    Without a config the answer is no: an unconfigured caller must never send.

    `reason`: what is being revalidated (a delivery reason or notification code), for the shadow.
    `later`: the plugin that decides gave no usable answer, so what is queued stays queued.
    `ask` False: neither that plugin nor the shadow is asked."""
    from crewhub_loops.domain.nudge_switch import intervenes

    mode = None if cfg is None else cfg.mode  # read ONCE: the branch and the shadow's copy
    if mode != "nudge":
        if ask and shadow_tap.armed():
            _shadow_delivery(reader, ticket_id, reason, mode, False)
        return "no"
    ticket = reader.query_one("SELECT project_id FROM tickets WHERE id = ?", (ticket_id,))
    allowed = ticket is not None and intervenes(reader, str(ticket["project_id"]))
    # a project that switched it off is core's own refusal: the built-in is not asked
    if ask and allowed and shadow_tap.armed():
        _shadow_delivery(reader, ticket_id, reason, mode, True)
    if ask and allowed and plugin_answers.decides(plugin_answers.NUDGES):  # CL-859

        def question() -> ShadowDelivery:
            found = reader.query_one(
                "SELECT key, project_id FROM tickets WHERE id = ?", (ticket_id,)
            )
            assert found is not None
            key, project_id = str(found["key"]), str(found["project_id"])
            return ShadowDelivery(reason, key, project_id, utcnow(), "nudge", True)

        answer = plugin_answers.ask(plugin_answers.NUDGES, question, reader)
        return "later" if answer is None else "yes" if answer else "no"
    return "yes" if allowed else "no"


WATCHDOG_ALERT_CODES = frozenset({"attention", "stalled_unanswered"})
PLANNED_CODES = frozenset({"planned_stale", "planned_stale_late"})  # CL-102: their own claim check


def _is_nudge_notification(row: sqlite3.Row | Mapping[str, Any]) -> bool:
    """A notification that exists because the watchdog nudges: its attention and escalation
    notices, and the uncertain/unroutable alerts of a nudge's own delivery. (Unsent-input reports
    are not: they do not depend on nudging.)"""
    return str(row["code"]) in WATCHDOG_ALERT_CODES or (
        str(row["code"]) in ("uncertain", "unroutable") and row["delivery_reason"] == "stalled"
    )


WAITED_LONG = timedelta(minutes=10)  # after this a nudge goes alone: one a minute


def _waited_long(row: sqlite3.Row | Mapping[str, Any], now: datetime) -> bool:
    return (
        plugin_answers.decides(plugin_answers.NUDGES)
        and parse_iso(str(row["created_at"])) <= now - WAITED_LONG
    )


def goes_last(row: sqlite3.Row | Mapping[str, Any], now: datetime) -> bool:
    """A notice of the watchdog that waited long for the plugin: what is new goes before it."""
    nudge = _is_nudge_notification(row) or str(row["code"]) in PLANNED_CODES
    return nudge and _waited_long(row, now)


def _others_first(reader: Reader, row: sqlite3.Row, now: datetime) -> bool:
    """A nudge that waited long lets everything else that is due for its agent go first."""
    return (
        _waited_long(row, now)
        and reader.query_one(
            "SELECT 1 FROM deliveries WHERE recipient_id = :recipient AND id != :id"  # noqa: S608
            " AND reason != 'lane' AND (reason != 'stalled' OR created_at > :long)"
            f" AND {_due_sql()}",
            {
                "recipient": row["recipient_id"],
                "id": row["id"],
                "long": to_iso(now - WAITED_LONG),
                **delivery_wait.hold_params(now),
            },
        )
        is not None
    )


def _another_just_went(reader: Reader, row: sqlite3.Row, now: datetime) -> bool:
    """What waited long for the plugin that decides goes one a minute, not all at once."""
    if not _waited_long(row, now):
        return False
    codes = json.dumps(sorted(WATCHDOG_ALERT_CODES | PLANNED_CODES))
    return (
        reader.query_one(
            "SELECT 1 FROM ticket_watch w JOIN deliveries d ON d.id = w.delivery_id"
            " WHERE d.state IN ('claimed', 'forwarded') AND d.updated_at > :since"
            " UNION ALL SELECT 1 FROM notifications WHERE claimed_at > :since"
            " AND code IN (SELECT value FROM json_each(:codes)) LIMIT 1",
            {"since": to_iso(now - timedelta(minutes=1)), "codes": codes},
        )
        is not None
    )


def _about_nothing_open(reader: Reader, row: sqlite3.Row) -> bool:
    """No ticket of this alert is still open: finished while the alert waited for the plugin."""
    return (
        plugin_answers.decides(plugin_answers.NUDGES)
        and str(row["code"]) in WATCHDOG_ALERT_CODES
        and reader.query_one(
            "SELECT 1 FROM ticket_watch w JOIN tickets t ON t.id = w.ticket_id"
            " WHERE (w.escalation_notification_id = ? OR w.ticket_id = ?) AND w.state IS NOT NULL"
            " AND t.status = 'in_progress' AND t.archived_at IS NULL LIMIT 1",
            (row["id"], row["ticket_id"]),
        )
        is None
    )


def _defer(tx: Tx, row: sqlite3.Row, now: datetime) -> None:
    """Back to `pending`, due later, attempts untouched, no comment, no alert."""
    tx.execute(
        "UPDATE deliveries SET state = 'pending', attempt_id = NULL, attempt_started_at = NULL,"
        " lease_until = NULL, next_attempt_at = ?, updated_at = ? WHERE id = ?"
        " AND (state = 'pending' OR (state = 'claimed' AND attempt_started_at IS NULL))",
        (iso_after(STALL_DEFER_SECONDS, base=now), to_iso(now), row["id"]),
    )


LANE_BUSY_SECONDS = 10  # a busy lead or recipient: look again in 10 s, no attempt used
LANE_STALE_SECONDS = 60 * 60  # a lane wake nobody could type in an hour is over
LANE_OBS_FRESH_SECONDS = 10  # the recipient's newest lane observation must be this fresh
BUSY_CODES = ("lead_busy", "recipient_busy")
LANE_RESOLVED = "lane_resolved"
LANE_NOT_ALLOWED = (
    "not_allowed"  # the CURRENT mode, lane allowlist or lead list no longer allows the wake
)
LANE_STALE = "lane_stale"
LANE_ACKED = (
    "lane_acked"  # a lead or an admin acknowledged the quiet episode after the wake was queued
)
LANE_QUIETED = "lane_quieted"  # a quiet mark runs on the lane


# CL-467: who "every lead" is: an agent of the role `lead` in this installation's inventory,
# switched on, not an external bot, not a builder reader, not superseded by a successor. ONE
# fragment, used by the SQL judgements here and by `lanes.is_installation_lead`, so the two can
# never disagree. Builders, workers, probes, routers and a stand-in under another name are never
# "every lead".
LEAD_AGENT_SQL = (
    "SELECT principal_id FROM agents WHERE role = 'lead' AND disabled = 0 AND external = 0"
    " AND is_builder_reader = 0 AND successor_id IS NULL"
)


def _nudge_params() -> dict[str, Any]:
    """The CURRENT lists a lane wake is judged by, as the parameters of the SQL judgements. Read at
    every judgement, so a changed setting or a restarted API applies to a wake that was queued
    earlier. An EMPTY list is no limit (CL-467): `all_lanes` / `all_leads` say so, and "every lead"
    is the agents of `lanes.LEAD_AGENT_SQL` in the query itself."""
    from crewhub_loops.domain.lanes import nudge_lanes, nudge_leads

    lanes_, leads_ = nudge_lanes(), nudge_leads()
    return {
        "lanes": json.dumps(sorted(lanes_)),
        "leads": json.dumps(sorted(leads_)),
        "all_lanes": int(not lanes_),
        "all_leads": int(not leads_),
    }


def _mode_is_nudge(reader: Reader) -> bool:
    from crewhub_loops.domain import features

    state = features.get_global_feature(reader, features.LANE_WAKES)
    return (
        str(state.value) == "nudge"
        and features.LANE_NUDGE_AVAILABLE
        and not features.lane_wakes_forced_off()  # the operator's brake: the claim and send too
    )


def lane_allowed(reader: Reader, row: sqlite3.Row) -> bool:
    """A lane wake may be typed only while `lane_wakes` is `nudge` AND its lane is on the allowlist
    AND its lead is a nudge lead, by the settings of NOW (`domain/lanes.py`, `nudge_lanes`). The
    alert opened under the rules of its day; the wake is sent under the rules of its hour."""
    from crewhub_loops.domain.lanes import nudge_allows

    alert = reader.query_one(
        "SELECT name, lead_id FROM lane_alerts WHERE id = ?", (row["lane_alert_id"],)
    )
    return (
        alert is not None
        and _mode_is_nudge(reader)
        and nudge_allows(
            reader, str(alert["name"]), None if alert["lead_id"] is None else str(alert["lead_id"])
        )
    )


def lane_send_check(reader: Reader, row: sqlite3.Row, now: datetime) -> str:
    """The verdict on a pending `lane` delivery (PLAN-wake §3c): `resolved` (the alert is no longer
    open: the episode ended), `not_allowed` (the current mode, lane allowlist or lead list does not
    allow this wake any more), `stale` (pending for over 60 minutes), `busy` (the recipient's newest
    lane observation is not a fresh `idle` or `done`: it is working, blocked, unseen or too old) or
    `ok`. Only a not-yet-started attempt is asked."""
    alert = reader.query_one("SELECT * FROM lane_alerts WHERE id = ?", (row["lane_alert_id"],))
    if alert is None or alert["state"] != "open":
        return "resolved"
    marked = lane_marks.of_alert(
        reader, alert, now
    )  # an ack or a quiet mark set after the alert opened
    if marked is not None:
        return marked
    if not lane_allowed(reader, row):
        return "not_allowed"
    recipient = identity_migration.resolve_alias(reader, str(row["recipient_id"])) or str(
        row["recipient_id"]
    )  # a wake to the old name of a renamed lead is about its successor
    created = parse_iso(str(row["created_at"]))
    if (now - created).total_seconds() > LANE_STALE_SECONDS:
        return "stale"
    seen = reader.query_one(
        "SELECT o.host, o.session, o.status, o.received_at FROM lane_observations o"
        " JOIN agents a ON a.herdr_session = o.session WHERE a.principal_id = ?"
        " AND o.name = ? ORDER BY o.received_at DESC LIMIT 1",
        (recipient, recipient),
    )
    if seen is None or seen["status"] not in ("idle", "done"):
        return "busy"
    return "ok" if _lane_seen_fresh(reader, seen, now) else "busy"


def _lane_seen_fresh(reader: Reader, seen: sqlite3.Row, now: datetime) -> bool:
    """The lead's state is its newest observation. The watcher posts a lane when it changes, so the
    state is also current while the watcher keeps covering the lead's OWN session (same host and
    session) with `ok: true`: then a quiet idle lead is still idle. The coverage entry of another
    session, or of a session that failed to probe (`ok: false`), never refreshes it; each entry has
    the time its own sweep was accepted (`at`)."""
    stamps = [str(seen["received_at"])]
    health = reader.query_one(
        "SELECT received_at, sessions FROM lane_watch_health WHERE host = ?", (seen["host"],)
    )
    if health is not None:
        try:
            for entry in json.loads(str(health["sessions"])):
                if isinstance(entry, dict) and entry.get("name") == seen["session"]:
                    if entry.get("ok") is True and entry.get("at"):  # no `at`, no coverage
                        stamps.append(str(entry["at"]))
        except (TypeError, ValueError):
            pass
    try:
        newest = max(parse_iso(stamp) for stamp in stamps)
    except ValueError:
        return False
    return (now - newest).total_seconds() <= LANE_OBS_FRESH_SECONDS


# not typed yet: pending, or claimed whose lease ran out before /started (a crashed postman)
_UNSTARTED_SQL = (
    "(d.state = 'pending' OR (d.state = 'claimed'"
    " AND (d.lease_until < :now OR d.lease_until > :hold_end)"
    " AND d.attempt_started_at IS NULL))"
)

_ELIGIBLE_LANE_SQL = (
    # One query, the whole eligibility in its WHERE: no row limit before the filter, so wakes of
    # busy leads, however many, never hide an eligible one. A wake qualifies when it is due, its
    # alert is open and no older than an hour, no restart of the lane is running, and the lead's
    # newest observation says idle/done and is current: itself <= `fresh` old, or the watcher's
    # coverage of the lead's OWN host+session (`ok: true`, entry time `at`) is.
    "SELECT d.* FROM deliveries d"  # noqa: S608 - the fragments are constants of lane_marks
    " JOIN lane_alerts la ON la.id = d.lane_alert_id AND la.state = 'open'"
    " JOIN agents ra ON ra.principal_id = d.recipient_id"
    # a wake to the old name of a renamed lead is about its successor (one hop here: the lane-due
    # read moves nothing, so it cannot wait for the claim to retarget the row)
    " JOIN agents a ON a.principal_id = CASE WHEN ra.disabled = 1 AND ra.successor_id IS NOT NULL"
    "  THEN ra.successor_id ELSE ra.principal_id END"
    " JOIN lane_observations o ON o.session = a.herdr_session AND o.name = a.principal_id"
    " WHERE d.reason = 'lane'"
    # CL-314: nothing for an external agent is ever claimed, a lane wake included
    " AND ra.external = 0 AND a.external = 0"
    # CL-329: a lead whose login expired is typed nothing, a wake included
    " AND d.recipient_id NOT IN (SELECT agent_id FROM agent_login_state WHERE cleared_at IS NULL)"
    f" AND a.principal_id NOT IN {delivery_wait.HELD_SQL}"  # CL-925, by the name it goes to
    f" AND a.principal_id NOT IN {_IN_HAND_SQL}"
    " AND ((d.state = 'pending' AND (d.next_attempt_at IS NULL"
    " OR d.next_attempt_at <= :now)) OR (d.state = 'claimed'"
    " AND (d.lease_until < :now OR d.lease_until > :hold_end)"
    " AND d.attempt_started_at IS NULL))"
    " AND d.created_at >= :stale"
    # the CURRENT rules (mode, lane allowlist, lead list): a wake they no longer allow is never due
    " AND :nudge = 1 AND (:all_lanes = 1 OR la.name IN (SELECT value FROM json_each(:lanes)))"
    # an ack or a quiet mark of the lane (set after the alert opened): a quiet wake is never due
    " AND NOT (la.kind = 'quiet' AND ("
    + lane_marks.ACKED_SQL
    + " OR "
    + lane_marks.QUIETED_SQL
    + "))"
    " AND ((:all_leads = 0 AND la.lead_id IN (SELECT value FROM json_each(:leads)))"
    " OR (:all_leads = 1 AND la.lead_id IN (" + LEAD_AGENT_SQL + ")))"
    " AND o.status IN ('idle', 'done')"
    " AND o.received_at = (SELECT max(o2.received_at) FROM lane_observations o2"
    "  WHERE o2.session = o.session AND o2.name = o.name)"
    " AND (o.received_at >= :fresh OR EXISTS (SELECT 1 FROM lane_watch_health h,"
    "  json_each(h.sessions) j WHERE h.host = o.host"
    "  AND json_extract(j.value, '$.name') = o.session AND json_extract(j.value, '$.ok') = 1"
    "  AND json_extract(j.value, '$.at') >= :fresh))"
    # in turn, as the other deliveries: first the lead whose wake was tried longest ago (CL-932)
    " ORDER BY (SELECT max(t.updated_at) FROM deliveries t"
    "  WHERE t.recipient_id = d.recipient_id AND t.reason = 'lane'"
    "  AND t.updated_at > t.created_at AND t.updated_at <= :now), d.rowid"
    " LIMIT 1"
)


def _eligible_lane_row(reader: Reader, now: datetime) -> sqlite3.Row | None:
    return reader.query_one(
        _ELIGIBLE_LANE_SQL,
        {
            **_nudge_params(),
            "nudge": int(_mode_is_nudge(reader)),
            **delivery_wait.hold_params(now),
            "stale": to_iso(now - timedelta(seconds=LANE_STALE_SECONDS)),
            "fresh": to_iso(now - timedelta(seconds=LANE_OBS_FRESH_SECONDS)),
        },
    )


def lane_due(reader: Reader, *, now: datetime | None = None) -> bool:
    """Is a `lane` wake claimable now: the claim's own query, the same migration freeze."""
    if identity_migration.dispatch_paused(reader):
        return False
    return _eligible_lane_row(reader, now or utcnow()) is not None


def _pick_lane_row(tx: Tx, moment: datetime, actor_id: str) -> sqlite3.Row | None:
    """The oldest due lane wake that may be typed now, by one query. Dead wakes are settled first;
    wakes of busy leads are not touched at all."""
    settle_dead_lane_wakes(tx, moment, actor_id)
    row = _eligible_lane_row(tx, moment)
    return None if row is None else row


def _defer_busy(tx: Tx, row: sqlite3.Row, now: datetime, delay: float = LANE_BUSY_SECONDS) -> None:
    """Back to `pending` for a busy recipient: attempts untouched, no comment. `delay` 0 = due at
    once (a busy LEAD: the wake is held by the lead's own lane state, not by a timer)."""
    tx.execute(
        "UPDATE deliveries SET state = 'pending', attempt_id = NULL, attempt_started_at = NULL,"
        " lease_until = NULL, next_attempt_at = ?, updated_at = ? WHERE id = ?"
        " AND (state = 'pending' OR (state = 'claimed' AND attempt_started_at IS NULL))",
        (None if delay <= 0 else iso_after(delay, base=now), to_iso(now), row["id"]),
    )


def _alias_retarget(tx: Tx, row: sqlite3.Row) -> sqlite3.Row:
    """A late delivery of a renamed agent goes to its successor, if no attempt started.

    The old name is an alias (`identity_migration.resolve_alias`): it stands for the successor and
    holds nothing itself. A started or uncertain delivery is never touched: no replay."""
    if row["state"] not in ("pending", "claimed") or row["attempt_started_at"] is not None:
        return row
    target = identity_migration.resolve_alias(tx, str(row["recipient_id"]))
    if target is None:
        return row
    tx.execute(
        "UPDATE deliveries SET recipient_id = ?, updated_at = ? WHERE id = ? AND"
        " attempt_started_at IS NULL AND state IN ('pending', 'claimed')",
        (target, now_iso(), row["id"]),
    )
    return get_delivery(tx, str(row["id"]))


def _pointer_project(reader: Reader, row: sqlite3.Row, columns: str) -> sqlite3.Row | None:
    """The project of a delivery that is about a ticket, a report or (CL-497) a scheduled run:
    `columns` of `projects p`, or None when the thing is gone."""
    if row["report_id"] is not None:
        table, pointer = "reports", row["report_id"]
    elif row["scheduled_run_id"] is not None:
        table, pointer = "scheduled_task_runs", row["scheduled_run_id"]
    else:
        table, pointer = "tickets", row["ticket_id"]
    return reader.query_one(
        f"SELECT {columns} FROM {table} t JOIN projects p ON p.id = t.project_id"  # noqa: S608
        " WHERE t.id = ?",
        (pointer,),
    )


def recipient_ineligible(reader: Reader, row: sqlite3.Row) -> str | None:
    """Pre-send revalidation of any delivery (PLAN-projects §3, T50): the `last_error` code that
    ends it as `unroutable`, or `None` when it may go out. The recipient must still be an enabled
    agent with the role `lead` (a lead change, a disabling or a role change since the delivery was
    made) and the ticket's project must not be archived. Only a not-yet-started attempt is asked:
    a receipt of a started one stays valid. The kind says which rule (CL-592.4)."""
    return _kind(row).recipient_rule(reader, row)


def lead_ineligible(reader: Reader, row: sqlite3.Row, *, project: bool) -> str | None:
    """The lead rule: the recipient is an enabled lead (not a viewer) and, when `project`, the
    project of what the delivery is about is not archived."""
    agent = get_principal(reader, str(row["recipient_id"]))
    if (
        agent is None
        or agent["kind"] != "agent"
        or agent["agent_role"] != "lead"
        or bool(agent["agent_disabled"])
        or bool(agent["agent_viewer"])  # L1: a viewer cannot pick work up
    ):
        return RECIPIENT_INELIGIBLE
    if not project:
        return None
    found = _pointer_project(reader, row, "p.archived_at")
    if found is None or found["archived_at"] is not None:
        return PROJECT_ARCHIVED
    return None


def claim(
    db: Database,
    bus: Bus | None,
    *,
    public_url: str,
    actor_id: str,
    now: datetime | None = None,
    watchdog_cfg: "WatchdogConfig | None" = None,
    reason: str | None = None,
) -> dict[str, object] | None:
    """Claim the oldest due delivery: new `attempt_id`, 120 s lease. `None` when nothing is due.
    With `reason` only that kind is claimed, so a fast path for one kind skips the rest."""
    moment = now or utcnow()
    held = shadow_tap.hold()  # what the shadow is offered in the transaction waits for its commit
    with held, write_tx(db, bus, after_commit=held.after_commit) as tx:
        if identity_migration.dispatch_paused(tx):
            return None  # an identity migration holds the freeze: claims answer 204
        while True:
            if reason == "lane":
                picked = _pick_lane_row(tx, moment, actor_id)
                if picked is None:
                    return None
                rows = [picked]
            else:
                rows = list_deliveries(
                    tx,
                    due=True,
                    limit=1,
                    now=moment,
                    transport=True,
                    reason=reason,
                    skip_lane=reason is None,
                )
            if not rows:
                return None
            row = _alias_retarget(tx, rows[0])
            if row["recipient_id"] != rows[0]["recipient_id"]:
                continue  # moved to its new name: picked again if nothing keeps that one waiting
            if _is_external(tx, str(row["recipient_id"])):
                # CL-314: never claimed, whatever picked it (the list excludes them; this is the
                # claim's own refusal). Not now, and not by this claim again.
                _defer(tx, row, moment)
                continue
            kind = _kind(row)
            verdict = _before_send(tx, row, moment, watchdog_cfg)
            if verdict is not None and verdict.action == "defer":
                _defer(tx, row, moment)  # not now: nothing is sent, the queue moves on
                continue
            if verdict is not None:
                # Nothing left to send (the draft was deleted, the stall is over, the ticket is
                # blocked again, the hand-off was undone or changed hands ...): settle it here,
                # unsent, so it cannot starve the queue behind it.
                claimed = tx.execute(
                    "UPDATE deliveries SET state = 'claimed', updated_at = :now"  # noqa: S608
                    f" WHERE id = :id AND {_due_sql()}",
                    {**delivery_wait.hold_params(moment), "id": row["id"]},
                )
                if claimed.rowcount == 1:
                    _settle_withdrawn(tx, row, actor_id, verdict.code)
                continue
            ineligible = recipient_ineligible(tx, row)
            if ineligible is not None:
                # The recipient is no longer an enabled lead, or the project was archived since this
                # delivery was made: never route it. Settle it here so it cannot starve the queue.
                claimed = tx.execute(
                    "UPDATE deliveries SET state = 'claimed', updated_at = :now"  # noqa: S608
                    f" WHERE id = :id AND {_due_sql()}",
                    {**delivery_wait.hold_params(moment), "id": row["id"]},
                )
                if claimed.rowcount == 1:
                    _finish(
                        tx,
                        row,
                        state="unroutable",
                        code=ineligible,
                        actor_id=actor_id,
                        system_code="unroutable",
                        notify=True,
                    )
                continue
            session = _session(tx, row)
            if not session:
                # Never hand postman a delivery without a herdr session: settle it here.
                claimed = tx.execute(
                    "UPDATE deliveries SET state = 'claimed', updated_at = :now"  # noqa: S608
                    f" WHERE id = :id AND {_due_sql()}",
                    {**delivery_wait.hold_params(moment), "id": row["id"]},
                )
                if claimed.rowcount == 1:
                    _finish(
                        tx,
                        row,
                        state="unroutable",
                        code="session_missing",
                        actor_id=actor_id,
                        system_code="unroutable",
                        notify=True,
                    )
                continue
            attempt_id = new_id("ax_")
            lease_until = iso_after(LEASE_SECONDS, base=moment)
            from crewhub_loops.domain import delivery_summary  # noqa: PLC0415 - import cycle

            summary = delivery_summary.line(tx, row, attempt_id, session, moment, watchdog_cfg)
            try:
                with tx.savepoint():
                    cur = tx.execute(
                        "UPDATE deliveries SET state = 'claimed', attempt_id = :attempt,"  # noqa: S608
                        f" lease_until = :lease, attempt_started_at = NULL,"
                        f" attempted_session = :session,"
                        f" updated_at = :now"
                        f" WHERE id = :id AND {_due_sql()}",
                        {
                            "attempt": attempt_id,
                            "lease": lease_until,
                            "session": session,
                            **delivery_wait.hold_params(moment),
                            "id": row["id"],
                        },
                    )
                    if cur.rowcount != 1:
                        return None
                    _emit_updated(tx, row, "claimed", actor_id)
                    message = summary or _route_message(tx, row, public_url, moment, watchdog_cfg)
            except plugin_answers.NotYetError:
                _defer(tx, row, moment)  # this nudge has no words now: only this one waits
                continue
            fresh = get_delivery(tx, str(row["id"]))
            return {
                "delivery": fresh,
                "attempt_id": attempt_id,
                "lease_until": lease_until,
                "route": {
                    "session": session,
                    # a builder run is typed into the worker's pane, named like its lane
                    "agent": kind.route_agent(tx, row),
                    "message": message,
                },
            }


def _before_send(
    tx: Tx, row: sqlite3.Row, now: datetime, cfg: "WatchdogConfig | None"
) -> ClaimVerdict | None:
    """Is there still something to say? The kind's own reason first (a deleted draft, a stall that
    is over, a ticket blocked again), then the send-time check every kind has (hand-off undone,
    comment gone)."""
    verdict = _kind(row).pre_claim(tx, row, now, cfg)
    if verdict is not None:
        return verdict
    code = _kind(row).send_check(tx, row)
    return None if code is None else ClaimVerdict("settle", code)


def may_go(
    tx: Tx, row: sqlite3.Row, session: str, now: datetime, cfg: "WatchdogConfig | None"
) -> bool:
    """Would the claim hand this one out too, to the same session?"""
    return (
        _before_send(tx, row, now, cfg) is None
        and recipient_ineligible(tx, row) is None
        and _session(tx, row) == session
    )


RELEASE_WITHDRAWN = "release_deleted"


def _release_exists(reader: Reader, row: sqlite3.Row) -> bool:
    return (
        reader.query_one("SELECT 1 FROM releases WHERE ticket_id = ?", (row["ticket_id"],))
        is not None
    )


def settle_obsolete(tx: Tx, row: sqlite3.Row, actor_id: str, code: str) -> None:
    """End a not-yet-sent delivery as `obsolete` with `last_error = code`, no system comment, no
    coordinator alert (the relations module supersedes stale `unblocked` lines with this)."""
    _settle_withdrawn(tx, row, actor_id, code)


def _settle_withdrawn(
    tx: Tx, row: sqlite3.Row, actor_id: str, code: str = RELEASE_WITHDRAWN
) -> None:
    """End a delivery that no longer has work: state `obsolete`, `last_error = code`
    (`release_deleted`, `publish_withdrawn`). No system comment (nothing was forwarded) and no
    coordinator alert."""
    _finish(
        tx,
        row,
        state="obsolete",
        code=code,
        actor_id=actor_id,
        system_code=None,
        notify=False,
    )
    _kind(row).on_withdrawn(tx, row, code)  # a scheduled run ends with its delivery (CL-497)


def _session(tx: Tx, row: sqlite3.Row) -> str:
    """The herdr session of the line, as the kind of the delivery says (CL-592.4)."""
    return _kind(row).session(tx, row)


def recipient_session(tx: Tx, row: sqlite3.Row, *, project: bool) -> str:
    """The recipient agent's herdr session, else (when `project`) the project's session, else ''."""
    agent = get_principal(tx, str(row["recipient_id"]))
    if agent is not None and agent["herdr_session"]:
        return str(agent["herdr_session"])
    if not project:
        return ""
    found = _pointer_project(tx, row, "p.herdr_session")
    return str(found["herdr_session"]) if found is not None and found["herdr_session"] else ""


def _emit_updated(
    tx: Tx, row: sqlite3.Row, state: str, actor_id: str, code: str | None = None
) -> None:
    payload = {"deliveryId": str(row["id"]), "state": state}
    if code is not None:
        payload["code"] = code
    payload |= _kind(row).event_extra(tx, row)  # dmThreadId of a message, laneAlertId of a wake
    if row["report_id"] is not None:
        payload["reportId"] = str(row["report_id"])
    if row["scheduled_run_id"] is not None:
        payload["scheduledRunId"] = str(row["scheduled_run_id"])
    from crewhub_loops.domain import delegations  # noqa: PLC0415 - import cycle

    grant = delegations.attribution(
        tx, actor_id
    )  # a delivery settled by a write made for a person (CL-152)
    if grant is not None:
        payload |= {"onBehalfOf": grant.user_id, "delegationId": grant.id}
    tx.emit(
        "delivery.updated",
        actor_id=actor_id,
        ticket_id=None if row["ticket_id"] is None else str(row["ticket_id"]),
        payload=payload,
    )


def _current(tx: Tx, delivery_id: str, attempt_id: str) -> sqlite3.Row:
    """The delivery if `attempt_id` is its current attempt, else 409 `stale_attempt`."""
    row = get_delivery(tx, delivery_id)
    if row["attempt_id"] is None or row["attempt_id"] != attempt_id:
        raise ApiError("stale_attempt", "This attempt was superseded")
    return row


def _write_notice(tx: Tx, row: sqlite3.Row, code: str, reason: str | None = None) -> bool:
    """Write the `notifications` row once per (delivery, code); True when it was new.
    DM alerts go to the message author instead of the coordinator. For
    `unroutable` the reason (`last_error`) is part of the key: a delivery that was requeued and is
    refused for a different reason tells the coordinator again (the table is also unique per
    delivery and code, so the earlier row, once the coordinator has been told, gives way to the new
    one)."""
    recipient_id = coordinator_id(tx) or ""
    to_coordinator = row["reason"] != "dm"
    if row["reason"] == "dm":
        message = tx.query_one(
            "SELECT author_id FROM dm_messages WHERE id = ?", (row["dm_message_id"],)
        )
        if message is None:
            return False
        recipient_id = str(message["author_id"])
    recipient_id = identity_migration.resolve_alias(tx, recipient_id) or recipient_id
    if not recipient_id or get_principal(tx, recipient_id) is None:
        return False
    now = now_iso()
    key = f"d:{row['id']}:{code}" + (f":{reason}" if code == "unroutable" and reason else "")
    if key != f"d:{row['id']}:{code}":
        if tx.query_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None:
            return False
        tx.execute(
            "DELETE FROM notifications WHERE delivery_id = ? AND code = ?"
            " AND (sent_at IS NOT NULL OR outcome IS NOT NULL)",
            (row["id"], code),
        )
    cur = tx.execute(
        "INSERT OR IGNORE INTO notifications"
        " (id, delivery_id, recipient_id, code, created_at, dedupe_key, to_coordinator)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            new_id(PREFIXES["notification"]),
            row["id"],
            recipient_id,
            code,
            now,
            key,
            int(to_coordinator),
        ),
    )
    if cur.rowcount == 1 and row["reason"] != "dm":
        tx.execute(
            "UPDATE deliveries SET gman_notified_at = COALESCE(gman_notified_at, ?) WHERE id = ?",
            (now, row["id"]),
        )
    return cur.rowcount == 1


def _finish(
    tx: Tx,
    row: sqlite3.Row,
    *,
    state: str,
    code: str | None,
    actor_id: str,
    system_code: str | None,
    notify: bool,
) -> bool:
    tx.execute(
        "UPDATE deliveries SET state = ?, last_error = COALESCE(?, last_error), lease_until = NULL,"
        " updated_at = ?"
        " WHERE id = ?",
        (state, code, now_iso(), row["id"]),
    )
    _emit_updated(tx, row, state, actor_id, code if code in (SETTLED, READ) else None)
    if system_code is not None and row["ticket_id"] is not None:  # a ticket's thread only
        comments_service.add_system_comment(tx, row, system_code, code)
    return _write_notice(tx, row, state, code or row["last_error"]) if notify else False


def started(
    db: Database,
    bus: Bus | None,
    delivery_id: str,
    attempt_id: str,
    now: datetime | None = None,
    watchdog_cfg: "WatchdogConfig | None" = None,
) -> None:
    """Persisted by postman before the side effect; a repeat is a no-op.

    After the lease expired the delivery is due again (another claim may take it): `stale_attempt`.
    """
    outcome = ""
    reason: str | None = None
    moment = now or utcnow()
    held = shadow_tap.hold()
    with held, write_tx(db, bus, after_commit=held.after_commit) as tx:
        row = _current(tx, delivery_id, attempt_id)
        if row["state"] != "claimed":
            raise ApiError("stale_attempt", "This attempt is no longer claimed")
        if row["attempt_started_at"] is None:
            if row["lease_until"] is not None and str(row["lease_until"]) < to_iso(now or utcnow()):
                raise ApiError("stale_attempt", "The lease of this attempt expired")
            row = _alias_retarget(tx, row)
            checks = _kind(row).start_checks(tx, row, moment, watchdog_cfg)
            check = checks.stall
            lane_verdict = checks.lane
            lane_over = lane_verdict in ("resolved", "stale", "not_allowed", "acked", "quieted")
            lane_busy = lane_verdict == "busy" or checks.busy
            unblock_gone = checks.unblock_gone
            stale = _kind(row).send_check(tx, row)
            ineligible = (
                None
                if check == "obsolete" or unblock_gone or stale is not None or lane_over
                else recipient_ineligible(tx, row)
            )
            if identity_migration.dispatch_paused(tx):
                # Nothing is typed while an identity migration holds the freeze: back to pending.
                _defer(tx, row, moment)
                _emit_updated(tx, row, "pending", "system")
                outcome = "Dispatch is paused for an identity migration"
                reason = "dispatch_paused"
            elif stale is not None:
                # The hand-off was undone or its ticket changed between the claim and now: nothing
                # is sent, and postman gets 409 with the reason.
                _settle_withdrawn(tx, row, "system", stale)
                outcome = (
                    "The report comment this delivery was about is gone"
                    if stale == REPORT_GONE
                    else "This message about a request in Intake is not for this lead any more"
                    if stale == INTAKE_OVER
                    else "Nothing waits in Threads for this lead any more"
                    if stale == THREADS_OVER
                    else "The hand-off this delivery was about no longer stands"
                )
                reason = stale
            elif lane_busy:
                # The lead started working (or its lane went unseen) after the claim: no start is
                # recorded, no attempt is used, and nothing may be typed. Held until it is idle.
                _defer_busy(tx, row, moment, 0 if _kind(row).retry_at_once else LANE_BUSY_SECONDS)
                tx.execute(
                    "UPDATE deliveries SET last_error = 'lead_busy' WHERE id = ?", (delivery_id,)
                )
                _emit_updated(tx, row, "pending", "system")
                outcome = "The lead is busy: the wake is held"
                reason = "lead_busy"
            elif lane_over:
                # The episode ended (or the wake went stale) between the claim and now: nothing is
                # sent. A `cleared` that comes AFTER this point cannot cancel the send (§3c).
                code = {
                    "resolved": LANE_RESOLVED,
                    "not_allowed": LANE_NOT_ALLOWED,
                    "acked": LANE_ACKED,
                    "quieted": LANE_QUIETED,
                }.get(lane_verdict, LANE_STALE)
                _settle_withdrawn(tx, row, "system", code)
                outcome = (
                    "This wake is not allowed any more"
                    if lane_verdict == "not_allowed"
                    else "The lane alert this wake was about is over"
                )
                reason = code
            elif check == "obsolete":
                # The stall ended between the claim and now: nothing is sent, and postman gets 409.
                # Only a not-yet-started attempt is revalidated: a started one keeps its receipt.
                _settle_withdrawn(tx, row, "system", STALL_OBSOLETE)
                outcome = "The stall this nudge was about is over"
            elif unblock_gone:
                # Blocked again (or Done, archived, held) between the claim and now: same rule.
                _settle_withdrawn(tx, row, "system", UNBLOCK_OBSOLETE)
                outcome = "The ticket is no longer unblocked"
            elif ineligible is not None:
                _finish(
                    tx,
                    row,
                    state="unroutable",
                    code=ineligible,
                    actor_id="system",
                    system_code="unroutable",
                    notify=True,
                )
                outcome = "The recipient can no longer receive this delivery"
                reason = ineligible
            elif check == "defer":
                _defer(tx, row, moment)
                _emit_updated(tx, row, "pending", "system")
                outcome = "The lane cannot be prompted now: try again later"
            else:
                tx.execute(
                    "UPDATE deliveries SET attempt_started_at = ?, updated_at = ? WHERE id = ?",
                    (now_iso(), now_iso(), delivery_id),
                )
                if row["reason"] != "scheduled":
                    delivery_wait.free(tx, str(row["recipient_id"]), moment)
    if outcome:  # raised after the commit: the settlement (or deferral) itself must stay
        raise ApiError("stale_attempt", outcome, None if reason is None else {"reason": reason})


def forwarded(
    db: Database, bus: Bus | None, delivery_id: str, attempt_id: str, actor_id: str
) -> None:
    """Finalize the current attempt from `claimed` or `uncertain` (the sweep may have run)."""
    with write_tx(db, bus) as tx:
        row = _current(tx, delivery_id, attempt_id)
        if row["state"] == "forwarded":
            return
        if row["state"] not in ("claimed", "uncertain"):
            raise ApiError("stale_attempt", "This attempt is no longer active")
        if row["state"] == "uncertain":
            # the send worked: the coordinator must not be told it was uncertain (unless already
            # sent)
            tx.execute(
                "DELETE FROM notifications WHERE delivery_id = ? AND code = 'uncertain'"
                " AND sent_at IS NULL AND claimed_at IS NULL",
                (delivery_id,),
            )
        from crewhub_loops.domain import delivery_summary  # noqa: PLC0415 - import cycle

        for each in (row, *delivery_summary.typed(tx, row)):  # and what its line covered (CL-929)
            _finish(
                tx,
                each,
                state="forwarded",
                code=None,
                actor_id=actor_id,
                system_code="forwarded",
                notify=False,
            )
            _kind(each).on_forwarded(tx, each, actor_id)


def _lane_delivered(tx: Tx, row: sqlite3.Row, actor_id: str) -> None:
    """The wake went out: its alert is `delivered`; when the episode ended after `/started` the line
    still went out (it cannot be recalled), and the alert says so (`resolvedAfterSend`)."""
    alert = tx.query_one("SELECT * FROM lane_alerts WHERE id = ?", (row["lane_alert_id"],))
    if alert is None:
        return
    now = now_iso()
    if alert["state"] == "open":
        from crewhub_loops.domain.lanes import HELD_CATEGORY, emit_alert

        if alert["category"] == HELD_CATEGORY:  # the cap summary is a one-off: typed, so it is over
            evidence = json.loads(str(alert["evidence"]))
            evidence["summaryEnded"] = "typed"  # `changed` is the closed set's word: this says why
            tx.execute(
                "UPDATE lane_alerts SET state = 'resolved', resolution = 'changed',"
                " delivered_at = ?, resolved_at = ?, evidence = ? WHERE id = ?",
                (now, now, json.dumps(evidence), alert["id"]),
            )
        else:
            tx.execute(
                "UPDATE lane_alerts SET state = 'delivered', delivered_at = ? WHERE id = ?",
                (now, alert["id"]),
            )
        emit_alert(tx, str(alert["id"]), actor_id)
        return
    evidence = json.loads(str(alert["evidence"]))
    evidence["resolvedAfterSend"] = True
    tx.execute(
        "UPDATE lane_alerts SET evidence = ?, delivered_at = COALESCE(delivered_at, ?)"
        " WHERE id = ?",
        (json.dumps(evidence), now, alert["id"]),
    )


def retry_later(
    db: Database,
    bus: Bus | None,
    delivery_id: str,
    attempt_id: str,
    code: str,
    actor_id: str,
    now: datetime | None = None,
) -> tuple[str, bool]:
    """Not now. A busy recipient: again in 10 s. A full field, an open question or a herdr that does
    not answer: the RECIPIENT is held (`delivery_wait`), as long as it takes. A scheduled run keeps
    its own rule: again in 300 s, and the third try is the last. A send that started is never put
    back, whatever the reason: it may have been typed."""
    moment = now or utcnow()
    with write_tx(db, bus) as tx:
        row = _current(tx, delivery_id, attempt_id)
        if row["state"] != "claimed":
            raise ApiError("stale_attempt", "This attempt is no longer claimed")
        _not_started(row)
        if code in BUSY_CODES:
            # A busy lead (`lead_busy`, lane wakes only) or a recipient another process is typing
            # to (`recipient_busy`) is a deferral, not a failed attempt: attempts stay as they are.
            kind = _kind(row)
            if code == "lead_busy" and not kind.lead_busy_allowed:
                raise ApiError(
                    "validation_error",
                    "lead_busy is for lane wakes and scheduled runs",
                    {"field": "code"},
                )
            # Again in 10 s, a lane wake too (CL-925): the other typer may look for that long, and a
            # wake that is due at once would be claimed again before anybody else's
            _defer_busy(tx, row, moment)
            tx.execute("UPDATE deliveries SET last_error = ? WHERE id = ?", (code, delivery_id))
            if row["reason"] != "scheduled":
                delivery_wait.seen(tx, str(row["recipient_id"]), moment)
            _emit_updated(tx, row, "pending", actor_id)
            return "pending", False
        if row["reason"] != "scheduled":
            _not_expired(row, moment)
            delivery_wait.hold(tx, str(row["recipient_id"]), code, moment)
            _put_back(tx, row, code, actor_id, moment)
            return "pending", False
        attempts = int(row["attempts"]) + 1
        if attempts >= MAX_ATTEMPTS:
            tx.execute("UPDATE deliveries SET attempts = ? WHERE id = ?", (attempts, delivery_id))
            notify = _finish(
                tx,
                row,
                state="unroutable",
                code=code,
                actor_id=actor_id,
                system_code="unroutable",
                notify=True,
            )
            return "unroutable", notify
        tx.execute(
            "UPDATE deliveries SET state = 'pending', attempts = ?, attempt_id = NULL,"
            " attempt_started_at = NULL, lease_until = NULL, next_attempt_at = ?, last_error = ?,"
            " updated_at = ? WHERE id = ?",
            (
                attempts,
                iso_after(RETRY_DELAY_SECONDS, base=moment),
                code,
                to_iso(moment),
                delivery_id,
            ),
        )
        _emit_updated(tx, row, "pending", actor_id)
        if row["ticket_id"] is not None:
            comments_service.add_system_comment(tx, row, "retrying", code)
        return "pending", False


def _not_started(row: sqlite3.Row) -> None:
    if row["attempt_started_at"] is not None:
        raise ApiError("stale_attempt", "This attempt already started: it cannot be deferred")


def _not_expired(row: sqlite3.Row, now: datetime) -> None:
    """What an attempt saw says nothing about the recipient once its time is over."""
    if row["lease_until"] is None or str(row["lease_until"]) < to_iso(now):
        raise ApiError("stale_attempt", "This attempt took too long")


def _put_back(tx: Tx, row: sqlite3.Row, code: str, actor_id: str, now: datetime) -> None:
    """`pending` again, as due as it was: its recipient is held, not the row. `attempts` counts no
    waits, and `next_attempt_at` stays: it can say when the row was requeued."""
    tx.execute(
        "UPDATE deliveries SET state = 'pending', attempt_id = NULL, lease_until = NULL,"
        " last_error = ?, updated_at = ? WHERE id = ?",
        (code, to_iso(now), row["id"]),
    )
    _emit_updated(tx, row, "pending", actor_id)
    if row["ticket_id"] is not None:
        comments_service.add_system_comment(tx, row, "retrying", code)


def give_up(
    tx: Tx,
    rows: list[sqlite3.Row],
    code: str,
    actor_id: str,
    now: datetime,
    cfg: "WatchdogConfig | None" = None,
) -> bool:
    """End unsent deliveries as `unroutable`, each visibly at its own place (its ticket, its chat
    message). The coordinator gets one line per recipient, however many there are, and the log too.
    One that has nothing to say any more ends silently, as at a claim."""
    recipients: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        verdict = _before_send(tx, row, now, cfg)
        if verdict is not None and verdict.action == "settle":
            _settle_withdrawn(tx, row, actor_id, verdict.code)
            continue
        recipients.setdefault(str(row["recipient_id"]), []).append(row)
    noticed = False
    for recipient, theirs in recipients.items():
        for_coordinator = [r for r in theirs if r["reason"] != "dm"]
        for row in theirs:
            noticed |= _finish(
                tx,
                row,
                state="unroutable",
                code=code,
                actor_id=actor_id,
                system_code="unroutable",
                notify=row["reason"] == "dm" or len(for_coordinator) == 1,
            )
        if for_coordinator:
            line = delivery_wait.given_up_line(recipient, len(for_coordinator), code)
            tx.warnings.append(line)
        if len(for_coordinator) > 1:
            key = f"given_up:{for_coordinator[0]['id']}:{now_iso()}"
            told = notify_coordinator(
                tx, code=delivery_wait.GIVEN_UP_CODE, dedupe_key=key, subject=line
            )
            noticed |= told is not None
    return noticed


def uncertain(
    db: Database, bus: Bus | None, delivery_id: str, attempt_id: str, code: str, actor_id: str
) -> bool:
    """Ambiguous send: never auto-resent. Repeat (or after the sweep) is a no-op -> False."""
    with write_tx(db, bus) as tx:
        row = _current(tx, delivery_id, attempt_id)
        if row["state"] == "uncertain":
            return False
        if row["state"] != "claimed":
            raise ApiError("stale_attempt", "This attempt is no longer claimed")
        return _finish(
            tx,
            row,
            state="uncertain",
            code=code,
            actor_id=actor_id,
            system_code="uncertain",
            notify=True,
        )


def unroutable(
    db: Database,
    bus: Bus | None,
    delivery_id: str,
    attempt_id: str,
    code: str,
    actor_id: str,
    now: datetime | None = None,
    watchdog_cfg: "WatchdogConfig | None" = None,
) -> tuple[str, bool]:
    """`route_refused`: the client cannot use this address; only this delivery ends, at once.
    `agent_missing`: herdr does not know the lane. A lane that restarts is gone for a moment, so
    the recipient is held first; when it was missing at every look for ten minutes, everything that
    waited that long for it ends at once. (the state now, was a notice written)."""
    moment = now or utcnow()
    with write_tx(db, bus) as tx:
        row = _current(tx, delivery_id, attempt_id)
        if row["state"] == "unroutable":
            return "unroutable", False
        if row["state"] != "claimed":
            raise ApiError("stale_attempt", "This attempt is no longer claimed")
        _not_started(row)
        rows = [row]
        if row["reason"] != "scheduled" and code == "agent_missing":
            _not_expired(row, moment)
            recipient, session = str(row["recipient_id"]), str(row["attempted_session"])
            gone = delivery_wait.hold(tx, recipient, code, moment, session)
            rows = delivery_wait.waiting_of(tx, recipient, moment, delivery_id) if gone else []
            # only what would go, asked now, to the session where it was looked for
            rows = [r for r in rows if _session(tx, r) == session]
        notified = give_up(tx, rows, code, actor_id, moment, watchdog_cfg)
        if any(r["id"] == row["id"] for r in rows):
            return str(get_delivery(tx, delivery_id)["state"]), notified
        _put_back(tx, row, code, actor_id, moment)
        return "pending", notified


def settle_dead_lane_wakes(tx: Tx, now: datetime, actor_id: str = "system") -> None:
    """A pending lane wake whose alert is over, or that has waited an hour, ends `obsolete` here
    too, not only when a claim finds it: while the lead is busy nothing claims, and a dead row must
    neither pile up nor outlive its hour. A wake to the old name of a renamed lead moves to its
    successor first. Both by a WHERE, never by a scan of the first N rows."""
    for row in tx.query(
        "SELECT d.* FROM deliveries d JOIN agents a ON a.principal_id = d.recipient_id"  # noqa: S608
        " WHERE d.reason = 'lane' AND " + _UNSTARTED_SQL + " AND a.disabled = 1"
        " AND a.successor_id IS NOT NULL ORDER BY d.rowid LIMIT 200",
        {**delivery_wait.hold_params(now)},
    ):
        _alias_retarget(tx, row)
    cutoff = to_iso(now - timedelta(seconds=LANE_STALE_SECONDS))
    for row in tx.query(
        "SELECT d.*, la.state AS alert_state FROM deliveries d"  # noqa: S608
        " LEFT JOIN lane_alerts la ON la.id = d.lane_alert_id"
        " WHERE d.reason = 'lane' AND " + _UNSTARTED_SQL + ""
        " AND (la.id IS NULL OR la.state != 'open' OR d.created_at < :cutoff)"
        " ORDER BY d.rowid LIMIT 200",
        {**delivery_wait.hold_params(now), "cutoff": cutoff},
    ):
        gone = row["alert_state"] != "open"
        if not gone:  # CL-925: too old because its recipient is in the way: that is said now
            delivery_wait.tell_too_old(tx, str(row["recipient_id"]), now)
        _settle_withdrawn(tx, row, actor_id, LANE_RESOLVED if gone else LANE_STALE)
    for code, mark_sql in (
        (LANE_ACKED, lane_marks.ACKED_SQL),
        (LANE_QUIETED, lane_marks.QUIETED_SQL),
    ):
        for row in tx.query(
            "SELECT d.* FROM deliveries d JOIN lane_alerts la ON la.id = d.lane_alert_id"  # noqa: S608
            " WHERE d.reason = 'lane' AND " + _UNSTARTED_SQL + " AND la.kind = 'quiet'"
            " AND la.state = 'open' AND " + mark_sql + " ORDER BY d.rowid LIMIT 200",
            {**delivery_wait.hold_params(now)},
        ):
            _settle_withdrawn(tx, row, actor_id, code)
    # a wake the CURRENT mode, lane allowlist or lead list no longer allows ends here too, so it is
    # never claimed, never typed and never keeps `lane-due` true
    # Only the disallowed rows are selected (the filter is in the WHERE, before the LIMIT), so a
    # revoked wake can never hide behind 200 allowed ones; batches repeat until none is left.
    disallowed = (
        "SELECT d.* FROM deliveries d LEFT JOIN lane_alerts la ON la.id = d.lane_alert_id"  # noqa: S608
        " WHERE d.reason = 'lane' AND " + _UNSTARTED_SQL + " AND (:nudge = 0 OR la.id IS NULL"
        " OR (:all_lanes = 0 AND la.name NOT IN (SELECT value FROM json_each(:lanes)))"
        " OR la.lead_id IS NULL"
        " OR (:all_leads = 0 AND la.lead_id NOT IN (SELECT value FROM json_each(:leads)))"
        " OR (:all_leads = 1 AND la.lead_id NOT IN (" + LEAD_AGENT_SQL + ")))"
        " ORDER BY d.rowid LIMIT 200"
    )
    params: dict[str, object] = {
        **delivery_wait.hold_params(now),
        "nudge": int(_mode_is_nudge(tx)),
        **_nudge_params(),
    }
    for _ in range(50):  # at most 10,000 per call: the next claim or sweep continues
        batch = tx.query(disallowed, params)
        if not batch:
            break
        for row in batch:
            _settle_withdrawn(tx, row, actor_id, LANE_NOT_ALLOWED)


# CL-314 (the coordinator, 10/10): an external agent's delivery nobody picked up ends as `obsolete`
# after this long, silently. The counter on the agent's card stays visible until then. ONE constant:
# remove this block, its call in `sweep` and the constant to take the sweep away; nothing else uses
# it.
EXTERNAL_SWEEP_AFTER_S = 14 * 24 * 60 * 60
NOT_PICKED_UP = "not_picked_up"


def settle_unpicked_external(tx: Tx, moment: datetime) -> int:
    cutoff = to_iso(moment - timedelta(seconds=EXTERNAL_SWEEP_AFTER_S))
    rows = tx.query(
        "SELECT d.* FROM deliveries d JOIN agents a ON a.principal_id = d.recipient_id"
        " WHERE a.external = 1 AND d.state = 'pending' AND d.seen_at IS NULL AND d.created_at <= ?",
        (cutoff,),
    )
    for row in rows:
        _settle_withdrawn(tx, row, "system", NOT_PICKED_UP)
    return len(rows)


def stalls_over(reader: Reader, now: datetime, cfg: "WatchdogConfig | None") -> list[sqlite3.Row]:
    """CL-925: the waiting `stalled` reminders that are over, by the test a claim asks
    (`stall_send_check`), so that is not first found when the postman takes them. A read, asked
    every few seconds: so no plugin is asked, only the claim does that.

    In doubt none: no config, all delivery paused, or a group that cannot be told (`defer`). One to
    the old name of a renamed agent is judged for the new one, as the claim does."""
    if cfg is None or identity_migration.dispatch_paused(reader):
        return []
    over = []
    for row in reader.query(
        "SELECT * FROM deliveries d WHERE d.reason = 'stalled' AND "  # noqa: S608 - constants
        + _UNSTARTED_SQL
        + f" AND {NOT_EXTERNAL} ORDER BY d.rowid",
        {**delivery_wait.hold_params(now)},
    ):
        name = str(row["recipient_id"])
        to = identity_migration.resolve_alias(reader, name) or name
        asked = cast(sqlite3.Row, {**dict(row), "recipient_id": to})
        if stall_send_check(reader, asked, now, cfg, ask=False) == "obsolete":
            over.append(row)
    return over


def sweep(
    db: Database,
    bus: Bus | None,
    now: datetime | None = None,
    watchdog_cfg: "WatchdogConfig | None" = None,
) -> list[str]:
    """`claimed` + expired lease + started -> `uncertain` (the send may have happened)."""
    moment = now or utcnow()
    swept: list[str] = []
    with write_tx(db, bus) as tx:
        settle_dead_lane_wakes(tx, moment)
        for row in stalls_over(tx, moment, watchdog_cfg):
            _settle_withdrawn(tx, row, "system", STALL_OBSOLETE)
        settle_unpicked_external(tx, moment)
        settle_seen(tx)  # marked before this version knew what it means
        # nothing is put off longer than a hold: the clock was wrong then, and it is due (CL-932)
        tx.execute(
            "UPDATE deliveries SET next_attempt_at = :now"
            " WHERE state = 'pending' AND next_attempt_at > :hold_end",
            {**delivery_wait.hold_params(moment)},
        )
        rows = tx.query(
            f"SELECT * FROM deliveries WHERE state = 'claimed' AND {_LEASE_OVER_SQL}"  # noqa: S608
            " AND attempt_started_at IS NOT NULL ORDER BY rowid",
            {**delivery_wait.hold_params(moment)},
        )
        for row in rows:
            _finish(
                tx,
                row,
                state="uncertain",
                code="timeout",
                actor_id="system",
                system_code="uncertain",
                notify=True,
            )
            swept.append(str(row["id"]))
        # a claimed notification whose `/sent` never came: it may have been sent, never resend
        # (a Planned notice that was not surely said forgets its tickets: they are reported again).
        # One that was claimed in the future is over too: the clock was wrong then (CL-932)
        over = "claimed_at IS NOT NULL AND (claimed_at < :limit OR claimed_at > :hold_end)"
        times: dict[str, object] = {
            **delivery_wait.hold_params(moment),
            "limit": iso_after(-NOTIFICATION_LEASE_SECONDS, base=moment),
        }
        tx.execute(
            "DELETE FROM planned_notice"  # noqa: S608 - a constant
            " WHERE notification_id IN (SELECT id FROM notifications"
            f" WHERE sent_at IS NULL AND {over}"
            " AND code IN (:one, :other))",
            {**times, **dict(zip(("one", "other"), sorted(PLANNED_CODES), strict=True))},
        )
        tx.execute(
            "UPDATE notifications SET sent_at = :now, outcome = 'uncertain'"  # noqa: S608
            f" WHERE sent_at IS NULL AND {over}",
            times,
        )
    return swept


def wait_again(tx: Tx, row: sqlite3.Row, actor_id: str) -> None:
    """The same line, `pending` as if it was never tried; old receipts go stale."""
    tx.execute(
        "UPDATE deliveries SET state = 'pending', attempts = 0, attempt_id = NULL,"
        " attempt_started_at = NULL, lease_until = NULL, next_attempt_at = ?,"
        " last_error = NULL, updated_at = ? WHERE id = ?",
        (now_iso(), now_iso(), row["id"]),  # its wait starts now (`delivery_wait`)
    )
    _emit_updated(tx, row, "pending", actor_id)


def requeue(db: Database, bus: Bus | None, delivery_id: str, actor_id: str) -> None:
    """Operator action: `uncertain`/`unroutable` -> `pending`, attempts 0, old receipts go stale.
    Refused with 409 `project_archived` on an archived project (a restore replays nothing either:
    the operator requeues after it)."""
    with write_tx(db, bus) as tx:
        row = get_delivery(tx, delivery_id, viewer_id=actor_id)
        if row["state"] not in ("uncertain", "unroutable"):
            raise ApiError("conflict", "Only uncertain or unroutable deliveries can be requeued")
        if row["reason"] == "lane":
            alert = tx.query_one(
                "SELECT state FROM lane_alerts WHERE id = ?", (row["lane_alert_id"],)
            )
            if alert is None or alert["state"] not in ("open", "delivered"):
                raise ApiError("conflict", "The lane alert is over: there is nothing to send")
        ticket = tx.query_one("SELECT project_id FROM tickets WHERE id = ?", (row["ticket_id"],))
        if ticket is not None:  # 409 `project_archived`: an archived project sends nothing
            require_active_project(tx, str(ticket["project_id"]))
        report = tx.query_one("SELECT project_id FROM reports WHERE id = ?", (row["report_id"],))
        if report is not None:
            require_active_project(tx, str(report["project_id"]))
        sched = tx.query_one(
            "SELECT project_id FROM scheduled_task_runs WHERE id = ?", (row["scheduled_run_id"],)
        )
        if sched is not None:
            require_active_project(tx, str(sched["project_id"]))
        if (
            row["seen_at"] is not None
            and row["reason"] in _CLOSED_BY_SEEN
            and not _is_external(tx, str(row["recipient_id"]))
        ):  # `settle_seen` would end it at once, without a word
            raise ApiError(
                "conflict", "The recipient marked this message as seen, so it is not sent again"
            )
        wait_again(tx, row, actor_id)


# CL-925: an operator ends waiting comment notices of one agent unsent. The code is what every
# reader of the row and of its event sees: the notice was never delivered.
SETTLED = "settled_without_delivery"
READ = "read_by_recipient"  # its agent declared it as read: the event says who, nobody can check it
SETTLE_LIMIT = 500
_SETTLE_REASONS = ("comment", "mention")


@dataclass(frozen=True)
class Settlement:
    """The waiting ordinary comments and mentions of one agent from before one moment."""

    chosen: list[sqlite3.Row]
    left: dict[str, int]  # the other waiting TICKET notices, per kind (chat and lane wakes: unsaid)
    old_names: dict[str, int]  # what waits under an old name of this agent; it reaches it too
    code: str  # stands for the agent, the moment and exactly these notices, as they are now


def _card_thread(reader: Reader, root_id: str, ticket_id: str) -> bool:
    """Does the thread hold a comment of a question card? The question, its answer, a reply written
    under it by hand, the summary that is sent, or the note of a withdrawn round. No table lists
    that note: it is known by its first words, and on a ticket with a withdrawn round ANY edited
    comment may be one."""
    return (
        reader.query_one(
            "SELECT 1 FROM comments WHERE root_id = :root AND ("
            "id IN (SELECT question_comment_id FROM ticket_grill WHERE ticket_id = :ticket)"
            " OR id IN (SELECT comment_id FROM grill_summaries WHERE ticket_id = :ticket)"
            " OR body_text LIKE 'Round % withdrawn: %'"
            " OR (edited_at IS NOT NULL AND EXISTS (SELECT 1 FROM ticket_grill"
            " WHERE ticket_id = :ticket AND withdrawn_at IS NOT NULL))) LIMIT 1",
            {"root": root_id, "ticket": ticket_id},
        )
        is not None
    )


def _read_up_to(
    reader: Reader, ticket_id: str, comment_id: str
) -> Callable[[sqlite3.Row, str | None], str | None]:
    """The exceptions of an agent that declares ONE ticket read up to and including one comment. It
    gets what `find_settlement` says of a notice and gives why that stays, or None. Later means a
    higher event number, never the clock: a new reply in an old thread is later. A comment that was
    edited after the named one was written stays: the agent may have read the old text. So does the
    notice of a new ticket whose title or description changed since (a file is added that way)."""
    named = reader.query_one(
        "SELECT e.seq FROM comments c JOIN events e ON e.ticket_id = c.ticket_id"
        " AND e.type = 'comment.created' AND json_extract(e.payload, '$.commentId') = c.id"
        " WHERE c.id = ? AND c.ticket_id = ? AND c.kind = 'normal' AND c.deleted_at IS NULL",
        (comment_id, ticket_id),
    )
    if named is None:
        raise ApiError("not_found", "No such ticket, or no such comment on it")
    edits = reader.query(
        "SELECT coalesce(json_extract(payload, '$.commentId'), 'new_ticket') AS id FROM events"
        " WHERE ticket_id = ? AND seq > ? AND (type = 'comment.updated' OR EXISTS ("
        "SELECT 1 FROM json_each(payload, '$.changed') WHERE events.type = 'ticket.updated'"
        " AND value IN ('title', 'body')))",
        (ticket_id, named["seq"]),
    )
    edited = {row["id"] for row in edits}

    def stays(row: sqlite3.Row, kept: str | None) -> str | None:
        if kept not in (None, "waits_on_agent", "after_question", "new_ticket"):
            return kept
        if row["state"] == "claimed":
            return "being_delivered"
        if row["event_seq"] > named["seq"]:
            return "newer"
        return "edited" if (row["comment_id"] or row["reason"]) in edited else None

    return stays


def sort_out(
    reader: Reader, recipient_id: str, limit: str | None = None, ticket_id: str | None = None
) -> Iterator[tuple[sqlite3.Row, str | None]]:
    """The waiting ticket notices of one agent, oldest first, each with why it is NOT an ordinary
    comment or mention from before `limit` (None: it is one). The rule is told in
    `find_settlement`."""
    card_threads: dict[str, bool] = {}  # each thread is looked at once
    for row in reader.query(
        "SELECT d.*, c.root_id, c.edited_at AS comment_edited_at,"
        " t.waiting_on_id = d.recipient_id AS waited_on,"
        " (writer.kind = 'user' AND (EXISTS (SELECT 1 FROM ticket_progress q"
        " WHERE q.ticket_id = d.ticket_id AND q.agent_id = d.recipient_id"
        " AND q.kind = 'question' AND q.created_at <= c.created_at)"
        " OR EXISTS (SELECT 1 FROM ticket_grill g JOIN comments gq ON gq.id = g.question_comment_id"
        " WHERE g.ticket_id = d.ticket_id AND g.asker_id = d.recipient_id"
        " AND gq.created_at <= c.created_at))) AS after_question,"
        " json_extract(made.payload, '$.automation') IS NOT NULL AS automated,"
        " coalesce(after.ticket_id = d.ticket_id AND json_extract(after.payload, '$.reason')"
        " IN ('wait_reply', 'review_reply'), 0) AS answered"
        " FROM deliveries d LEFT JOIN comments c ON c.id = d.comment_id"
        " LEFT JOIN tickets t ON t.id = d.ticket_id"
        " LEFT JOIN principals writer ON writer.id = c.author_id"
        " LEFT JOIN events made ON made.seq = d.event_seq"
        " LEFT JOIN events after ON after.seq = d.event_seq + 1"
        " WHERE d.recipient_id = ? AND d.ticket_id = coalesce(?, d.ticket_id)"
        " AND d.state IN ('pending', 'claimed') ORDER BY d.rowid",
        (recipient_id, ticket_id),
    ):
        kept: str | None = None
        if row["reason"] not in _SETTLE_REASONS or row["root_id"] is None:
            kept = str(row["reason"])
        elif row["state"] == "claimed":
            kept = "being_delivered"
        elif limit is not None and str(row["created_at"]) >= limit:
            kept = "newer"
        elif row["automated"]:
            kept = "automation"
        elif row["answered"]:
            kept = "question_or_answer"
        else:
            root = str(row["root_id"])
            if root not in card_threads:
                card_threads[root] = _card_thread(reader, root, str(row["ticket_id"]))
            if card_threads[root]:
                kept = "question_or_answer"
            elif row["waited_on"]:
                kept = "waits_on_agent"
            elif row["after_question"]:
                kept = "after_question"
        yield row, kept


def find_settlement(
    reader: Reader, recipient_id: str, before: datetime, read: tuple[str, str] | None = None
) -> Settlement:
    """Reads only. The rule is: in doubt a notice stays, for a wrongly settled one is lost. Never
    chosen: every other reason; an answer; a comment in the thread of a question card; a comment an
    automation made (it asks for work); anything on a ticket that now waits on this agent; a notice
    the postman has claimed (it may be typed right now); anything made at or after `before`.

    An answer is what the SERVER took as one: the comment cleared the wait, whatever kind of
    question had set it. It says so in the event right after the comment's own, in the same write
    (`comments._wait_answered` and `_review_reply`). A question can also set no wait (the ticket
    waited on somebody else), and an answer can have a second part: so whatever a person writes on a
    ticket after this agent asked a question there stays too.

    `read` (a ticket and a comment on it): this agent declares that it has read that ticket up to
    there; then only that ticket counts, with the exceptions of `_read_up_to`."""
    stays = _read_up_to(reader, *read) if read else None
    if before > utcnow():
        raise ApiError("validation_error", "`before` is in the future", {"field": "before"})
    if before.year < 2020:  # a typing mistake; and a year below 1000 would compare wrongly as text
        raise ApiError("validation_error", "`before` is before 2020", {"field": "before"})
    principal = get_principal(reader, recipient_id)
    if principal is None or principal["kind"] != "agent":
        raise ApiError("not_found", "No such agent")
    require_not_renamed(reader, recipient_id, "recipientId")
    limit = to_iso(before)
    chosen: list[sqlite3.Row] = []
    left: dict[str, int] = {}
    for row, kept in sort_out(
        reader, recipient_id, None if read else limit, read[0] if read else None
    ):
        if stays:
            kept = stays(row, kept)
        if kept is None:
            chosen.append(row)
        else:
            left[kept] = left.get(kept, 0) + 1
    old_names = {
        str(row["recipient_id"]): int(row["n"])
        for row in reader.query(
            "SELECT d.recipient_id, count(*) AS n FROM deliveries d"
            " JOIN agents a ON a.principal_id = d.recipient_id"
            " WHERE a.disabled = 1 AND a.successor_id IS NOT NULL AND d.ticket_id IS NOT NULL"
            " AND d.state IN ('pending', 'claimed') GROUP BY d.recipient_id"
        )
        if identity_migration.resolve_alias(reader, str(row["recipient_id"])) == recipient_id
    }
    # with the state of each: a comment that was edited since, or a notice that was claimed and came
    # back, is no longer what was counted
    parts = ("id", "updated_at", "attempts", "comment_edited_at")
    named = json.dumps(
        [recipient_id, read or limit, [[row[part] for part in parts] for row in chosen]]
    )
    code = hashlib.sha256(named.encode()).hexdigest()[:16]
    return Settlement(chosen, left, old_names, code)


def settle_comment_notices(
    db: Database,
    bus: Bus | None,
    recipient_id: str,
    before: datetime,
    count: int,
    code: str,
    actor_id: str,
    read: tuple[str, str] | None = None,
) -> Settlement:
    """End what `find_settlement` finds, unsent: `obsolete` with `SETTLED` (or `READ`) and one
    event each, no comment, no alert. It cannot be undone. The set is found again inside the write:
    another count or another `code` is a 409 and nothing changes."""
    with write_tx(db, bus) as tx:
        found = find_settlement(tx, recipient_id, before, read)
        n = len(found.chosen)
        if (count, code) != (n, found.code):
            raise ApiError(
                "conflict",
                f"The count is {n} now, not {count}: nothing was changed now."
                " Run it again without --confirm"
                if count != n
                else f"The count is still {n}, but the notices are not the same, or changed"
                " since: nothing was changed now. Run it again without --confirm",
                {"count": n},
            )
        if n > SETTLE_LIMIT:
            raise ApiError(
                "conflict", f"More than {SETTLE_LIMIT} at once: choose an earlier moment"
            )
        for row in found.chosen:
            _settle_withdrawn(tx, row, actor_id, READ if read else SETTLED)
            tx.execute(  # an alert of an earlier try: there is nothing left to look at
                "DELETE FROM notifications WHERE delivery_id = ?"
                " AND sent_at IS NULL AND claimed_at IS NULL",
                (row["id"],),
            )
        return found


def notify(
    tx: Tx,
    *,
    recipient_id: str,
    code: str,
    dedupe_key: str,
    ticket_id: str | None = None,
    subject: str | None = None,
    delivery_id: str | None = None,
    to_coordinator: bool = False,
) -> str | None:
    """Write a `notifications` row once per `dedupe_key`; the new id, or None when it existed (or
    the recipient is not a principal). A row needs a delivery, a ticket or a subject (a table
    CHECK). For rows without a delivery (the watchdog's); `_write_notice` is the delivery form."""
    recipient_id = identity_migration.resolve_alias(tx, recipient_id) or recipient_id
    if get_principal(tx, recipient_id) is None:
        return None
    notification_id = new_id(PREFIXES["notification"])
    cur = tx.execute(
        "INSERT OR IGNORE INTO notifications"
        " (id, delivery_id, recipient_id, code, created_at, ticket_id, subject, dedupe_key,"
        " to_coordinator) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            notification_id,
            delivery_id,
            recipient_id,
            code,
            now_iso(),
            ticket_id,
            subject,
            dedupe_key,
            int(to_coordinator),
        ),
    )
    return notification_id if cur.rowcount == 1 else None


def notify_coordinator(
    tx: Tx,
    *,
    code: str,
    dedupe_key: str,
    ticket_id: str | None = None,
    subject: str | None = None,
    delivery_id: str | None = None,
) -> str | None:
    """`notify` to the coordinator (a role, `domain/coordinator.py`); None when there is none."""
    recipient_id = coordinator_id(tx)
    if recipient_id is None:
        return None
    return notify(
        tx,
        recipient_id=recipient_id,
        code=code,
        dedupe_key=dedupe_key,
        ticket_id=ticket_id,
        subject=subject,
        delivery_id=delivery_id,
        to_coordinator=True,
    )


_NO_COORDINATOR_LOGGED = [0.0]  # monotonic time of the last "pending, no coordinator" line


def _note_pending_without_coordinator(reader: Reader) -> None:
    """The journal line (once in ten minutes) for notices waiting for a coordinator."""
    waiting = reader.query_one(
        "SELECT count(*) AS n FROM notifications WHERE to_coordinator = 1 AND sent_at IS NULL"
        " AND outcome IS NULL AND claimed_at IS NULL"
    )
    now = time.monotonic()
    if waiting is not None and waiting["n"] and now - _NO_COORDINATOR_LOGGED[0] > 600:
        _NO_COORDINATOR_LOGGED[0] = now
        logger.warning("%d notice(s) wait for a coordinator: no agent holds the role", waiting["n"])


def list_notifications(
    reader: Reader, *, due: bool = True, limit: int | None = None, kinds: str = "deliveries"
) -> list[dict[str, Any]]:
    """Notifications plus what the CLI needs for its line without further calls: `ticket_key`,
    the delivery `state` and `last_error` (the reason code, kept after `forwarded`) and the
    delivery's recipient. Due = unsent and not claimed by a drain.

    `kinds='deliveries'` (the default, what today's client understands) returns only rows that
    have a delivery: it would close a delivery-less row as `uncertain`. `kinds='all'` adds the
    watchdog's rows (ticket or subject only), with `state` NULL.

    A notice addressed to the coordinator (`to_coordinator`) is resolved here, at drain time, to the
    CURRENT coordinator: `recipient_id` of the row returned is that agent. With no coordinator the
    notice stays pending and unlisted (never closed), and the journal says so.

    ONE read in ONE order, never by pages: a place in this order changes with every notice."""
    coordinator = coordinator_id(reader)
    where = ["n.delivery_id IS NOT NULL"] if kinds != "all" else []
    if due:
        where.append("n.sent_at IS NULL AND n.outcome IS NULL AND n.claimed_at IS NULL")
        where.append(  # a row addressed to an alias is never due (it can never be claimed)
            "NOT EXISTS (SELECT 1 FROM agents a WHERE a.principal_id = n.recipient_id"
            " AND a.disabled = 1 AND a.successor_id IS NOT NULL AND n.to_coordinator = 0)"
        )
        if coordinator is None:
            where.append("n.to_coordinator = 0")
            _note_pending_without_coordinator(reader)
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    order = "n.rowid"
    if due:  # CL-925: the alarm first, then in turn, as the deliveries: many for one hide no other
        order = (
            "n.dedupe_key LIKE 'late:%' DESC,"
            " row_number() OVER (PARTITION BY n.recipient_id ORDER BY n.rowid), n.rowid"
        )
    rows = reader.query(
        "SELECT n.*, t.key AS ticket_key, d.state AS state,"  # noqa: S608
        " d.last_error AS last_error,"
        " d.recipient_id AS delivery_recipient_id, d.reason AS delivery_reason, d.dm_message_id,"
        " d.lane_alert_id"
        " FROM notifications n LEFT JOIN deliveries d ON d.id = n.delivery_id"
        f" LEFT JOIN tickets t ON t.id = COALESCE(d.ticket_id, n.ticket_id){clause}"
        f" ORDER BY {order} LIMIT ?",
        (-1 if limit is None else limit,),
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        if r["to_coordinator"] and coordinator is not None:
            item["recipient_id"] = coordinator
        out.append(item)
    return out


def _planned_still_due(tx: Tx, row: sqlite3.Row, cfg: "WatchdogConfig | None") -> bool:
    """CL-102, at the claim: may this Planned notice still be said? Nudging off withdraws it whole,
    and its records with it. Otherwise every ticket is judged again (`planned_members`: every
    exclusion, the switch of ITS project, who holds it); a ticket that no longer qualifies drops out
    of the notice and loses its record, so it is reported again if it qualifies later. False when
    none is left."""
    from crewhub_loops.domain.watchdog import prune_planned_members  # watchdog imports this module

    mode = None if cfg is None else cfg.mode  # read ONCE: the branch and the shadow's copy
    if mode != "nudge":
        if shadow_tap.armed() and row["ticket_id"]:  # core says no: the notice's own ticket
            _shadow_delivery(tx, str(row["ticket_id"]), str(row["code"]), mode, False)
        tx.execute("DELETE FROM planned_notice WHERE notification_id = ?", (row["id"],))
        return False
    left = prune_planned_members(tx, str(row["id"]), str(row["recipient_id"]))
    if shadow_tap.armed():
        # a summary can name tickets of several projects: the one asked about is a ticket that
        # is still named (its own project is read from it), else the notice's own
        ticket = left[0]["id"] if left else row["ticket_id"]
        if ticket:
            _shadow_delivery(tx, str(ticket), str(row["code"]), mode, True)
    return bool(left)


def _lane_blocked_still_due(reader: Reader, row: sqlite3.Row) -> bool:
    """CL-772: a queued `lane_blocked` notice is judged again at its claim (`lanes`)."""
    from crewhub_loops.domain.lanes import reminder_still_due  # noqa: PLC0415 - import cycle

    return reminder_still_due(reader, str(row["subject"]))


def _withdraw(tx: Tx, notification_id: str) -> None:
    """A notice that will not be sent goes. One that a ticket's watch still points at is closed
    instead: `sent_at` without an `outcome`, so it waits nowhere and never counts as sent."""
    tx.execute(
        "UPDATE notifications SET sent_at = ?2 WHERE id = ?1"
        " AND EXISTS (SELECT 1 FROM ticket_watch WHERE escalation_notification_id = ?1)",
        (notification_id, now_iso()),
    )
    tx.execute("DELETE FROM notifications WHERE id = ? AND sent_at IS NULL", (notification_id,))


def claim_notification(
    db: Database, notification_id: str, watchdog_cfg: "WatchdogConfig | None" = None
) -> str:
    """CAS: the one drain that wins gets a `claim_id` and may prompt the coordinator; the others get
    409.

    A notification that only exists because the watchdog nudges is checked again here: when the
    mode is no longer `nudge` or the project's `watchdog_nudge` flag is off, the unsent row goes
    (`_withdraw`) and the claim is refused (409), so the drain prompts nobody."""
    # ONE write transaction (BEGIN IMMEDIATE): the flag/mode check and the claim cannot be split
    # by an admin switching the flag off: they see it on and claim, or off and withdraw.
    outcome = ""
    claim_id = new_id("nc_")
    held = shadow_tap.hold()
    with held, write_tx(db, after_commit=held.after_commit) as tx:
        row = tx.query_one(
            "SELECT n.*, d.reason AS delivery_reason, COALESCE(n.ticket_id, d.ticket_id) AS tid"
            " FROM notifications n LEFT JOIN deliveries d ON d.id = n.delivery_id WHERE n.id = ?",
            (notification_id,),
        )
        if row is None:
            outcome = "not_found"
        elif identity_migration.dispatch_paused(tx):
            outcome = "paused"  # an identity migration holds the freeze: nothing is prompted
        elif row["to_coordinator"] and coordinator_id(tx) is None:
            outcome = "no_coordinator"  # stays pending until somebody holds the role
        elif not row["to_coordinator"] and tx.query_one(
            "SELECT 1 FROM agents WHERE principal_id = ? AND disabled = 1"
            " AND successor_id IS NOT NULL",
            (row["recipient_id"],),
        ):
            outcome = "alias"  # addressed to the old name of a renamed agent: never claimable
        elif row["sent_at"] is None and row["claimed_at"] is None and _about_nothing_open(tx, row):
            _withdraw(tx, notification_id)
            outcome = "finished"
        elif (
            row["sent_at"] is None
            and row["claimed_at"] is None
            and _is_nudge_notification(row)
            and (
                may := may_nudge(tx, str(row["tid"]), watchdog_cfg, str(row["code"]))
                if row["tid"]
                else "no"
            )
            != "yes"
        ):
            outcome = "no_answer"  # it stays pending
            if may == "no":
                _withdraw(tx, notification_id)
                outcome = "withdrawn"
        elif (
            row["sent_at"] is None
            and row["claimed_at"] is None
            and str(row["code"]) in PLANNED_CODES
            and not _planned_still_due(tx, row, watchdog_cfg)
        ):
            # CL-102: nothing the notice says is true any more (see `_planned_still_due`)
            tx.execute("DELETE FROM notifications WHERE id = ?", (notification_id,))
            outcome = "withdrawn"
        elif (
            row["sent_at"] is None
            and row["claimed_at"] is None
            and str(row["code"]) == "lane_blocked"
            and not _lane_blocked_still_due(tx, row)
        ):
            # CL-772: the brake, `off`, the coordinator's own lane, or the stretch is over
            tx.execute("DELETE FROM notifications WHERE id = ?", (notification_id,))
            outcome = "lane_withdrawn"
        elif (
            row["sent_at"] is None
            and row["claimed_at"] is None
            and not row["to_coordinator"]
            and is_restricted(tx, str(row["recipient_id"]))
        ):
            # CL-853 S3 (§2.5): a queued notice to a person marked restricted since is dropped at
            # send (read in this transaction, so a marking that commits first is seen)
            _withdraw(tx, notification_id)
            outcome = "restricted_withdrawn"
        elif (
            row["sent_at"] is None
            and row["claimed_at"] is None
            and (_is_nudge_notification(row) or str(row["code"]) in PLANNED_CODES)
            and _another_just_went(tx, row, utcnow())
        ):
            outcome = "next_minute"  # it stays pending
        else:
            cur = tx.execute(
                "UPDATE notifications SET claimed_at = ?, claim_id = ?,"
                " recipient_id = CASE WHEN to_coordinator = 1 THEN ? ELSE recipient_id END"
                " WHERE id = ? AND sent_at IS NULL AND claimed_at IS NULL",
                (now_iso(), claim_id, coordinator_id(tx) or row["recipient_id"], notification_id),
            )
            outcome = "claimed" if cur.rowcount == 1 else "taken"
    if outcome == "claimed":
        return claim_id
    if outcome == "not_found":
        raise ApiError("not_found", "Notification not found")
    if outcome == "paused":
        raise ApiError("conflict", "Dispatch is paused for an identity migration")
    if outcome == "no_coordinator":
        raise ApiError("conflict", "No agent holds the coordinator role: the notice stays pending")
    if outcome == "alias":
        raise ApiError(
            "agent_renamed", "This notification is addressed to a renamed agent", status=409
        )
    if outcome == "no_answer":
        raise ApiError("conflict", "The nudge has no text now")
    if outcome == "next_minute":
        raise ApiError("conflict", "Another nudge just went: this one follows")
    if outcome == "withdrawn":  # raised after the commit: the deletion must stay
        raise ApiError("conflict", "Nudging is off for this project: notification withdrawn")
    if outcome == "finished":  # the same: after the commit
        raise ApiError(
            "conflict", "This ticket is no longer in progress, so this nudge is not needed any more"
        )
    if outcome == "lane_withdrawn":  # the same: after the commit
        raise ApiError("conflict", "The lane no longer waits, or lane wakes are off: withdrawn")
    if outcome == "restricted_withdrawn":  # the same: after the commit
        raise ApiError("conflict", "The recipient's access is restricted: notification withdrawn")
    raise ApiError("conflict", "Notification already claimed or sent")


def mark_notification_sent(
    db: Database, notification_id: str, outcome: str, claim_id: str | None = None
) -> None:
    """Close a claimed notification; the first outcome wins, a repeat is a no-op.

    With `claim_id` (the API always passes it) only the claimant may close it: 409 otherwise.
    """
    with write_tx(db) as tx:
        row = tx.query_one("SELECT * FROM notifications WHERE id = ?", (notification_id,))
        if row is None:
            raise ApiError("not_found", "Notification not found")
        if claim_id is not None and row["claim_id"] != claim_id:
            raise ApiError("conflict", "Not the claim of this notification")
        cur = tx.execute(
            "UPDATE notifications SET sent_at = ?, outcome = ? WHERE id = ? AND sent_at IS NULL",
            (now_iso(), outcome, notification_id),
        )
        if cur.rowcount == 1 and outcome != "sent" and str(row["code"]) in PLANNED_CODES:
            # CL-102: not surely said: its tickets are not reported, so they can be reported again
            tx.execute("DELETE FROM planned_notice WHERE notification_id = ?", (notification_id,))


def queue(reader: Reader, agent_id: str) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
    """`GET /api/agents/me/queue`: unseen live deliveries and the open tickets assigned to it,
    archived projects left out."""
    states = ", ".join(f"'{s}'" for s in OPEN_QUEUE_STATES)
    active = "SELECT id FROM projects WHERE archived_at IS NULL"
    deliveries = reader.query(
        f"SELECT * FROM deliveries WHERE recipient_id = ? AND state IN ({states})"  # noqa: S608
        " AND seen_at IS NULL"
        " AND (reason = 'dm' OR ticket_id IN"
        f" (SELECT id FROM tickets WHERE project_id IN ({active}))"
        f" OR report_id IN (SELECT id FROM reports WHERE project_id IN ({active})))"
        " ORDER BY rowid",
        (agent_id,),
    )
    tickets = reader.query(
        "SELECT * FROM tickets WHERE assignee_id = ? AND status != 'done' AND archived_at IS NULL"  # noqa: S608
        f" AND project_id IN ({active}) ORDER BY updated_at DESC, id",
        (agent_id,),
    )
    return deliveries, tickets


def mark_seen(db: Database, delivery_id: str, agent_id: str, bus: Bus | None = None) -> None:
    with write_tx(db, bus) as tx:
        row = get_delivery(tx, delivery_id)
        if row["recipient_id"] != agent_id:
            raise ApiError("forbidden", "Not your delivery")
        if row["seen_at"] is None:
            tx.execute("UPDATE deliveries SET seen_at = ? WHERE id = ?", (now_iso(), delivery_id))
            if row["state"] == "pending" and _is_external(tx, agent_id):
                # CL-314: the ack of an external agent IS its pick-up: settled here, silently
                _finish(
                    tx,
                    row,
                    state="forwarded",
                    code=PICKED_UP,
                    actor_id=agent_id,
                    system_code=None,
                    notify=False,
                )
            settle_seen(tx)


SEEN = "seen_by_recipient"
_CLOSED_BY_SEEN = "('comment', 'mention')"  # something to read; every other kind asks for more


def settle_seen(tx: Tx) -> int:
    """CL-925: a comment or mention that still waits, and that its recipient marked as seen, is not
    typed any more: it ends as `obsolete` in the name of the recipient, one event each. Only the
    recipient can set the mark, one by one (`mark_seen`); reading a list or a ticket sets none. What
    is in somebody's hands (`claimed`) is left alone, and an external agent keeps its own way. The
    ticket itself does not change."""
    rows = tx.query(
        "SELECT * FROM deliveries WHERE state = 'pending' AND seen_at IS NOT NULL"  # noqa: S608
        f" AND reason IN {_CLOSED_BY_SEEN} AND {NOT_EXTERNAL} ORDER BY rowid"
    )
    for row in rows:
        _settle_withdrawn(tx, row, str(row["recipient_id"]), SEEN)
    return len(rows)


AGENT_DISABLED = "agent_disabled"


def settle_pending_of_external(tx: Tx, agent_id: str) -> int:
    """CL-314: an external agent switched OFF has nothing waiting: its unacked deliveries end
    `obsolete`, silently. This is what makes a rollback below schema 64 safe once every external
    agent is disabled: the previous build, which does not know `external`, then finds no pending
    row of theirs to claim (it would end it `unroutable` with a coordinator notification)."""
    if not _is_external(tx, agent_id):
        return 0
    rows = tx.query(
        "SELECT * FROM deliveries WHERE recipient_id = ? AND state IN ('pending', 'claimed')",
        (agent_id,),
    )
    for row in rows:
        _settle_withdrawn(tx, row, "system", AGENT_DISABLED)
    return len(rows)


def _is_external(reader: Reader, agent_id: str) -> bool:
    found = reader.query_one("SELECT external FROM agents WHERE principal_id = ?", (agent_id,))
    return found is not None and bool(found["external"])


def not_picked_up(reader: Reader, now: datetime | None = None) -> dict[str, int]:
    """CL-314: per external agent, its `pending` deliveries older than `EXTERNAL_COUNTER_AFTER_S`
    that it has not acked: the counter on the agent's card (a number, never an alert)."""
    cutoff = to_iso((now or utcnow()) - timedelta(seconds=EXTERNAL_COUNTER_AFTER_S))
    rows = reader.query(
        "SELECT d.recipient_id AS agent, count(*) AS n FROM deliveries d"
        " JOIN agents a ON a.principal_id = d.recipient_id AND a.external = 1"
        " WHERE d.state = 'pending' AND d.seen_at IS NULL AND d.created_at <= ?"
        " GROUP BY d.recipient_id",
        (cutoff,),
    )
    return {str(r["agent"]): int(r["n"]) for r in rows}
