"""Lane-watch ingest (CL-82 K2a; PLAN-crewhub-loops-wake §3c-§3i, §4): the probe posts what it
saw of every lane; this module keeps the latest observation per lane, tracks episodes, and
decides, by fixed rules against its own stored times, whether an episode becomes an alert and
whom it wakes.

Nothing here reads a screen. The evidence is a state, a sequence number, a job count, a signal
kind and a rule id. An alert is one row per (lane identity, episode, kind): a repeat, a restart of
the watcher or a replayed batch never makes a second one. In mode `observe` every alert is
recorded and suppressed (`mode_observe`): no delivery exists. In mode `nudge` a wake is a third
delivery subject (`reason = 'lane'`), drained by the postman like any other.
"""

import json
import logging
import os
import re
import sqlite3
import time
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.contracts.lanes import (
    UNWATCHED_MAX,
    AlertOut,
    LaneObservations,
    LaneObservationsResult,
    ObservedLane,
)
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, delegations, features, lane_marks, needs_login, progress
from crewhub_loops.domain.agent_validation import key_like
from crewhub_loops.domain.common import Reader, get_principal
from crewhub_loops.domain.coordinator import coordinator_id
from crewhub_loops.domain.deliveries import LEAD_AGENT_SQL, notify_coordinator, one_line
from crewhub_loops.domain.hosts import working_host
from crewhub_loops.domain.lane_lines import wake_line  # noqa: F401  (K2a's name for it)
from crewhub_loops.domain.project_rules import SESSION_RE as SESSION_NAME_RE
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.domain.write_journal import UPDATE, authorize, one_row
from crewhub_loops.ids import PRINCIPAL_ID_RE, TICKET_KEY_RE, new_id
from crewhub_loops.timeutil import parse_iso, to_iso, utcnow

log = logging.getLogger(__name__)

KEY_SHAPED = (
    "[key-shaped]"  # the audit evidence of an identifier that looks like a key (`_audit_word`)
)
LANE_WATCH_AGENT = "lane-watch"
MIN_INTERVAL_S = 1.0  # one PUT per second per key
FUTURE_SKEW_S = 60
FRESH_S = 60  # an observation older than this (a replay) stores but never opens an alert
CONFIRM_GAP_S = 1.0
GRACE_S = 30
LANE_CAP_S = 10 * 60
LEAD_CAP_S = 60 * 60
LEAD_CAP_N = 6
# CL-772: a blocked stretch still blocked this long after its stored `status_since` opens ONE
# `blocked_reminder` (generation 0): to its lead by the wake road, or, for a lane with no lead above
# it, as one notice to the coordinator (`LANE_BLOCKED_CODE`), unless the lane is the coordinator's.
REMINDER_S = 10 * 60
LANE_BLOCKED_CODE = "lane_blocked"
NAME = PRINCIPAL_ID_RE  # CL-646: an agent's name is written once, in `ids`
KEY_TOKEN = re.compile(r"[A-Z][A-Z0-9]{1,7}-[1-9][0-9]{0,8}(?:\.[1-9][0-9]{0,2})?")
MAX_LINE = 400

_last_put: dict[str, float] = {}

CLASS_OF = {
    "working": "working",
    "blocked": "blocked",
    "idle": "quiet",
    "done": "quiet",
    "unknown": "unknown",
}
QUIET_AFTER_S = 180.0  # a lane idle or done this long is a quiet candidate (§3e)
JOBS_FRESH_S = 30.0  # the job count must have been read this recently
JOBS_FUTURE_S = 5.0  # clock margin: a count read later than this after the server's now is refused
# the only reasons a new generation may follow; every other suppression is final for its episode
TRANSIENT = frozenset({"background", "jobs_unknown", "gate_waiting"})
MAX_QUIET_ROWS = (
    8  # history rows (generations) of one episode; the row that opens an alert is always allowed
)
CONFIRMED_KINDS = frozenset({"capacity", "model_switch", "question"})
# CL-173: when the lead cap holds wakes back, ONE summary wake per hour tells the lead which lanes
# were held. It rides on the newest held-back (`cap`) alert row, which becomes an open alert of this
# category (no schema change); it counts as one of the lead's wakes of the hour, and the lifecycle
# of its lane (working again, an ack) does not end it.
HELD_CATEGORY = "held back"
HELD_NAMES_MAX = 8
# The last-line category of the wake (§3d): closed, no screen text.
CATEGORY = {
    "dialog": "approval dialog",
    "question": "question form",
    "capacity": "at capacity",
    "model_switch": "model switch",
    "error": "error",
}
# A rule that reads a distinct screen of its kind has its own category (CL-106): the folder-trust
# dialog asks about the folder, it is not an approval of a tool call.
RULE_CATEGORY = {"folder_trust_dialog": "trust dialog"}
WAITING_PREFIX = re.compile(r"^\s*(?:wacht|waiting)\s*:", re.IGNORECASE)


def rate_limit(principal_id: str, *, mono: float | None = None) -> None:
    """429 when this key posted less than `MIN_INTERVAL_S` ago (the probe paces itself)."""
    now = time.monotonic() if mono is None else mono
    last = _last_put.get(principal_id)
    if last is not None and now - last < MIN_INTERVAL_S:
        raise ApiError(
            "too_many_attempts",
            "One lane-watch batch per second",
            {"retryAfter": max(1, int(MIN_INTERVAL_S))},
        )
    _last_put[principal_id] = now


def is_installation_lead(reader: Any, agent_id: str) -> bool:
    return (
        reader.query_one(
            "SELECT 1 FROM (" + LEAD_AGENT_SQL + ") WHERE principal_id = ?",  # noqa: S608
            (agent_id,),
        )
        is not None
    )


def nudge_leads() -> frozenset[str]:
    """The leads a LIST limits the wakes to (`CHL_LANE_NUDGE_LEADS`, CSV). EMPTY or not set = no
    limit: every lead of this installation (`LEAD_AGENT_SQL`), CL-467."""
    raw = os.environ.get("CHL_LANE_NUDGE_LEADS", "")
    return frozenset(n.strip() for n in raw.split(",") if n.strip())


def nudge_allows(reader: Any, lane: str, lead: str | None) -> bool:
    """The list rules of a wake, once: the lane is on the lane list (an empty list = every lane) AND
    the lead is on the lead list (an empty list = every lead of the installation: only agents of the
    role `lead`, see `LEAD_AGENT_SQL`). The mode, the caps, the lead's own helpers only, the held
    transport and the claim's revalidation are NOT here: they stay where they were."""
    return lead is not None and lane_nudged(lane) and lead_nudged(reader, lead)


def lane_nudged(lane: str) -> bool:
    lanes = nudge_lanes()
    return not lanes or lane in lanes


def lead_nudged(reader: Any, lead: str) -> bool:
    leads = nudge_leads()
    return lead in leads if leads else is_installation_lead(reader, lead)


def nudge_lanes() -> frozenset[str]:
    """The lanes a LIST limits the wakes to: `CHL_LANE_NUDGE_LANES`, CSV of lane names. EMPTY or not
    set = no limit: every lane (CL-467; before it an empty list meant never a nudge).

    A wake goes out as a nudge only when ALL of these hold: the mode is `nudge` (`lane_wakes`), the
    lane is allowed by `nudge_lanes()` and its lead by `nudge_leads()` (see `nudge_allows`), and the
    caps of `_suppression` hold (also with an empty list).

    The rules are judged when the alert OPENS and again when its wake is about to be typed
    (`deliveries.lane_allowed`). An alert that opened suppressed is never promoted later (no
    surprise wake for an old episode): only a new episode counts under changed rules.

    A lane that is not in the list is suppressed with the reason `not_nudge_lead`. The closed set
    of `lane_alerts.suppressed_reason` (a CHECK of migration 033) has no code of its own for a
    lane, and adding one would rebuild the table, so the lane rule reuses the lead's code: "this
    lane is not one that is nudged"."""
    raw = os.environ.get("CHL_LANE_NUDGE_LANES", "")
    return frozenset(n.strip() for n in raw.split(",") if n.strip())


