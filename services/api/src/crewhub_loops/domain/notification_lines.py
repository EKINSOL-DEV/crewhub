"""The one line each watchdog notification says (CL-27 W3b; PLAN-watchdog §5.7, amendment 3a).

The drain (`crewhub deliver-next`) prompts the recipient's session with this line, so it is built
here, from stored ids, numbers and UTC times only: never a title, a comment or typed text. Every
name that came from a probe or a snapshot is checked against a strict pattern (else `?`) and
passed through `one_line`, so a control character or a Unicode separator cannot make a second
line. The numbers are computed at drain time (`now`): "quiet 47 min" is how long it is quiet now.
"""

import json
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from crewhub_loops.domain import (
    delivery_wait,
    late_deliveries,
    nudge_switch,
    nudge_text,
    plugin_answers,
    shadow_tap,
)
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.deliveries import one_line
from crewhub_loops.domain.shadow_tap import ShadowCompose
from crewhub_loops.domain.subtasks import compress_keys
from crewhub_loops.timeutil import parse_iso

WATCHDOG_CODES = frozenset(
    {
        "attention",
        "stalled_unanswered",
        "possible_unsent_input",
        "planned_stale",
        "planned_stale_late",
        "subtasks_review",
    }
)
DELIVERY_ALERT_CODES = frozenset(
    {"uncertain", "unroutable"}
)  # said here only for a `stalled` delivery
_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$", re.ASCII)
MAX_NAMES = 3
CLIP = 20


def _safe(value: object) -> str:
    text = one_line(str(value))
    return text if _SAFE.match(text) else "?"


def _short(value: object) -> str:
    """`_safe`, clipped: the lines the coordinator's client takes are at most 400 characters, and a
    lane, lead or reason name may be 64 characters; the tickets a line names are the priority."""
    return _safe(value)[:CLIP]


