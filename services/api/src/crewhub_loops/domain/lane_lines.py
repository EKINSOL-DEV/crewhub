"""The line a `lane` delivery types into the lead (CL-82 K2b; PLAN-crewhub-loops-wake §3d).

Built server-side from stored ids, numbers and closed categories only: never screen text, never a
free string of the worker. Every name is checked against its pattern (else `?`).
"""

import json
import sqlite3
from datetime import datetime

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.deliveries import (
    _lane_delivered,
    lane_send_check,
    lead_ineligible,
    one_line,
    recipient_session,
)
from crewhub_loops.domain.delivery_kind_base import BaseKind, StartChecks
from crewhub_loops.domain.tx import Tx
from crewhub_loops.ids import PANE_ID_RE, PRINCIPAL_ID_RE, TICKET_KEY_RE
from crewhub_loops.timeutil import parse_iso, utcnow

NAME = PRINCIPAL_ID_RE  # CL-646: an agent's name is written once, in `ids`
MAX_LINE = 400
STATES = ("working", "idle", "done", "blocked", "unknown")


def _minutes(since: str | None, now: datetime) -> int:
    if not since:
        return 0
    try:
        return max(0, int((now - parse_iso(since)).total_seconds() // 60))
    except ValueError:
        return 0


def wake_line(reader: Reader, row: sqlite3.Row, *, now: datetime | None = None) -> str:
    """The one line a `lane` delivery types into the lead (§3d): ids, numbers and closed
    categories only, never screen text. Every name is checked against its pattern (else `?`)."""
    alert = reader.query_one("SELECT * FROM lane_alerts WHERE id = ?", (row["lane_alert_id"],))
    assert alert is not None
    evidence = json.loads(str(alert["evidence"]))
    moment = now or utcnow()
    if (
        alert["category"] == "held back"
    ):  # CL-173: the lead's cap held wakes back: one summary per hour
        held = [
            f"{h['name']} x{int(h['count'])}"
            for h in (evidence.get("held") or [])
            if isinstance(h, dict)
            and NAME.fullmatch(str(h.get("name")))
            and isinstance(h.get("count"), int)
        ]
        line = (
            f"lane: [lv {int(alert['display_seq'])}] held back by the cap: {', '.join(held) or '?'}"
        )
        return line[:MAX_LINE]
    name = one_line(str(alert["name"]))
    pane = one_line(str(alert["pane"]))
    # CL-173: only a ticket the lane's own status line names (validated); else the field is left out
    ticket = ""
    if alert["ticket_id"] is not None and alert["ticket_basis"] == "validated":
        found = reader.query_one("SELECT key FROM tickets WHERE id = ?", (alert["ticket_id"],))
        key = "" if found is None else str(found["key"])
        if TICKET_KEY_RE.fullmatch(key):
            ticket = key
    jobs = evidence.get("jobs") or {}
    if jobs.get("state") == "positive" and isinstance(jobs.get("count"), int):
        background = str(jobs["count"])
    elif jobs.get("state") == "known_zero":
        background = "0"
    else:
        background = "unknown"
    status = str(evidence.get("status", "unknown"))
    if status not in ("working", "idle", "done", "blocked", "unknown"):
        status = "unknown"
    category = str(alert["category"])
    if alert["kind"] == "blocked_reminder":
        category += " (reminder)"
    line = (
        f"lane: [lv {int(alert['display_seq'])}] {name if NAME.fullmatch(name) else '?'} {status}"
        f" since {_minutes(evidence.get('statusSince'), moment)} min"
        f"{f' | ticket {ticket}' if ticket else ''}"
        f" | last line: {category} | background jobs: {background}"
        f" | pane {pane if PANE_ID_RE.fullmatch(pane) else '?'}"
    )
    return line[:MAX_LINE]


class LaneKind(BaseKind):
    """The delivery kind of a lane wake (CL-592.4): its line is `wake_line`; it has the rules of a
    wake: no hand-off, no project, the lane's own verdict at the start."""

    reasons = ("lane",)
    leaves_with_agent = "keeps"  # belongs to no project
    lead_busy_allowed = True
    retry_at_once = True  # at `/started`: a busy lead is held by its own lane state

    def line(
        self, reader: Reader, row: sqlite3.Row, public_url: str, now: datetime | None, cfg: object
    ) -> str:
        return wake_line(reader, row)

    def send_check(self, reader: Reader, row: sqlite3.Row) -> str | None:
        return None

    def start_checks(self, tx: Tx, row: sqlite3.Row, now: datetime, cfg: object) -> StartChecks:
        return StartChecks(lane=lane_send_check(tx, row, now))

    def recipient_rule(self, reader: Reader, row: sqlite3.Row) -> str | None:
        return lead_ineligible(reader, row, project=False)

    def session(self, tx: Tx, row: sqlite3.Row) -> str:
        return recipient_session(tx, row, project=False)

    def event_extra(self, tx: Tx, row: sqlite3.Row) -> dict[str, str]:
        return {"laneAlertId": str(row["lane_alert_id"])}

    def on_forwarded(self, tx: Tx, row: sqlite3.Row, actor_id: str) -> None:
        _lane_delivered(tx, row, actor_id)