def _bind_host(tx: Tx, principal_id: str, host: str) -> None:
    """The agent's host label: `CHL_LANE_WATCH_HOST` when the server names it, else bound by the
    agent's first accepted batch; fixed afterwards."""
    configured = os.environ.get("CHL_LANE_WATCH_HOST")
    if configured and configured != host:
        raise ApiError("host_mismatch", "This key reports for another host", status=403)
    row = tx.query_one("SELECT host_label FROM agents WHERE principal_id = ?", (principal_id,))
    if row is None:
        raise ApiError("forbidden", "Not a registered agent")
    if row["host_label"] is None:
        with authorize(tx, IDENTITY, one_row("agents", UPDATE, principal_id, "host_label")):
            tx.execute(
                "UPDATE agents SET host_label = ? WHERE principal_id = ? AND host_label IS NULL",
                (host, principal_id),
            )
    elif row["host_label"] != host:
        raise ApiError("host_mismatch", "This key reports for another host", status=403)


def _ticket_for(tx: Tx, lead: str, context_line: str) -> tuple[str | None, str]:
    """§3h: a key in the status line that is one of the lead's own `in_progress` tickets
    (validated); else none. CL-173: the lead's only in-progress ticket is NO LONGER guessed
    (inferred): builders work on their own tickets, so the guess named the wrong one or none."""
    mine = tx.query(
        "SELECT t.id, t.key FROM tickets t JOIN projects p ON p.id = t.project_id"
        " WHERE t.assignee_id = ? AND t.status = 'in_progress' AND t.archived_at IS NULL"
        " AND p.tutorial_run_id IS NULL ORDER BY t.key",  # a tutorial ticket is "no ticket" (O8a)
        (lead,),
    )
    by_key = {str(r["key"]): str(r["id"]) for r in mine}
    for token in KEY_TOKEN.findall(context_line.upper()):
        if token in by_key and TICKET_KEY_RE.fullmatch(token):
            return by_key[token], "validated"
    return None, "none"


def lead_of(tx: Tx, host: str, session: str, name: str) -> str | None:
    """The enabled lead this worker reports to (`progress.worker_leads` over the lanes of its
    session), else None (a lead itself, or a lane without one)."""
    names = {
        str(r["name"])
        for r in tx.query(
            "SELECT name FROM lane_observations WHERE host = ? AND session = ?"
            " AND status != 'gone'",
            (host, session),
        )
    }
    names.add(name)
    lead = progress.worker_leads(tx, [sorted(names)])[0].get(name)
    if lead is None:
        return None
    agent = get_principal(tx, lead)
    if agent is None or agent["agent_role"] != "lead" or bool(agent["agent_disabled"]):
        return None
    return lead


def emit_alert(tx: Tx, alert_id: str, actor_id: str) -> None:
    """`lane.alert`: the alert as the stream tells it (ids and closed categories, never screen
    text); admins, operators and the alert's lead see it (`stream.event_visibility_sql`).
    The cap summary (CL-173) is an alert of category `held back` on its carrier's row: a stream
    reader keys it on the category, not on the kind or the lane name (those are the carrier's)."""
    row = tx.query_one(
        "SELECT la.*, t.key AS ticket_key FROM lane_alerts la"
        " LEFT JOIN tickets t ON t.id = la.ticket_id WHERE la.id = ?",
        (alert_id,),
    )
    if row is None:
        return
    tx.emit(
        "lane.alert",
        actor_id=actor_id,
        payload={
            "id": row["id"],
            "displaySeq": row["display_seq"],
            "session": row["session"],
            "name": row["name"],
            "kind": row["kind"],
            "category": row["category"],
            "state": row["state"],
            "suppressedReason": row["suppressed_reason"],
            "leadId": row["lead_id"],
            "ticketKey": row["ticket_key"],
            "ticketBasis": row["ticket_basis"],
        },
    )


def _end_alerts(
    tx: Tx, where: str, args: tuple[object, ...], resolution: str, now: str, actor: str
) -> None:
    """End the matching open or delivered alerts of one lane, and tell the stream about each."""
    ids = [
        str(r["id"])
        for r in tx.query(
            "SELECT id FROM lane_alerts WHERE host = ? AND session = ? AND name = ?"  # noqa: S608
            f" AND state IN ('open', 'delivered') AND category != '{HELD_CATEGORY}'{where}",
            args,
        )
    ]
    for alert_id in ids:
        tx.execute(
            "UPDATE lane_alerts SET state = 'resolved', resolution = ?, resolved_at = ?"
            " WHERE id = ?",
            (resolution, now, alert_id),
        )
        emit_alert(tx, alert_id, actor)


def _close_old_summaries(tx: Tx, actor_id: str, since: str, now: str) -> None:
    """A summary older than its hour is over: its alert is resolved (`changed`)."""
    for row in tx.query(
        "SELECT id, evidence FROM lane_alerts WHERE category = ? AND state IN ('open', 'delivered')"
        " AND opened_at < ?",
        (HELD_CATEGORY, since),
    ):
        evidence = json.loads(str(row["evidence"]))
        evidence["summaryEnded"] = "hour"  # `changed` is the closed set's word: this says why
        tx.execute(
            "UPDATE lane_alerts SET state = 'resolved', resolution = 'changed', resolved_at = ?,"
            " evidence = ? WHERE id = ?",
            (now, dumps(evidence), row["id"]),
        )
        emit_alert(tx, str(row["id"]), actor_id)


def _held_summary(tx: Tx, actor_id: str, now: datetime) -> None:
    """CL-173: for each nudge lead whose wakes the cap held back in the last hour, once the hour has
    ROOM again (the cap counts this wake too) and no summary went out in that hour: turn the newest
    held-back alert into the one summary wake, naming the lanes and how often. A lead that is not a
    nudge lead, or a mode other than `nudge`, gets none."""
    since = to_iso(now - timedelta(seconds=LEAD_CAP_S))
    _close_old_summaries(tx, actor_id, since, to_iso(now))
    leads = [
        str(r["lead_id"])
        for r in tx.query(
            "SELECT DISTINCT lead_id FROM lane_alerts WHERE suppressed_reason = 'cap'"
            " AND state = 'suppressed' AND opened_at >= ? AND lead_id IS NOT NULL",
            (since,),
        )
    ]
    for lead in leads:
        if not lead_nudged(tx, lead):
            continue
        summarised = tx.query_one(
            "SELECT 1 FROM lane_alerts WHERE lead_id = ? AND category = ? AND opened_at >= ?",
            (lead, HELD_CATEGORY, since),
        )
        count = tx.query_one(
            "SELECT count(*) AS n FROM lane_alerts WHERE lead_id = ? AND state != 'suppressed'"
            " AND opened_at >= ?",
            (lead, since),
        )
        if summarised is not None or count is None or int(count["n"]) >= LEAD_CAP_N:
            continue  # one per hour, and never beyond the cap
        newest = next(
            (
                r
                for r in tx.query(
                    "SELECT id, name, evidence, opened_at FROM lane_alerts WHERE lead_id = ?"
                    " AND suppressed_reason = 'cap' AND state = 'suppressed' AND opened_at >= ?"
                    " ORDER BY opened_at DESC, rowid DESC",
                    (lead, since),
                )
                if lane_nudged(
                    str(r["name"])
                )  # the carrier must be a lane that may still be nudged
            ),
            None,
        )
        if newest is None:
            continue
        held = tx.query(
            "SELECT name, count(*) AS n FROM lane_alerts WHERE lead_id = ?"
            " AND suppressed_reason = 'cap' AND opened_at >= ?"
            " GROUP BY name ORDER BY n DESC, name LIMIT ?",
            (lead, since, HELD_NAMES_MAX),
        )
        evidence = json.loads(str(newest["evidence"]))
        evidence["held"] = [{"name": str(r["name"]), "count": int(r["n"])} for r in held]
        # what the carrier was before it carried the summary (counts exclude category `held back`)
        evidence["heldFrom"] = {"openedAt": str(newest["opened_at"]), "reason": "cap"}
        alert_id = str(newest["id"])
        tx.execute(
            "UPDATE lane_alerts SET state = 'open', suppressed_reason = NULL, category = ?,"
            " opened_at = ?, evidence = ? WHERE id = ?",
            (HELD_CATEGORY, to_iso(now), dumps(evidence), alert_id),
        )
        _create_delivery(tx, actor_id, alert_id, lead)
        emit_alert(tx, alert_id, actor_id)