def _minutes(now: datetime, since: str | None) -> int:
    if not since:
        return 0
    try:
        return max(0, int((now - parse_iso(since)).total_seconds() // 60))
    except ValueError:
        return 0


def _payload(reader: Reader, sql: str, args: tuple[object, ...]) -> dict[str, object]:
    row = reader.query_one(sql, args)
    if row is None:
        return {}
    try:
        value = json.loads(str(row["payload"]))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _names(members: object, status: str) -> str | None:
    if not isinstance(members, list):
        return None
    names = [
        _short(m.get("name")) for m in members if isinstance(m, dict) and m.get("status") == status
    ]
    if not names:
        return None
    shown = ",".join(names[:MAX_NAMES])
    return shown + (f",+{len(names) - MAX_NAMES}" if len(names) > MAX_NAMES else "")


class _Keys(str):
    """The compressed key list, as the plain string every line prints; `.keys` are the keys it was
    made from (read only by the shadow's tap, CL-859 W3e-2c)."""

    keys: tuple[str, ...] = ()


def _tickets(
    reader: Reader,
    row: Mapping[str, Any],
    state: str,
    *,
    by_delivery: bool = False,
    track: bool = False,
) -> str:
    """The tickets a grouped notice speaks about (CL-76): those whose open `state` episode points
    at this notification (or, for a nudge's own delivery alert, at that delivery), by key: every
    one is named. Falls back to the row's own ticket (a notice from before grouping, or one whose
    tickets have all resumed)."""
    column, ident = (
        ("delivery_id", row["delivery_id"])
        if by_delivery
        else (
            "escalation_notification_id",
            row["id"],
        )
    )
    keys = [
        _safe(r["key"])
        for r in reader.query(
            "SELECT t.key FROM ticket_watch w JOIN tickets t ON t.id = w.ticket_id"  # noqa: S608
            f" WHERE w.{column} = ? AND w.state = ? ORDER BY t.key",
            (ident, state),
        )
    ] or [_safe(row["ticket_key"])]
    if not track:  # no shadow is looking: the plain string, no copy of the keys
        return compress_keys(keys)
    named = _Keys(compress_keys(keys))  # all of them (a family names its parent once)
    named.keys = tuple(keys)
    return named


def _quiet(
    reader: Reader, row: Mapping[str, Any], payload: dict[str, object], *, by_delivery: bool = False
) -> tuple[object, object]:
    """`(quietSince, nudges)` of a grouped stall line (CL-76): the longest quiet and the highest
    nudge count among the tickets the notice speaks about, not the numbers of the ticket the
    delivery's event belongs to. Falls back to that event's own."""
    found = reader.query_one(
        "SELECT min(quiet_since) AS since, max(nudges) AS nudges FROM ticket_watch"  # noqa: S608
        f" WHERE {'delivery_id' if by_delivery else 'escalation_notification_id'} = ?"
        " AND state = 'stalled'",
        (row["delivery_id"] if by_delivery else row["id"],),
    )
    if found is None or found["since"] is None:
        return payload.get("quietSince"), payload.get("nudge")
    return found["since"], found["nudges"]


def _compose_of(
    kind: str, row: Mapping[str, Any], now: datetime, out: str | None, seen: dict[str, Any] | None
) -> ShadowCompose:
    """What the shadow is asked about this line: the facts the function read, as plain values.
    `seen` holds only REFERENCES to what the line function already had in hand (plain assignments
    that cannot fail); every conversion happens here, inside the tap's protected `make`, so a
    surprise is a counted loss and never an error of the line."""
    from crewhub_loops.domain.watchdog import PLANNED_AGENT_MIN, PLANNED_COORDINATOR_MIN

    seen = seen or {}  # only built with a shadow armed, which always passes its own dict
    payload = seen.get("payload") or {}
    if kind == "attention":
        who = str(payload.get("agent") or "")
    elif kind in ("unanswered", "alert"):
        who = str(row["delivery_recipient_id"] or payload.get("agent") or "")
    else:
        who = ""
    blocked = payload.get("members") if kind == "attention" else None
    blocked_names = tuple(
        str(m.get("name"))
        for m in (blocked if isinstance(blocked, list) else [])
        if isinstance(m, dict) and m.get("status") == "blocked"
    )
    tickets = seen.get("tickets")
    keys: tuple[str, ...] = tuple(getattr(tickets, "keys", ()))
    since, nudges = seen.get("since"), seen.get("nudges")
    quiet = since if isinstance(since, str) else None
    reminder = nudges if isinstance(nudges, int) else 0
    members = tuple(
        (k, reminder, quiet if n == 0 else None, None)
        if kind in ("unanswered", "alert")
        else (k, 0, None, None)
        for n, k in enumerate(keys)
    )
    planned = [(str(m["key"]), str(m["assignee_id"])) for m in seen.get("members") or ()]
    if kind.startswith("planned"):
        members = tuple((k, 0, None, None) for k, _ in planned)
    return ShadowCompose(
        kind=kind,
        now=now,
        recipient=str(row["recipient_id"]),
        members=members,
        core_text=out,
        who=who,
        delivery_id=None if seen.get("delivery") is None else str(seen["delivery"]),
        code=None if row["code"] is None else str(row["code"]),
        detail=(str(row["last_error"]) if row["last_error"] else None) if kind == "alert" else None,
        minutes=int(seen.get("minutes") or 0),
        threshold_min=PLANNED_AGENT_MIN if kind == "planned_agent" else PLANNED_COORDINATOR_MIN,
        holders=tuple(a for _, a in planned),
        blocked_names=blocked_names,
        episode_valid=bool(seen.get("episode_valid", True)),
        stalled_delivery=row["delivery_reason"] == "stalled" if kind == "alert" else True,
    )


def _seen() -> dict[str, Any] | None:
    """What a line function notes for whoever is asked about the line; None: nobody is asked."""
    asked = shadow_tap.armed() or plugin_answers.decides(plugin_answers.NUDGES)
    return {} if asked else None


def _said(
    reader: Reader,
    kind: str,
    row: Mapping[str, Any],
    now: datetime,
    out: str | None,
    seen: dict[str, Any] | None,
) -> str | None:
    """Core's line `out`, or the plugin's once it decides (CL-859). No answer: `NotYetError`."""
    if seen is None:
        return out
    if shadow_tap.armed():
        shadow_tap.offer(lambda: _compose_of(kind, row, now, out, seen), "compose_nudge", kind)
    if out is None or not plugin_answers.decides(plugin_answers.NUDGES):
        return out  # None: there is nothing to say, whoever makes the words
    answer = plugin_answers.ask(
        plugin_answers.NUDGES, lambda: _compose_of(kind, row, now, out, seen), reader
    )
    if isinstance(answer, str):
        return answer
    project = reader.query_one(
        "SELECT project_id FROM tickets WHERE key = ?", (row.get("ticket_key"),)
    )
    if project is not None and not nudge_switch.intervenes(reader, str(project["project_id"])):
        return None  # a person switched nudges off: the claim withdraws it
    raise plugin_answers.NotYetError


def _attention(reader: Reader, row: Mapping[str, Any], now: datetime) -> str | None:
    seen = _seen()
    out = _attention_text(reader, row, now, seen)
    return _said(reader, "attention", row, now, out, seen)


def _attention_text(
    reader: Reader, row: Mapping[str, Any], now: datetime, seen: dict[str, Any] | None
) -> str | None:
    key = row["ticket_key"]
    parts = str(row["dedupe_key"] or "").split(":")  # t:<ticket>:<episode>:attention
    if not key or len(parts) != 4 or not parts[2].isdigit():
        if seen is not None:
            seen["episode_valid"] = False
        return None
    payload = _payload(
        reader,
        "SELECT payload FROM events WHERE type = 'ticket.stalled' AND ticket_id = ?"
        " AND json_extract(payload, '$.episode') = ? ORDER BY seq LIMIT 1",
        (parts[1], int(parts[2])),
    )
    who = _names(payload.get("members"), "blocked") or _short(payload.get("agent") or "lane")
    tickets = _tickets(reader, row, "attention", track=seen is not None)
    minutes = _minutes(now, row["created_at"])
    if seen is not None:  # references only; the shadow converts them (`_compose_of`)
        seen.update(tickets=tickets, payload=payload, minutes=minutes)
    return nudge_text.attention_line(tickets=tickets, who=who, minutes=minutes)


def _unanswered(reader: Reader, row: Mapping[str, Any], now: datetime) -> str | None:
    seen = _seen()
    out = _unanswered_text(reader, row, now, seen)
    return _said(reader, "unanswered", row, now, out, seen)


def _unanswered_text(
    reader: Reader, row: Mapping[str, Any], now: datetime, seen: dict[str, Any] | None
) -> str | None:
    key, delivery_id = row["ticket_key"], row["delivery_id"]
    if key and not delivery_id:
        # a notice of tickets that reached rule 9 after the first one (CL-76) has no delivery row of
        # its own: any ticket still pointing at it says which delivery it was nudged by, never only
        # the ticket it was made for (that one may have resumed)
        attached = reader.query_one(
            "SELECT delivery_id FROM ticket_watch WHERE escalation_notification_id = ?"
            " AND delivery_id IS NOT NULL ORDER BY ticket_id LIMIT 1",
            (row["id"],),
        )
        delivery_id = None if attached is None else attached["delivery_id"]
    if not key or not delivery_id:
        return None
    payload = _payload(
        reader,
        "SELECT e.payload AS payload FROM deliveries d JOIN events e ON e.seq = d.event_seq"
        " WHERE d.id = ?",
        (delivery_id,),
    )
    since, nudges = _quiet(reader, row, payload)
    if seen is not None:
        seen.update(delivery=delivery_id, since=since, nudges=nudges, payload=payload)
    if not isinstance(since, str):
        return None
    try:
        at = parse_iso(since).strftime("%H:%M")
    except ValueError:
        return None
    count = nudges if isinstance(nudges, int) and 0 <= nudges < 100 else 0
    lead = _short(row["delivery_recipient_id"] or payload.get("agent") or "lane")
    tickets = _tickets(reader, row, "stalled", track=seen is not None)
    if seen is not None:
        seen["tickets"] = tickets
    return nudge_text.unanswered_line(
        tickets=tickets,
        lead=lead,
        minutes=_minutes(now, since),
        since=at,
        count=count,
        delivery=_safe(delivery_id),
    )


def _nudge_alert(reader: Reader, row: Mapping[str, Any], now: datetime) -> str | None:
    """`uncertain`/`unroutable` alert of a watchdog nudge's own delivery (the existing path told
    the coordinator already; the line now says lane, ticket and quiet time, amendment 3a). Same
    numbers as the escalation line, from the nudge event."""
    seen = _seen()
    out = _nudge_alert_text(reader, row, now, seen)
    return _said(reader, "alert", row, now, out, seen)


def _nudge_alert_text(
    reader: Reader, row: Mapping[str, Any], now: datetime, seen: dict[str, Any] | None
) -> str | None:
    key, delivery_id = row["ticket_key"], row["delivery_id"]
    if not key or not delivery_id or row["delivery_reason"] != "stalled":
        return None
    payload = _payload(
        reader,
        "SELECT e.payload AS payload FROM deliveries d JOIN events e ON e.seq = d.event_seq"
        " WHERE d.id = ?",
        (delivery_id,),
    )
    since, nudges = _quiet(reader, row, payload, by_delivery=True)
    if seen is not None:
        seen.update(delivery=delivery_id, since=since, nudges=nudges, payload=payload)
    if not isinstance(since, str):
        return None
    try:
        at = parse_iso(since).strftime("%H:%M")
    except ValueError:
        return None
    count = nudges if isinstance(nudges, int) and 0 <= nudges < 100 else 0
    lead = _short(row["delivery_recipient_id"] or payload.get("agent") or "lane")
    detail = _short(row["last_error"]) if row["last_error"] else "?"
    tickets = _tickets(reader, row, "stalled", by_delivery=True, track=seen is not None)
    if seen is not None:
        seen["tickets"] = tickets
    return nudge_text.alert_line(
        tickets=tickets,
        code=_safe(row["code"]),
        lead=lead,
        minutes=_minutes(now, since),
        since=at,
        count=count,
        delivery=_safe(delivery_id),
        detail=detail,
    )


def _planned(reader: Reader, row: Mapping[str, Any], now: datetime) -> str | None:
    seen = _seen()
    out = _planned_text(reader, row, seen)
    kind = "planned_agent" if row["code"] == "planned_stale" else "planned_coordinator"
    return _said(reader, kind, row, now, out, seen)


def _planned_text(
    reader: Reader, row: Mapping[str, Any], seen: dict[str, Any] | None
) -> str | None:
    """CL-102: tickets that sit in Planned, one summary per recipient and window: `postman: planned:
    7 tickets in Planned > 30 min: CL-1,CL-2,CL-3,CL-4,CL-5 (+2 more) - start each or say why on the
    ticket` (an em dash in the real line); to the coordinator `... > 120 min: ..., held by a,b`.
    At most `PLANNED_SHOWN` keys, the oldest entries first; keys, agent names and numbers, never a
    title. Only the tickets that still qualify are counted (`planned_members` checks them again)."""
    from crewhub_loops.domain.watchdog import (
        PLANNED_AGENT_MIN,
        PLANNED_COORDINATOR_MIN,
        PLANNED_SHOWN,
        planned_members,
    )

    members = planned_members(reader, str(row["id"]), str(row["recipient_id"]))
    if seen is not None:
        seen["members"] = members
    if not members:
        return None
    n = len(members)
    keys = compress_keys(
        _safe(m["key"]) for m in members[:PLANNED_SHOWN]
    )  # a family names its root once
    more = f" (+{n - PLANNED_SHOWN} more)" if n > PLANNED_SHOWN else ""
    if row["code"] == "planned_stale":
        return nudge_text.planned_agent_line(n=n, minutes=PLANNED_AGENT_MIN, keys=keys, more=more)
    who = sorted({_short(m["assignee_id"]) for m in members})
    shown = ",".join(who[:MAX_NAMES]) + (
        f",+{len(who) - MAX_NAMES}" if len(who) > MAX_NAMES else ""
    )
    return nudge_text.planned_coordinator_line(
        n=n, minutes=PLANNED_COORDINATOR_MIN, keys=keys, more=more, holders=shown
    )


def _unsent_input(reader: Reader, row: Mapping[str, Any], now: datetime) -> str | None:
    pane, _, digest = str(row["subject"] or "").rpartition(":")
    if not pane or not digest:
        return None
    found = reader.query_one(
        "SELECT session, name, state, length, first_seen_at FROM lane_inputs"
        " WHERE pane = ? AND hash = ? ORDER BY last_seen_at DESC LIMIT 1",
        (pane, digest),
    )
    if found is None:
        return None  # pruned: nothing true left to say
    what = "typed" if found["state"] == "typed" else "ambiguous"
    return (
        f"postman: possible unsent input in {_safe(found['name'])}"
        f" (session {_safe(found['session'])}, pane {_safe(pane)},"
        f" {int(found['length'])} chars, {what}) for {_minutes(now, found['first_seen_at'])} min"
    )


def _lane_watch(reader: Reader, row: Mapping[str, Any], now: datetime) -> str | None:
    """`postman: lane-watch silent 75 s (host h)` / `postman: lane-watch back (host h)`: the host
    name (a strict pattern) and a number, never a lane or a text."""
    host = str(row["subject"] or "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", host):
        return None
    if row["code"] == "lane_watch_back":
        return f"postman: lane-watch back (host {host})"
    found = reader.query_one("SELECT received_at FROM lane_watch_health WHERE host = ?", (host,))
    if found is None:
        return None
    try:
        seconds = max(0, int((now - parse_iso(str(found["received_at"]))).total_seconds()))
    except ValueError:
        return None
    return f"postman: lane-watch silent {seconds} s (host {host})"


def _subtasks_review(reader: Reader, row: Mapping[str, Any]) -> str | None:
    """`postman: subtasks in Review: CL-111.1,.2 - look at each`: keys only, built from the
    subtasks in Review now (None once none is left, or when the parent is no longer its lead's)."""
    from crewhub_loops.domain.subtasks import review_keys

    parent = reader.query_one(
        "SELECT assignee_id FROM tickets WHERE id = ? AND archived_at IS NULL AND held_at IS NULL",
        (row["ticket_id"],),
    )
    if parent is None or parent["assignee_id"] != row["recipient_id"]:
        return None
    keys = review_keys(reader, str(row["ticket_id"]))
    if not keys:
        return None
    shown = compress_keys(_safe(k) for k in keys[:8])
    more = f" (+{len(keys) - 8} more)" if len(keys) > 8 else ""
    return f"postman: subtasks in Review: {shown}{more} \u2014 review each"


def _limit_exceeded(row: Mapping[str, Any]) -> str | None:
    """`postman: agent limit exceeded (total): 5 running, limit 4`: a scope word and two numbers."""
    found = re.fullmatch(r"([A-Za-z0-9]{1,10}):(\d{1,4})/(\d{1,4})", str(row["subject"] or ""))
    if found is None:
        return None
    scope, running, limit = found.groups()
    return f"postman: agent limit exceeded ({scope}): {running} running, limit {limit}"


def _lane_blocked(reader: Reader, row: Mapping[str, Any], now: datetime) -> str | None:
    """CL-772: `postman: lane blocked 10 min: <name> (question form) [lv 7]`: a lane with no lead
    above it has waited on its terminal for 10 minutes. The lane's name (a strict pattern), the
    minutes since its stored `statusSince`, the alert's closed category and its number: never a
    screen text. `None` once the notice is no longer due (`lanes.reminder_still_due`: the lane
    moved on, the mode is `off`, the brake, or the lane is now the coordinator's own)."""
    from crewhub_loops.domain.lanes import CATEGORY, RULE_CATEGORY, reminder_still_due

    if not reminder_still_due(reader, str(row["subject"])):
        return None

    found = reader.query_one(
        "SELECT name, category, display_seq, state, evidence FROM lane_alerts"
        " WHERE id = ? AND kind = 'blocked_reminder'",
        (row["subject"],),
    )
    if found is None:
        return None
    try:
        evidence = json.loads(str(found["evidence"]))
    except (TypeError, ValueError):
        return None
    since = evidence.get("statusSince") if isinstance(evidence, dict) else None
    known = {*CATEGORY.values(), *RULE_CATEGORY.values(), "blocked"}
    category = str(found["category"]) if found["category"] in known else "blocked"
    return (
        f"postman: lane blocked {_minutes(now, since if isinstance(since, str) else None)} min:"
        f" {_safe(found['name'])} ({category}) [lv {int(found['display_seq'])}]"
    )


def plugins_words(reader: Reader, notification_id: str) -> bool:
    """A plugin may make the words that the claim of this notice hands to the drain."""
    found = reader.query_one("SELECT code FROM notifications WHERE id = ?", (notification_id,))
    return found is not None and found["code"] in ("planned_stale", "planned_stale_late")


def claimed_line(reader: Reader, notification_id: str, now: datetime) -> str | None:
    """The line of a Planned notice (CL-102) as it is true now, for the claim to hand to the drain;
    `None` for any other notice (the drain keeps the line it listed) and when nothing is left.
    `NotYetError`: do not claim it now."""
    found = reader.query_one(
        "SELECT n.*, NULL AS delivery_reason FROM notifications n WHERE n.id = ?",
        (notification_id,),
    )
    if found is None or found["code"] not in ("planned_stale", "planned_stale_late"):
        return None
    return _planned(reader, dict(found), now)


def line_for(reader: Reader, row: Mapping[str, Any], now: datetime) -> str | None:
    """The line of a watchdog notification, `None` for any other code or when it cannot be said.
    `NotYetError`: leave this one out now."""
    if row["code"] in (late_deliveries.CODE, delivery_wait.GIVEN_UP_CODE):
        return str(row["subject"])  # CL-925: finished when it was made
    if row["code"] == "agent_limit_exceeded":
        return _limit_exceeded(row)
    if row["code"] in ("lane_watch_silent", "lane_watch_back"):
        return _lane_watch(reader, row, now)
    if row["code"] == "lane_blocked":
        return _lane_blocked(reader, row, now)
    if row["delivery_reason"] == "dm":
        sender = reader.query_one(
            "SELECT author_id FROM dm_messages WHERE id = ?", (row["dm_message_id"],)
        )
        if sender is None or row["recipient_id"] != sender["author_id"]:
            return None
        return (
            f"postman: {_safe(row['delivery_id'])} {_safe(row['dm_message_id'])}"
            f" {_safe(row['state'])} ({_safe(row['last_error'] or row['code'])})"
        )
    if row["delivery_reason"] == "lane":
        # the alert id, never its category: `postman: dl_… lv_… <state> (<code>)`
        return (
            f"postman: {_safe(row['delivery_id'])} {_safe(row['lane_alert_id'])}"
            f" {_safe(row['state'])} ({_safe(row['last_error'] or row['code'])})"
        )
    if row["delivery_reason"] == "report_comment":
        # CL-498: the report's project and number, never its title
        found = reader.query_one(
            "SELECT r.number, p.slug FROM deliveries d JOIN reports r ON r.id = d.report_id"
            " JOIN projects p ON p.id = r.project_id WHERE d.id = ?",
            (row["delivery_id"],),
        )
        if found is None:
            return None
        return (
            f"postman: {_safe(row['delivery_id'])} report {_safe(found['slug'])}"
            f" {int(found['number'])} {_safe(row['state'])}"
            f" ({_safe(row['last_error'] or row['code'])})"
        )
    if row["delivery_reason"] == "scheduled":
        # CL-497: the delivery id and its state, never the task's name or instruction
        return (
            f"postman: {_safe(row['delivery_id'])} scheduled"
            f" {_safe(row['state'])} ({_safe(row['last_error'] or row['code'])})"
        )
    code = str(row["code"])
    if code == "attention":
        return _attention(reader, row, now)
    if code == "stalled_unanswered":
        return _unanswered(reader, row, now)
    if code in DELIVERY_ALERT_CODES:
        return _nudge_alert(reader, row, now)
    if code == "possible_unsent_input":
        return _unsent_input(reader, row, now)
    if code in ("planned_stale", "planned_stale_late"):
        return _planned(reader, row, now)
    if code == "subtasks_review":
        return _subtasks_review(reader, row)
    return None


def recipient_session(reader: Reader, recipient_id: str) -> str | None:
    """The herdr session to prompt for a recipient: its own agent row's, whoever it is (the
    coordinator included), `None` for anybody without one."""
    row = reader.query_one(
        "SELECT herdr_session FROM agents WHERE principal_id = ?", (recipient_id,)
    )
    return None if row is None or not row["herdr_session"] else str(row["herdr_session"])
