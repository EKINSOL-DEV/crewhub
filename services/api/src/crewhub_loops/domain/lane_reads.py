"""What a person or a lead may read of the lane watch (CL-82 K2c; PLAN-wake §3i, §4.2).

Read authorisation, one rule for every read and every event:

* a human admin, and the operator agents (`Principal.is_operator`): everything;
* an agent of role `lead`: its own alerts and its own workers' lanes (and its own lane);
* the lane-watch probe: the state of its OWN host and nothing else;
* anybody else (a member, the router): refused. An alert of another lead is `not_found`, never
  `forbidden`, so its existence is not told.

Nothing here carries screen text: the evidence holds a state, a sequence number, job counts, a rule
id and times, and the label is built from closed words.
"""

import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import progress
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.lane_health import STALE_S, entries
from crewhub_loops.domain.lanes import LANE_WATCH_AGENT, signal_category
from crewhub_loops.timeutil import parse_iso

MAX_LIMIT = 200


@dataclass(frozen=True)
class Scope:
    kind: str  # "all" | "lead" | "host"
    lead_id: str | None = None
    host: str | None = None


def scope_of(reader: Reader, principal: Principal) -> Scope:
    if principal.is_operator:
        return Scope("all")
    if principal.kind == "agent" and principal.agent_role == "lead":
        return Scope("lead", lead_id=principal.id)
    if principal.kind == "agent" and principal.id == LANE_WATCH_AGENT:
        row = reader.query_one(
            "SELECT host_label FROM agents WHERE principal_id = ?", (principal.id,)
        )
        host = (row["host_label"] if row is not None else None) or os.environ.get(
            "CHL_LANE_WATCH_HOST"
        )  # before its first batch the probe has no label: the server's own setting names it
        if host:
            return Scope("host", host=str(host))
    raise ApiError("forbidden", "The lane watch is for leads and operators")