def _resolve(
    tx: Tx, host: str, session: str, name: str, resolution: str, now: str, actor_id: str
) -> None:
    """End the open alerts of a lane's previous episode."""
    _end_alerts(tx, "", (host, session, name), resolution, now, actor_id)


def _end_signal_alerts(tx: Tx, host: str, session: str, name: str, now: str, actor_id: str) -> None:
    """The screen no longer shows what an open signal alert was about: it ends (`changed`)."""
    _end_alerts(
        tx,
        " AND kind IN ('capacity', 'model_switch', 'question', 'error')",
        (host, session, name),
        "changed",
        now,
        actor_id,
    )


def quiet_category(context_line: str) -> str:
    """The last-line category of a quiet wake, from the status line the lane itself wrote (closed
    set, no text)."""
    if WAITING_PREFIX.match(context_line):
        return "waiting"
    kind = progress.classify(context_line, first=False)
    return {"done": "reported done", "question": "question"}.get(kind, "no report")


def signal_category(signal_kind: str | None, signal_rule: str | None) -> str:
    """The category of a blocked lane's signal: its rule's own when it has one, else its kind's."""
    return RULE_CATEGORY.get(signal_rule or "") or CATEGORY.get(signal_kind or "", "blocked")


def _category(
    kind: str, signal_kind: str | None, context_line: str = "", signal_rule: str | None = None
) -> str:
    if kind == "quiet":
        return quiet_category(context_line)
    if kind in ("blocked", "blocked_reminder"):
        return signal_category(signal_kind, signal_rule)
    return CATEGORY[kind]


_UNSET = object()


def _suppression(
    tx: Tx,
    *,
    mode: str,
    obs: ObservedLane,
    prev_hold: tuple[str | None, str | None],
    lead: str | None,
    kind: str,
    host: str,
    now: datetime,
) -> str | None:
    """The first rule that keeps this alert from waking anyone, else None (it wakes)."""
    if mode != "nudge":
        return "mode_observe"
    if lead is None:
        return "no_recipient"
    if not nudge_allows(tx, obs.name, lead):
        return "not_nudge_lead"  # the lead is not nudged, or this lane is not on the allowlist
    lane_since = to_iso(now - timedelta(seconds=LANE_CAP_S))
    woken = tx.query(
        "SELECT kind FROM lane_alerts WHERE host = ? AND session = ? AND name = ?"
        " AND state != 'suppressed' AND category != ? AND opened_at >= ?",  # the summary is no wake
        (host, obs.session, obs.name, HELD_CATEGORY, lane_since),
    )
    # a confirmed `blocked` passes the per-lane cap once, and so does its reminder (CL-772): the
    # `blocked` wake of the same stretch is often still inside the lane's cap window
    passes = kind in ("blocked", "blocked_reminder") and all(r["kind"] != kind for r in woken)
    if woken and not passes:
        return "lane_cap"
    lead_since = to_iso(now - timedelta(seconds=LEAD_CAP_S))
    count = tx.query_one(
        "SELECT count(*) AS n FROM lane_alerts WHERE lead_id = ? AND state != 'suppressed'"
        " AND opened_at >= ?",
        (lead, lead_since),
    )
    if count is not None and int(count["n"]) >= LEAD_CAP_N:
        return "cap"
    return None


def _open_alert(
    tx: Tx,
    *,
    actor_id: str,
    host: str,
    obs: ObservedLane,
    episode_seq: int,
    generation: int,
    kind: str,
    signal_kind: str | None,
    signal_rule: str | None,
    status_since: str,
    mode: str,
    prev_hold: tuple[str | None, str | None],
    jobs: Mapping[str, object],
    now: datetime,
    forced_reason: str | None = None,
    last_reason: str | None | object = _UNSET,
) -> AlertOut | None:
    """Open one alert row (a suppressed one is history). `forced_reason` is a suppression the
    caller already
    knows (a quiet alert's `background`, `gate_waiting`, ...); `last_reason` is the verdict of the
    previous row of
    the same episode, and an unchanged verdict writes no new row."""
    exists = tx.query_one(
        "SELECT 1 FROM lane_alerts WHERE host = ? AND session = ? AND name = ? AND pane = ?"
        " AND agent_session = ? AND episode_seq = ? AND generation = ? AND kind = ?",
        (host, obs.session, obs.name, obs.pane, obs.agent_session, episode_seq, generation, kind),
    )
    if exists is not None:
        return None
    lead = lead_of(tx, host, obs.session, obs.name)
    hold_until = prev_hold[0]
    if mode == "nudge" and hold_until is not None and obs.observed_at < hold_until:
        # Startup and compact grace (§3e) defers the decision: the episode is still open after the
        # hold, and a later observation of it opens the alert then. Never a permanent suppression.
        return None
    ticket_id, basis = (None, "none") if lead is None else _ticket_for(tx, lead, obs.context_line)
    reason = forced_reason or _suppression(
        tx, mode=mode, obs=obs, prev_hold=prev_hold, lead=lead, kind=kind, host=host, now=now
    )
    if last_reason is not _UNSET and reason == last_reason:
        return None
    alert_id = new_id("lv_")
    seq_row = tx.query_one("SELECT COALESCE(MAX(display_seq), 0) + 1 AS n FROM lane_alerts")
    assert seq_row is not None
    evidence = {
        "status": obs.status,
        "seq": obs.seq,
        "seqGap": obs.seq_gap,
        "jobs": jobs,
        "gate": {"waiting": obs.gate.waiting, "match": obs.gate.match},
        "rule": signal_rule,
        "signal": signal_kind,
        "parserVersion": None,
        "observedAt": obs.observed_at,
        "statusSince": status_since,
    }
    state = "suppressed" if reason else "open"
    tx.execute(
        "INSERT INTO lane_alerts (id, display_seq, host, session, name, pane, agent_session,"
        " episode_seq, generation, kind, category, state, suppressed_reason, lead_id, ticket_id,"
        " ticket_basis, evidence, opened_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            alert_id,
            seq_row["n"],
            host,
            obs.session,
            obs.name,
            obs.pane,
            obs.agent_session,
            episode_seq,
            generation,
            kind,
            _category(kind, signal_kind, obs.context_line, signal_rule),
            state,
            reason,
            lead,
            ticket_id,
            basis,
            dumps(evidence),
            to_iso(now),
        ),
    )
    if reason is None:
        assert lead is not None
        _create_delivery(tx, actor_id, alert_id, lead)
    emit_alert(tx, alert_id, actor_id)
    return AlertOut(id=alert_id, kind=kind, state=state, suppressed_reason=reason)  # type: ignore[arg-type]


def _create_delivery(tx: Tx, actor_id: str, alert_id: str, lead: str) -> None:
    from crewhub_loops.domain.identity_migration import resolve_alias

    if not tx.dispatch_open():
        return  # dispatch gated (O1a): the alert is kept, no delivery row
    recipient = resolve_alias(tx, lead) or lead
    delivery_id = new_id("dl_")
    seq = tx.emit(
        "delivery.created",
        actor_id=actor_id,
        payload={
            "deliveryId": delivery_id,
            "recipientId": recipient,
            "reason": "lane",
            "laneAlertId": alert_id,
        },
    )
    stamp = to_iso(utcnow())
    tx.execute(
        "INSERT INTO deliveries (id, event_seq, recipient_id, reason, lane_alert_id, created_at,"
        " updated_at) VALUES (?, ?, ?, 'lane', ?, ?, ?)",
        (delivery_id, seq, recipient, alert_id, stamp, stamp),
    )
    tx.execute("UPDATE lane_alerts SET delivery_id = ? WHERE id = ?", (delivery_id, alert_id))


def _candidate(
    cls: str, class_obs: int, signal_kind: str | None, signal_obs: int
) -> tuple[str, str | None] | None:
    """(alert kind, signal kind) an episode qualifies for now (§3e), else None. A signal is
    confirmed by observations since THAT signal first appeared (`signal_obs`), never by how long
    the lane has been in its state: a lane blocked or idle for an hour that shows a dialog now has
    one observation of it."""
    if cls == "blocked":
        if class_obs < 2 or (signal_kind is not None and signal_obs < 2):
            return None
        return ("blocked", signal_kind)
    if cls in ("quiet", "unknown") and signal_kind is not None:
        if signal_kind == "error":
            return ("error", signal_kind)
        if signal_kind in CONFIRMED_KINDS and signal_obs >= 2:
            return (signal_kind, signal_kind)
    return None


def _quiet_alert(
    tx: Tx,
    *,
    actor_id: str,
    host: str,
    obs: ObservedLane,
    episode_seq: int,
    status_since: str,
    mode: str,
    prev_hold: tuple[str | None, str | None],
    jobs: Mapping[str, object],
    now: datetime,
) -> AlertOut | None:
    """The quiet rule (§3e), judged on every quiet observation: idle or done for 180 s (stored
    times, not the probe's word), the job count read as zero within 30 s of NOW (the server's
    evaluation time, never the observation's: a replayed or late batch with an old zero opens
    nothing), no gate wait, no mark. Evidence that says otherwise for a TRANSIENT reason
    (`background`, `jobs_unknown`, `gate_waiting`) is a suppressed history row; when the evidence
    later satisfies the rule a NEW row opens (`generation` + 1). Every policy suppression (`acked`,
    `quieted`, caps, mode, allowlist, no recipient) ends the decision for the episode for good,
    even if the cap or the configuration changes later. An episode has at most one alert that is
    not suppressed."""
    observed = parse_iso(obs.observed_at)
    if (observed - parse_iso(status_since)).total_seconds() < QUIET_AFTER_S:
        return None
    rows = tx.query(
        "SELECT generation, state, suppressed_reason FROM lane_alerts"
        " WHERE host = ? AND session = ?"
        " AND name = ? AND pane = ? AND agent_session = ? AND episode_seq = ? AND kind = 'quiet'"
        " ORDER BY generation",
        (host, obs.session, obs.name, obs.pane, obs.agent_session, episode_seq),
    )
    last = rows[-1] if rows else None
    if any(r["state"] != "suppressed" or r["suppressed_reason"] not in TRANSIENT for r in rows):
        return None  # an alert opened, or a policy suppression decided this episode for good
    forced: str | None = None
    mark = lane_marks.active(
        tx,
        host=host,
        session=obs.session,
        name=obs.name,
        agent_session=obs.agent_session,
        episode_seq=episode_seq,
        now=now,
    )
    if mark == "lead_input":
        return None  # the lead gave the lane input a moment ago: delay the decision, decide nothing
    if mark is not None:
        forced = mark
    elif (
        obs.gate.match == "pid"
    ):  # a label match proves nothing: only a pid of the pane's own shell
        forced = "gate_waiting"
    elif obs.jobs.state == "positive":
        forced = "background"
    elif obs.jobs.state != "known_zero":
        forced = "jobs_unknown"
    else:
        read = None if obs.jobs.observed_at is None else parse_iso(obs.jobs.observed_at)
        # fresh against the server's own evaluation time; a read from the future is refused
        if (
            read is None
            or read < now - timedelta(seconds=JOBS_FRESH_S)
            or read > now + timedelta(seconds=JOBS_FUTURE_S)
        ):
            return None  # not evidence of zero: wait for a fresh read
    if forced is not None and len(rows) >= MAX_QUIET_ROWS:
        return None
    return _open_alert(
        tx,
        actor_id=actor_id,
        host=host,
        obs=obs,
        episode_seq=episode_seq,
        generation=0 if last is None else int(last["generation"]) + 1,
        kind="quiet",
        signal_kind=None,
        signal_rule=None,
        status_since=status_since,
        mode=mode,
        prev_hold=prev_hold,
        jobs=jobs,
        now=now,
        forced_reason=forced,
        last_reason=_UNSET if last is None else last["suppressed_reason"],
    )


def _new_episode_seq(tx: Tx, host: str, obs: ObservedLane, prev: Any) -> int:
    """CL-625: the number of an episode that STARTS now: herdr's `seq` of the observation, unless
    this lane already used that number or a higher one; then the highest used number + 1.

    An episode's number keys its alerts (`idx_lane_alerts_episode`, `_open_alert`'s "already
    decided") and its marks (`lane_marks`: an ack is bound to it). herdr's counter starts again
    after a herdr restart (CL-623), so an old episode 120 and a new one at seq 120 would share one
    key and the new alert would be skipped in silence. The numbers of a lane never go down: a new
    episode is above every episode of the same lane (host, session, name; any pane or agent
    session: stricter, harmless) that holds an alert or a mark, and above the episode the lane row
    holds now. An episode with neither has nothing to collide with.

    THREAT MODEL: an honest fault (a herdr restart), not hostile input. THE INVARIANT: a real alert
    of a new episode is never skipped because an old episode had the same number, and no alert is
    opened twice (an episode that CONTINUES keeps its number: its decided alerts stay decided).

    Runs only when an episode starts, inside the batch's transaction (`ingest`'s `write_tx`:
    BEGIN IMMEDIATE, one writer at a time), which then stores the number in the lane row: two
    batches cannot read one maximum and hand out one number twice. Two reads, each by an index
    (`idx_lane_alerts_episode`, covering, and `idx_lane_marks_lane`)."""
    lane = (host, obs.session, obs.name)
    alerts = tx.query_one(
        "SELECT MAX(episode_seq) AS n FROM lane_alerts WHERE host = ? AND session = ? AND name = ?",
        lane,
    )
    marks = tx.query_one(
        "SELECT MAX(episode_seq) AS n FROM lane_marks WHERE host = ? AND session = ? AND name = ?",
        lane,
    )
    used = [row["n"] for row in (alerts, marks) if row is not None and row["n"] is not None]
    if prev is not None:
        used.append(int(prev["episode_seq"]))
    return obs.seq if not used or obs.seq > max(used) else max(used) + 1