def _minutes(since: str, now: datetime) -> int:
    try:
        return max(0, int((now - parse_iso(since)).total_seconds() // 60))
    except ValueError:
        return 0


def _coverage(health: sqlite3.Row | None, session: str) -> dict[str, Any] | None:
    if health is None:
        return None
    for entry in entries(health):
        if entry.get("name") == session:
            return entry
    return None


def label_of(row: sqlite3.Row, health: sqlite3.Row | None, now: datetime) -> tuple[str, bool]:
    """(label, stale): the words the Team strip and a lead read. A lane whose session failed to
    probe is `session down`; one nothing has been heard of for over 60 s is `stale`."""
    cover = _coverage(health, str(row["session"]))
    if cover is not None and cover.get("ok") is False:
        return "session down", True
    heard = [str(row["received_at"])]
    if cover is not None and cover.get("ok") is True and cover.get("at"):
        heard.append(str(cover["at"]))
    try:
        age = (now - parse_iso(max(heard))).total_seconds()
    except ValueError:
        age = STALE_S + 1
    if age > STALE_S:
        return "stale", True
    status = str(row["status"])
    minutes = _minutes(str(row["status_since"]), now)
    if status == "working":
        return "working", False
    if status == "blocked":
        return f"blocked ({signal_category(row['signal_kind'], row['signal_rule'])})", False
    if status in ("idle", "done"):
        if row["jobs_state"] == "positive":
            return f"waiting on job {minutes} min", False
        if row["jobs_state"] == "unknown":
            return "jobs unknown", False
        return f"quiet {minutes} min, no report", False
    return "unknown", False


def _leads(reader: Reader, rows: list[sqlite3.Row]) -> dict[tuple[str, str, str], str | None]:
    """The lead of each lane (a worker's `<stem>-lead`; a lead's own lane is its own), per host and
    session: a session of the same name on another host is another team."""
    by_session: dict[tuple[str, str], set[str]] = {}
    for r in rows:
        by_session.setdefault((str(r["host"]), str(r["session"])), set()).add(str(r["name"]))
    sessions = sorted(by_session)
    maps = progress.worker_leads(reader, [sorted(by_session[s]) for s in sessions])
    out: dict[tuple[str, str, str], str | None] = {}
    for session, mapping in zip(sessions, maps, strict=True):
        for name in by_session[session]:
            lead = mapping.get(name)
            if lead is None:
                agent = reader.query_one("SELECT role FROM agents WHERE principal_id = ?", (name,))
                lead = name if agent is not None and agent["role"] == "lead" else None
            out[(session[0], session[1], name)] = lead
    return out


def lane_state(
    reader: Reader,
    scope: Scope,
    *,
    now: datetime,
    lead: str | None = None,
    host: str | None = None,
) -> tuple[list[dict[str, Any]], int | None]:
    """The lanes (not `gone`) and the age of the newest batch of the host asked for."""
    if scope.kind == "host":
        if host is not None and host != scope.host:
            raise ApiError("forbidden", "A probe reads the state of its own host only")
        host = scope.host
    rows = reader.query(
        "SELECT * FROM lane_observations WHERE status != 'gone' AND (:host IS NULL OR host = :host)"
        " ORDER BY host, session, name",
        {"host": host},
    )
    leads = _leads(reader, rows)
    health = {str(h["host"]): h for h in reader.query("SELECT * FROM lane_watch_health")}
    out: list[dict[str, Any]] = []
    for r in rows:
        lane_lead = leads.get((str(r["host"]), str(r["session"]), str(r["name"])))
        if scope.kind == "lead" and lane_lead != scope.lead_id:
            continue
        if lead is not None and lane_lead != lead:
            continue
        label, stale = label_of(r, health.get(str(r["host"])), now)
        out.append(
            {
                "host": r["host"],
                "session": r["session"],
                "name": r["name"],
                "pane": r["pane"],
                "status": r["status"],
                "label": label,
                "status_since": r["status_since"],
                "minutes": _minutes(str(r["status_since"]), now),
                "jobs": {"state": r["jobs_state"], "count": r["jobs_count"]},
                "gate_waiting": bool(r["gate_waiting"]),
                "lead_id": lane_lead,
                "stale": stale,
            }
        )
    newest = reader.query_one(
        "SELECT received_at FROM lane_watch_health WHERE (:host IS NULL OR host = :host)"
        " ORDER BY received_at DESC LIMIT 1",
        {"host": host},
    )
    age = (
        None
        if newest is None
        else max(0, int((now - parse_iso(str(newest["received_at"]))).total_seconds()))
    )
    return out, age


_ALERT_SQL = (
    "SELECT la.*, t.key AS ticket_key, d.state AS delivery_state FROM lane_alerts la"
    " LEFT JOIN tickets t ON t.id = la.ticket_id LEFT JOIN deliveries d ON d.id = la.delivery_id"
)


def _alert_out(row: sqlite3.Row) -> dict[str, Any]:
    try:
        evidence = json.loads(str(row["evidence"]))
    except ValueError:
        evidence = {}
    return {
        "id": row["id"],
        "display_seq": row["display_seq"],
        "host": row["host"],
        "session": row["session"],
        "name": row["name"],
        "pane": row["pane"],
        "kind": row["kind"],
        "category": row["category"],
        "state": row["state"],
        "suppressed_reason": row["suppressed_reason"],
        "resolution": row["resolution"],
        "lead_id": row["lead_id"],
        "ticket_key": row["ticket_key"],
        "ticket_basis": row["ticket_basis"],
        "evidence": evidence if isinstance(evidence, dict) else {},
        "opened_at": row["opened_at"],
        "delivered_at": row["delivered_at"],
        "resolved_at": row["resolved_at"],
        "delivery_id": row["delivery_id"],
        "delivery_state": row["delivery_state"],
    }


def list_alerts(
    reader: Reader,
    scope: Scope,
    *,
    lead: str | None = None,
    lane: str | None = None,
    state: str | None = None,
    since: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Newest first. A lead sees its own only (`lead=` of another lead is an empty answer)."""
    if scope.kind == "host":
        raise ApiError("forbidden", "A probe reads the lane state only")
    clauses: list[str] = []
    params: list[Any] = []
    if scope.kind == "lead":
        clauses.append("la.lead_id = ?")
        params.append(scope.lead_id)
    if lead is not None:
        clauses.append("la.lead_id = ?")
        params.append(lead)
    if lane is not None:
        clauses.append("la.name = ?")
        params.append(lane)
    if state is not None:
        clauses.append("la.state = ?")
        params.append(state)
    if since is not None:
        clauses.append("la.opened_at >= ?")
        params.append(since)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = reader.query(
        f"{_ALERT_SQL}{where} ORDER BY la.display_seq DESC LIMIT ?",  # noqa: S608
        (*params, max(1, min(limit, MAX_LIMIT))),
    )
    return [_alert_out(r) for r in rows]


def get_alert(reader: Reader, scope: Scope, ident: str) -> dict[str, Any]:
    """One alert by its `lv_…` id or its display number; another lead's alert is `not_found`."""
    if scope.kind == "host":
        raise ApiError("forbidden", "A probe reads the lane state only")
    if ident.isdigit():
        row = reader.query_one(f"{_ALERT_SQL} WHERE la.display_seq = ?", (int(ident),))  # noqa: S608
    else:
        row = reader.query_one(f"{_ALERT_SQL} WHERE la.id = ?", (ident,))  # noqa: S608
    if row is None or (scope.kind == "lead" and row["lead_id"] != scope.lead_id):
        raise ApiError("not_found", "Alert not found")
    return _alert_out(row)


__all__ = ["Scope", "get_alert", "label_of", "lane_state", "list_alerts", "scope_of"]