def _process_lane(
    tx: Tx, *, actor_id: str, host: str, obs: ObservedLane, mode: str, now: datetime
) -> tuple[str, AlertOut | None]:
    """'accepted' or 'stale', and the alert this observation opened."""
    observed = parse_iso(obs.observed_at)
    if observed > now + timedelta(seconds=FUTURE_SKEW_S):
        return "stale", None
    prev = tx.query_one(
        "SELECT * FROM lane_observations WHERE host = ? AND session = ? AND name = ?",
        (host, obs.session, obs.name),
    )
    cls = CLASS_OF[obs.status]
    same_identity = (
        prev is not None and prev["agent_session"] == obs.agent_session and prev["pane"] == obs.pane
    )
    same_lane = same_identity and prev is not None and prev["status"] != "gone"
    # The lane's watermark (last accepted observedAt; `gone` keeps it): an observation at or below
    # it is refused for every identity, so a replay can neither reorder a lane nor bring a gone or
    # restarted one back. A LOWER `seq` of the same pane and agent session is not refused (CL-623):
    # with a newer observedAt (above) and a newer session sweep (`_advance_sessions`) it is not a
    # replay but herdr's counter starting again (a herdr restart keeps the pane and the resumed
    # agent session), and refusing it locked the lane out until the new counter passed the old one.
    if prev is not None and obs.observed_at <= prev["observed_at"]:
        return "stale", None
    restart = same_lane and prev is not None and obs.seq < int(prev["seq"])
    received = to_iso(now)
    if (
        same_lane
        and prev is not None
        and cls == "unknown"
        and prev["state_class"] != "unknown"
        and not obs.signal_read
        and obs.signal is None
    ):
        # An unreadable `unknown` is no evidence about the episode: it neither confirms a pending
        # signal, nor ends an open alert, nor starts a new episode. Only the lane's watermark and
        # raw state move (and the /compact grace, if the sequence jumped).
        hold_until, hold_reason = prev["hold_until"], prev["hold_reason"]
        if obs.seq_gap > 0 or obs.seq - int(prev["seq"]) > 1 or restart:
            hold_until = to_iso(observed + timedelta(seconds=GRACE_S))
            hold_reason = "compact"
        # CL-623: a restarted counter also starts the confirmation clocks again here (as below)
        since, held_obs, held_sig = prev["status_since"], prev["class_obs"], prev["signal_obs"]
        if restart:
            since, held_obs, held_sig = obs.observed_at, 1, min(int(held_sig), 1)
        tx.execute(
            "UPDATE lane_observations SET status = 'unknown', seq = ?, seq_gap = ?,"
            " observed_at = ?, received_at = ?, hold_until = ?, hold_reason = ?,"
            " status_since = ?, class_obs = ?, signal_obs = ?"
            " WHERE host = ? AND session = ? AND name = ?",
            (
                obs.seq,
                obs.seq_gap,
                obs.observed_at,
                received,
                hold_until,
                hold_reason,
                since,
                held_obs,
                held_sig,
                host,
                obs.session,
                obs.name,
            ),
        )
        return "accepted", None
    # Quiet and unknown are one family for signals: a read that still shows the signal the episode
    # carries is a continuation, so the alert neither ends nor reopens when the lane flips between
    # them (herdr shows `unknown` for a model picker that stays on screen).
    same_signal = (
        prev is not None
        and obs.signal is not None
        and prev["signal_kind"] == obs.signal.kind
        and {prev["state_class"], cls} == {"quiet", "unknown"}
    )
    continuing = same_lane and prev is not None and (prev["state_class"] == cls or same_signal)
    if not continuing:
        if prev is not None and prev["status"] != "gone":
            resolution = (
                "restarted" if not same_lane else ("working" if cls == "working" else "changed")
            )
            _resolve(tx, host, obs.session, obs.name, resolution, received, actor_id)
        episode_seq = _new_episode_seq(tx, host, obs, prev)
        class_obs, status_since = 1, obs.observed_at
        signal = obs.signal
        sig_obs = 1 if signal is not None else 0
        sig_gen = 0
    else:
        assert prev is not None
        episode_seq = int(prev["episode_seq"])
        class_obs = int(prev["class_obs"])
        gap = (observed - parse_iso(prev["observed_at"])).total_seconds()
        if gap >= CONFIRM_GAP_S:
            class_obs += 1
        status_since = str(prev["status_since"])
        signal = obs.signal
        sig_obs = int(prev["signal_obs"])
        sig_gen = int(prev["signal_gen"])
        # Three screen states. A READ that shows the signal: one more sighting of it (a new signal
        # starts at 1). A READ that shows none: clears the pending confirmation. No read at all
        # (the screen was not looked at, or could not be read): neither confirms nor clears.
        if signal is not None:
            if (signal.kind, signal.rule) != (prev["signal_kind"], prev["signal_rule"]):
                sig_obs = 1
                if prev["signal_kind"] is not None and signal.kind != prev["signal_kind"]:
                    # another signal replaces the one the open alerts were about
                    _end_signal_alerts(tx, host, obs.session, obs.name, received, actor_id)
                    sig_gen += 1
            elif gap >= CONFIRM_GAP_S:
                sig_obs += 1
        elif obs.signal_read:
            sig_obs = 0
            if prev["signal_kind"] is not None:
                sig_gen += 1  # the signal may come back: that is a new alert, not the old one
    if restart:
        # A restarted counter says nothing about how long the lane has been in this state: the
        # clocks of the confirmations start again (an idle episode needs its 180 s, a blocked one
        # two sightings), so a lane whose row was frozen for days does not wake anyone on the
        # sweep that unfreezes it. The episode keeps its number: its alerts are already decided.
        status_since, class_obs, sig_obs = obs.observed_at, 1, min(sig_obs, 1)
    sig_kind: str | None
    sig_rule: str | None
    sig_at: str | None
    if signal is not None:
        sig_kind, sig_rule, sig_at = signal.kind, signal.rule, signal.observed_at
    elif obs.signal_read:  # an explicit "nothing on the screen"
        sig_kind, sig_rule, sig_at = None, None, None
        if continuing and prev is not None and prev["signal_kind"] is not None:
            _end_signal_alerts(tx, host, obs.session, obs.name, received, actor_id)
    elif continuing and prev is not None:
        sig_kind, sig_rule, sig_at = (
            prev["signal_kind"],
            prev["signal_rule"],
            prev["signal_observed_at"],
        )
    else:
        sig_kind, sig_rule, sig_at = None, None, None

    if same_lane and prev is not None:
        appeared = str(prev["appeared_at"])
        hold_until, hold_reason = prev["hold_until"], prev["hold_reason"]
    else:
        appeared = obs.observed_at
        hold_until = to_iso(observed + timedelta(seconds=GRACE_S))
        hold_reason = "startup"
    if (
        same_lane
        and prev is not None
        and (
            restart  # the counter jumped: the same short grace as after a /compact
            or (cls == "unknown" and (obs.seq_gap > 0 or obs.seq - int(prev["seq"]) > 1))
        )
    ):
        hold_until = to_iso(observed + timedelta(seconds=GRACE_S))
        hold_reason = "compact"
    jobs = {"state": obs.jobs.state, "count": obs.jobs.count}
    tx.execute(
        "INSERT OR REPLACE INTO lane_observations (host, session, name, pane, agent_session,"
        " status, state_class, episode_seq, class_obs, seq, seq_gap, observed_at, received_at,"
        " status_since, appeared_at, hold_until, hold_reason, jobs_state, jobs_count,"
        " jobs_observed_at, parser_version, gate_waiting, gate_match, signal_kind, signal_rule,"
        " signal_observed_at, signal_obs, signal_gen, context_line)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
        " ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            host,
            obs.session,
            obs.name,
            obs.pane,
            obs.agent_session,
            obs.status,
            cls,
            episode_seq,
            class_obs,
            obs.seq,
            obs.seq_gap,
            obs.observed_at,
            received,
            status_since,
            appeared,
            hold_until,
            hold_reason,
            obs.jobs.state,
            obs.jobs.count,
            obs.jobs.observed_at,
            None,
            int(obs.gate.waiting),
            obs.gate.match,
            sig_kind,
            sig_rule,
            sig_at,
            sig_obs,
            sig_gen,
            one_line(obs.context_line)[:200],
        ),
    )
    needs_login.note(  # CL-329: the login line opens `needs login`; a clean read closes it
        tx,
        obs.name,
        signal_kind=sig_kind,
        signal_rule=sig_rule,
        read=obs.signal_read,
        status=obs.status,
    )
    if (now - observed).total_seconds() > FRESH_S:
        return "accepted", None
    want = _candidate(cls, class_obs, sig_kind, sig_obs)

    def remind() -> AlertOut | None:
        return _blocked_reminder(
            tx,
            actor_id=actor_id,
            host=host,
            obs=obs,
            episode_seq=episode_seq,
            signal_kind=None if want is None else want[1],
            signal_rule=sig_rule,
            status_since=status_since,
            mode=mode,
            prev_hold=(hold_until, hold_reason),
            jobs=jobs,
            now=now,
        )

    if mode == "off":
        # CL-772: `off` judges nothing, except the 10-minute reminder of a confirmed blocked
        # stretch, which is recorded (suppressed, `mode_observe`) and never typed into any pane
        return "accepted", remind() if want is not None and want[0] == "blocked" else None
    if cls == "quiet":
        quiet = _quiet_alert(
            tx,
            actor_id=actor_id,
            host=host,
            obs=obs,
            episode_seq=episode_seq,
            status_since=status_since,
            mode=mode,
            prev_hold=(hold_until, hold_reason),
            jobs=jobs,
            now=now,
        )
        if want is None:
            return "accepted", quiet
    if want is None:
        return "accepted", None
    alert = _open_alert(
        tx,
        actor_id=actor_id,
        host=host,
        obs=obs,
        episode_seq=episode_seq,
        generation=0 if want[0] == "blocked" else sig_gen,
        kind=want[0],
        signal_kind=want[1],
        signal_rule=sig_rule,
        status_since=status_since,
        mode=mode,
        prev_hold=(hold_until, hold_reason),
        jobs=jobs,
        now=now,
    )
    if want[0] == "blocked":
        reminder = remind()
        if reminder is not None:
            return "accepted", reminder
    return "accepted", alert


def is_coordinators_lane(tx: Reader, session: str, name: str) -> bool:
    """CL-772: is this lane the coordinator's own? The coordinator is a role
    (`coordinator.coordinator_id`: the flagged agent, else the crewhub lead). A registered agent's
    lane carries its agent id as its name (`progress.worker_leads`: registered agents are never
    workers), and a lane row may name its agent (`agent_lanes.agent_id`): either one is enough."""
    coordinator = coordinator_id(tx)
    if coordinator is None:
        return False
    if name == coordinator:
        return True
    row = tx.query_one(
        "SELECT 1 FROM agent_lanes WHERE session = ? AND name = ? AND agent_id = ?",
        (session, name, coordinator),
    )
    return row is not None


def reminder_still_due(reader: Reader, alert_id: str) -> bool:
    """CL-772 (outside review round 1): may the coordinator's `lane_blocked` notice about this
    reminder still be typed? Judged again at the claim (`deliveries.claim_notification`, in the
    claim's transaction) and when its line is built: not under the operator's brake, not while
    `lane_wakes` is `off`, not when the lane is now the coordinator's own, and only while the
    lane is still in the blocked stretch the reminder was opened for (same pane, agent session
    and episode, still blocked). A lead-less reminder is a suppressed row that nothing resolves,
    so the lane's own row says whether the stretch is over."""
    if features.lane_wakes_forced_off():
        return False
    if str(features.get_global_feature(reader, features.LANE_WAKES).value) == "off":
        return False
    alert = reader.query_one(
        "SELECT host, session, name, pane, agent_session, episode_seq FROM lane_alerts"
        " WHERE id = ? AND kind = 'blocked_reminder'",
        (alert_id,),
    )
    if alert is None or is_coordinators_lane(reader, str(alert["session"]), str(alert["name"])):
        return False
    lane = reader.query_one(
        "SELECT pane, agent_session, episode_seq, state_class FROM lane_observations"
        " WHERE host = ? AND session = ? AND name = ?",
        (alert["host"], alert["session"], alert["name"]),
    )
    return (
        lane is not None
        and lane["state_class"] == "blocked"
        and lane["pane"] == alert["pane"]
        and lane["agent_session"] == alert["agent_session"]
        and int(lane["episode_seq"]) == int(alert["episode_seq"])
    )


def _blocked_reminder(
    tx: Tx,
    *,
    actor_id: str,
    host: str,
    obs: ObservedLane,
    episode_seq: int,
    signal_kind: str | None,
    signal_rule: str | None,
    status_since: str,
    mode: str,
    prev_hold: tuple[str | None, str | None],
    jobs: Mapping[str, object],
    now: datetime,
) -> AlertOut | None:
    """CL-772: a confirmed blocked stretch still blocked `REMINDER_S` after its STORED
    `status_since` (a restart of the counter starts it again) opens one `blocked_reminder`, at
    generation 0: one per stretch (the alert key holds the episode). It is judged like every alert:
    mode `nudge` wakes the lane's lead (the caps hold; the per-lane cap lets it pass once), mode
    `observe` AND `off` record it suppressed (`mode_observe`): unlike every other kind it is judged
    in every mode (the coordinator, CL-772). A lane with no lead above it (a lead, the crewhub lead,
    the coordinator) has nobody to wake: it gets ONE notice to the coordinator instead, in mode
    `observe` and `nudge` (never in `off`: nothing is typed then), unless the lane IS the
    coordinator's (a notice typed into a blocked pane cannot land). The operator's brake
    (`CHL_LANE_WAKES_FORCE_OFF`) stops it whole: no row, no notice. Only ids and a closed category:
    never screen text."""
    if features.lane_wakes_forced_off():
        return None
    observed = parse_iso(obs.observed_at)
    if (observed - parse_iso(status_since)).total_seconds() < REMINDER_S:
        return None
    alert = _open_alert(
        tx,
        actor_id=actor_id,
        host=host,
        obs=obs,
        episode_seq=episode_seq,
        generation=0,
        kind="blocked_reminder",
        signal_kind=signal_kind,
        signal_rule=signal_rule,
        status_since=status_since,
        mode=mode,
        prev_hold=prev_hold,
        jobs=jobs,
        now=now,
    )
    if alert is None:
        return None
    row = tx.query_one("SELECT lead_id FROM lane_alerts WHERE id = ?", (alert.id,))
    if (
        mode != "off"
        and row is not None
        and row["lead_id"] is None
        and not is_coordinators_lane(tx, obs.session, obs.name)
    ):
        notify_coordinator(
            tx,
            code=LANE_BLOCKED_CODE,
            dedupe_key=f"lv:{alert.id}:{LANE_BLOCKED_CODE}",
            subject=alert.id,
        )
    return alert


def _audit_word(value: str) -> str:
    """What the audit entry says of an identifier. The audit refuses a string that looks like a key
    (a session name can: its alphabet allows underscores) and the refusal rolls back the whole
    ingestion of the batch. The identifier stays whole in the lane, the protocol and the spool; the
    evidence says only that it was key-shaped."""
    return KEY_SHAPED if key_like(value) else value


_NO_WORKING_SAID: list[
    bool
] = []  # CL-768: the "no computer of its own" line, once per server process


def _reporting_host(tx: Tx, host: str) -> str | None:
    """CL-768 (one device; it replaces CL-714's label match): the id of THIS install's working host,
    the one host whose own key vouches lanes (`agent_lanes.host_id`), or None. THE INVARIANT stays:
    a lane is cleared only when its `host_id` is that one host; a lane with another host or none is
    never cleared. With no working host, ONE server log line says the clean-up is off (once per
    process)."""
    found = working_host(tx)
    if found is None and not _NO_WORKING_SAID:
        _NO_WORKING_SAID.append(True)
        log.warning(
            "lane watch %s: the clean-up of dead panes is OFF: this install has no computer of its"
            " own that can work (no local host with a live key)",
            _audit_word(host),
        )
    return found


def _clear_gone_pane(
    tx: Tx, host_id: str | None, session: str, name: str, pane: str, actor_id: str
) -> None:
    """CL-580: the host's successful, full listing of an `ok` session no longer has the lane, so
    the pane the host last saw for it is gone (herdr never reuses a closed pane id): the lane row
    stops naming it, in ONE audited write. Only the pane the host itself saw: a lane that was
    started again into another pane (the start road wrote that one) keeps it. A failed session, a
    partial batch and an omission never get here (`_mark_gone` skips them). And only the lane of
    THIS host: `host_id` is the one registered computer the reporting watcher stands for
    (`_reporting_host`, CL-768), so a lane whose `host_id` is another computer, or none, is never
    cleared by it; with no such computer (None) nothing is cleared."""
    if host_id is None:
        return
    lane = tx.query_one(
        "SELECT l.id, l.agent_id FROM agent_lanes l"
        " WHERE l.session = ? AND l.name = ? AND l.pane = ? AND l.host_id = ?",
        (session, name, pane, host_id),
    )
    if lane is None:
        return
    tx.execute(
        "UPDATE agent_lanes SET pane = NULL, revision = revision + 1 WHERE id = ?", (lane["id"],)
    )
    audit.record(
        tx,
        actor_id=actor_id,
        action="lanes.pane_gone",
        target_id=str(lane["id"]),
        evidence={
            "session": _audit_word(session),
            "name": _audit_word(name),
            "pane": _audit_word(pane),
        },
        outcome="cleared",
    )
    if lane["agent_id"] is not None:
        delegations.emit(
            tx, "agent.updated", actor_id=actor_id, payload={"agentId": str(lane["agent_id"])}
        )


def _mark_gone(
    tx: Tx, host: str, batch: LaneObservations, now: str, sessions: set[str], actor_id: str
) -> int:
    """A lane missing from an `ok` session of a `full` batch is gone; a failed session keeps its
    lanes (omission never means gone). Only the sessions whose sweep this batch advanced
    (`sessions`): an older full batch marks nothing. `gone` moves the lane's watermark to the
    sweep, so an observation from before it cannot bring the lane back."""
    present = {(lane.session, lane.name) for lane in batch.lanes}
    host_id = _reporting_host(tx, host)  # CL-714: once per batch
    marked = 0
    for session in batch.sessions:
        if not session.ok or session.session not in sessions:
            continue
        for row in tx.query(
            "SELECT name, pane FROM lane_observations WHERE host = ? AND session = ?"
            " AND status != 'gone'",
            (host, session.session),
        ):
            if (session.session, str(row["name"])) in present:
                continue
            gone = tx.execute(
                "UPDATE lane_observations SET status = 'gone', state_class = 'gone',"
                " received_at = ?, status_since = ?, observed_at = MAX(observed_at, ?)"
                " WHERE host = ? AND session = ? AND name = ? AND observed_at < ?",
                (now, now, batch.sweep_at, host, session.session, row["name"], batch.sweep_at),
            )
            if gone.rowcount == 1:  # not when the lane was seen after this sweep started
                _resolve(tx, host, session.session, str(row["name"]), "gone", now, actor_id)
                _clear_gone_pane(
                    tx, host_id, session.session, str(row["name"]), str(row["pane"]), actor_id
                )
                marked += 1
        # CL-580 follow-up: a lane that went gone BEFORE the pane was cleared on the transition (an
        # earlier release) is never selected above again: every successful full listing also
        # clears the pane of a lane whose observation is already `gone` with that very pane (and
        # that this batch does not show). Idempotent: a cleared row no longer matches.
        for row in tx.query(
            "SELECT name, pane FROM lane_observations WHERE host = ? AND session = ?"
            " AND status = 'gone' AND observed_at < ?",
            (host, session.session, batch.sweep_at),
        ):
            if (session.session, str(row["name"])) not in present:
                _clear_gone_pane(
                    tx, host_id, session.session, str(row["name"]), str(row["pane"]), actor_id
                )
    return marked


def _store_health(
    tx: Tx,
    host: str,
    batch: LaneObservations,
    stale: int,
    now: str,
    current: set[str],
    moment: datetime,
) -> int:
    """Store the batch's health; returns how many sessions changed between covered and not."""
    # Every coverage entry carries the server time its sweep was accepted (`at`, never later than
    # the sweep itself): the held transport asks per SESSION whether the watcher still covers a
    # lead's own session, so a batch of another session or a replayed one refreshes nothing.
    sweep = min(parse_iso(batch.sweep_at), moment)
    at = to_iso(sweep)
    entries = {
        s.session: {"name": s.session, "ok": s.ok, "error": s.error, "lanes": s.lanes, "at": at}
        for s in batch.sessions
        if s.session in current
    }
    row = tx.query_one(
        "SELECT last_sweep_at, sessions FROM lane_watch_health WHERE host = ?", (host,)
    )
    changed = _coverage_changes(row, entries)
    future = parse_iso(batch.sweep_at) > moment + timedelta(seconds=FUTURE_SKEW_S)
    # The watcher freezes the count of the rows it compacted INTO a batch, so each batch tells its
    # own count once: counted when its sweep time is newer than the last one counted. That is a
    # watermark of its own, not the host's: a heartbeat (a lane-less batch the watcher sends while
    # its spool is full) moves the host's sweep time past the batches still in the spool, and their
    # counts must not be lost with their staleness. A replay has the same sweep time: counted once.
    stats = _stats_entry(row, batch, at, counted=not future)
    if future or (row is not None and batch.sweep_at <= row["last_sweep_at"]):
        # at or below the newest accepted sweep: nothing moves back and it is no host heartbeat; a
        # session of it that was still current only updates its own coverage entry
        merged = _merge_sessions(row, {**entries, "_stats": stats})
        tx.execute(
            "UPDATE lane_watch_health SET stale_rejected = stale_rejected + ?, sessions = ?"
            " WHERE host = ?",
            (stale, json.dumps(merged), host),
        )
        return changed
    # coverage is kept PER SESSION: this batch's entries replace theirs, every other session's
    # entry stays (a batch that lists only B must not wipe A's coverage)
    merged = _merge_sessions(row, {**entries, "_stats": stats})
    tx.execute(
        "INSERT INTO lane_watch_health (host, last_sweep_at, received_at, sweep_ms, sessions,"
        " skipped_reads, spool_rows, overflow, stale_rejected) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(host) DO UPDATE SET last_sweep_at = excluded.last_sweep_at,"
        " received_at = excluded.received_at, sweep_ms = excluded.sweep_ms,"
        " sessions = excluded.sessions, skipped_reads = excluded.skipped_reads,"
        " spool_rows = excluded.spool_rows, overflow = excluded.overflow,"
        " stale_rejected = lane_watch_health.stale_rejected + excluded.stale_rejected",
        (
            host,
            batch.sweep_at,
            now,
            batch.sweep_ms,
            json.dumps(merged),
            batch.skipped_reads,
            batch.spool_rows,
            int(batch.overflow),
            stale,
        ),
    )
    return changed


def _stats_entry(
    row: sqlite3.Row | None, batch: LaneObservations, at: str, *, counted: bool
) -> dict[str, object]:
    """The `_stats` entry of the health JSON: the compacted rows told so far and the sweep time of
    the newest batch whose count was added (`countedAt`). The total is a LOWER BOUND, not an exact
    count: a crash between the spool's rewrite and its write, or a count batch that arrives older
    than a newer one already counted, may undercount it. The exact figure is the watcher's journal
    line per compaction (durable, one line each); this number only shows the order of magnitude."""
    total, counted_at, gate, gate_at = 0, "", None, ""
    if row is not None:
        try:
            for entry in json.loads(str(row["sessions"])):
                if isinstance(entry, dict) and entry.get("name") == "_stats":
                    value, mark = entry.get("compactedRows"), entry.get("countedAt")
                    total = value if isinstance(value, int) else 0
                    counted_at = mark if isinstance(mark, str) else ""
                    gate = entry.get("gate") if entry.get("gate") in ("ok", "missing") else None
                    gate_at = entry["gateAt"] if isinstance(entry.get("gateAt"), str) else ""
        except (TypeError, ValueError):
            pass
    if counted and batch.compacted_rows and batch.sweep_at > counted_at:  # only a count moves it
        total += batch.compacted_rows
        counted_at = batch.sweep_at
    # the gate state has its OWN watermark (`gateAt`, the sweep time of the batch that told
    # it): only a NEWER sweep may overwrite it, so a stale or replayed batch cannot turn `ok`
    # into `missing` or back; a batch that does not say keeps what was known
    if counted and batch.gate_status is not None and batch.sweep_at > gate_at:
        gate, gate_at = batch.gate_status, batch.sweep_at
    return {
        "name": "_stats",
        "compactedRows": total,
        "countedAt": counted_at,
        "gate": gate,
        "gateAt": gate_at,
        "at": at,
    }


def _coverage_changes(row: sqlite3.Row | None, entries: Mapping[str, Mapping[str, object]]) -> int:
    """How many of these sessions went from covered to failed or back (`session down` / up)."""
    before: dict[str, object] = {}
    if row is not None:
        try:
            loaded = json.loads(str(row["sessions"]))
        except ValueError:
            loaded = []
        before = {
            str(e["name"]): e.get("ok")
            for e in loaded
            if isinstance(loaded, list) and isinstance(e, dict) and "name" in e
        }
    return sum(1 for name, e in entries.items() if name != "_stats" and before.get(name) != e["ok"])


def _merge_sessions(
    row: sqlite3.Row | None, entries: Mapping[str, Mapping[str, object]]
) -> list[object]:
    """The stored coverage, the entries of the sessions this batch advanced replacing theirs. An
    entry without a time, or an hour old, is dropped (a session that was closed leaves no coverage
    behind, and the list cannot grow without end)."""
    stored: list[object] = []
    if row is not None:
        try:
            loaded = json.loads(str(row["sessions"]))
            stored = loaded if isinstance(loaded, list) else []
        except ValueError:
            stored = []
    cutoff = to_iso(utcnow() - timedelta(hours=1))
    kept = [
        e
        for e in stored
        if isinstance(e, dict)
        and e.get("name") not in entries
        and (e.get("name") == "_stats" or (isinstance(e.get("at"), str) and e["at"] >= cutoff))
    ]
    return [*kept, *entries.values()]


def _advance_sessions(tx: Tx, batch: LaneObservations, now: datetime) -> set[str]:
    """The watermark of each (host, session): the newest accepted `sweepAt`. The sessions of this
    batch whose sweep is newer than it (now advanced); an equal or older sweep is refused as a
    whole: its lanes, its gone marking and its health."""
    current: set[str] = set()
    if parse_iso(batch.sweep_at) > now + timedelta(seconds=FUTURE_SKEW_S):
        return current  # a sweep from the future would lock the session out until then
    for session in batch.sessions:
        row = tx.query_one(
            "SELECT sweep_at FROM lane_watch_sessions WHERE host = ? AND session = ?",
            (batch.host, session.session),
        )
        if row is not None and batch.sweep_at <= row["sweep_at"]:
            continue
        tx.execute(
            "INSERT INTO lane_watch_sessions (host, session, sweep_at) VALUES (?, ?, ?)"
            " ON CONFLICT(host, session) DO UPDATE SET sweep_at = excluded.sweep_at",
            (batch.host, session.session, batch.sweep_at),
        )
        current.add(session.session)
    return current


UPDATED_EVERY_S = 5.0
_last_updated: dict[str, float] = {}


def _emit_updated(tx: Tx, actor_id: str, host: str, changed: int) -> None:
    """`lane-watch.updated`: a hint that the lane state of `host` moved; one per 5 s per host."""
    now = time.monotonic()
    last = _last_updated.get(host)
    if last is not None and now - last < UPDATED_EVERY_S:
        return
    _last_updated[host] = now
    tx.emit("lane-watch.updated", actor_id=actor_id, payload={"host": host, "changed": changed})


def unwatched_sessions(reader: Reader, batch: LaneObservations) -> tuple[list[str] | None, int]:
    """CL-735: the session NAMES the server knows that the batch does not name
    (`LaneObservationsResult.unwatched_sessions`), and the count beyond the cap. Known: the
    session of every enabled, not external lead or router (a probe's session is only a
    placeholder for the NOT NULL column: it is a timer, not a herdr lane) and the session of
    every project that is not archived. A stored name that fails the session name's rule is left
    out (it cannot be a herdr session postman delivers to). (None, 0) for a batch that names no
    session."""
    watched = {s.session for s in batch.sessions}
    if not watched:
        return None, 0
    rows = reader.query(
        "SELECT herdr_session AS name FROM agents"
        " WHERE role IN ('lead', 'router') AND disabled = 0 AND external = 0"
        " UNION SELECT herdr_session FROM projects"
        " WHERE herdr_session IS NOT NULL AND archived_at IS NULL"
    )
    names = sorted(
        {
            str(r["name"])
            for r in rows
            if isinstance(r["name"], str) and SESSION_NAME_RE.fullmatch(r["name"])
        }
        - watched
    )
    return names[:UNWATCHED_MAX], max(0, len(names) - UNWATCHED_MAX)


def ingest(
    db: Database,
    bus: Bus | None,
    principal_id: str,
    batch: LaneObservations,
    *,
    owner_user_id: str,
    now: datetime | None = None,
) -> LaneObservationsResult:
    """One batch from the probe, in one transaction (a batch is all or nothing)."""
    moment = now or utcnow()
    accepted = stale = 0
    alerts: list[AlertOut] = []
    # CL-735 (outside review round 1, P2): read BEFORE the write transaction, so its cost never
    # holds the write lock (measured in memory: 1.2 ms with 1,000 agents and 1,000 projects,
    # 0.005 ms today). The answer is the same; an agent or project changed in between is named at
    # the next PUT (3 s).
    unwatched, more = unwatched_sessions(db, batch)
    with write_tx(db, bus) as tx:
        _bind_host(tx, principal_id, batch.host)
        mode = features.global_feature_mode(tx, features.LANE_WAKES, owner_user_id=owner_user_id)
        current = _advance_sessions(tx, batch, moment)
        for lane in sorted(batch.lanes, key=lambda item: (item.observed_at, item.seq)):
            if lane.session not in current:  # a sweep at or below the session's watermark
                stale += 1
                continue
            verdict, alert = _process_lane(
                tx, actor_id=principal_id, host=batch.host, obs=lane, mode=mode, now=moment
            )
            if verdict == "accepted":
                accepted += 1
            else:
                stale += 1
            if alert is not None:
                alerts.append(alert)
        if mode == "nudge":
            _held_summary(tx, principal_id, moment)
        gone = 0
        if batch.full:
            gone = _mark_gone(tx, batch.host, batch, to_iso(moment), current, principal_id)
        coverage = _store_health(tx, batch.host, batch, stale, to_iso(moment), current, moment)
        # The hint says "refetch the lane state": an accepted observation, a lane that went, or a
        # session that went down or came back all change what the state says.
        if (accepted or gone or coverage) and mode != "off":
            _emit_updated(tx, principal_id, batch.host, accepted + gone + coverage)
    return LaneObservationsResult(
        accepted=accepted,
        stale=stale,
        alerts=alerts,
        unwatched_sessions=unwatched,
        unwatched_more=more,
    )
