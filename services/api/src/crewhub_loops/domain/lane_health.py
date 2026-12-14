"""Lane-watch health (CL-82 K2c; PLAN-crewhub-loops-wake §4.4): is the watcher alive, who is told.

The state is read from `lane_watch_health` (one row per watcher host, written by the ingest). It
is `stale` when the newest accepted batch is more than 60 s old by the server's clock, `overflow`
when the watcher says its spool is full, `off` while `lane_wakes` is off or nothing was ever
received, else `ok`.

`check(db, now)` is the notifier. It does not depend on the watchdog thread (which does not run in
mode `off`): the health route and the notification drain call it on every read. It writes ONE
notification to the coordinator per outage (`lane_watch_silent`) and ONE on recovery
(`lane_watch_back`), each guarded by a conditional UPDATE of `notified_at` in the same transaction
as the insert, so two concurrent reads can never make two notices. Losing the watcher never resolves
an alert and never marks a lane recovered: this module touches no alert and no observation.
"""

import json
import logging
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import capacity, features
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.deliveries import notify_coordinator
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import parse_iso, to_iso, utcnow

log = logging.getLogger(__name__)

STALE_S = 60
LIMIT_EXCEEDED = "agent_limit_exceeded"
LIMIT_META = "agent_limit_excess"  # the open episodes per scope, JSON in `meta`
LIMIT_CLEAR_S = 600  # within the limit this long, continuously, before a new excess is told again
SILENT = "lane_watch_silent"
BACK = "lane_watch_back"
HOST_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,62}$")
STATS = "_stats"  # the pseudo-entry of the coverage list that holds the watcher's own counters


def entries(row: sqlite3.Row) -> list[dict[str, Any]]:
    try:
        loaded = json.loads(str(row["sessions"]))
    except ValueError:
        return []
    return [e for e in loaded if isinstance(e, dict)] if isinstance(loaded, list) else []


def snapshot(reader: Reader, now: datetime, *, mode: str) -> dict[str, Any]:
    """`checks.laneWatch`: `{state, ageS, sweepMs, sessionsCovered, sessionsFailed, skippedReads,
    spoolRows, compactedRows}` of the host heard from most recently. `compactedRows` is a lower
    bound: a crash or out-of-order delivery may undercount; the exact count is in the watcher's
    journal."""
    row = reader.query_one("SELECT * FROM lane_watch_health ORDER BY received_at DESC LIMIT 1")
    if row is None or mode == "off":
        return _out("off", None, None, 0, 0, 0, 0, 0)
    age = max(0, int((now - parse_iso(str(row["received_at"]))).total_seconds()))
    listed = entries(row)
    sessions = [e for e in listed if e.get("name") != STATS]
    stats = next((e for e in listed if e.get("name") == STATS), {})
    state = "stale" if age > STALE_S else ("overflow" if row["overflow"] else "ok")
    compacted = stats.get("compactedRows")
    gate = stats.get("gate")
    return _out(
        state,
        age,
        int(row["sweep_ms"]),
        sum(1 for e in sessions if e.get("ok") is True),
        sum(1 for e in sessions if e.get("ok") is False),
        int(row["skipped_reads"]),
        int(row["spool_rows"]),
        compacted if isinstance(compacted, int) else 0,
        gate if gate in ("ok", "missing") else "unknown",
    )


def _out(
    state: str,
    age: int | None,
    sweep_ms: int | None,
    covered: int,
    failed: int,
    skipped: int,
    spool: int,
    compacted: int,
    gate: str = "unknown",
) -> dict[str, Any]:
    return {
        "state": state,
        "ageS": age,
        "sweepMs": sweep_ms,
        "sessionsCovered": covered,
        "sessionsFailed": failed,
        "skippedReads": skipped,
        "spoolRows": spool,
        "compactedRows": compacted,
        "gate": gate,
    }


def limit_advisory(db: Database, now: datetime | None = None) -> None:
    """CL-88: tell the coordinator ONCE per episode that the lane watcher sees more agents running
    than a limit allows (a start made outside crewhub; nothing is stopped). An episode is a scope
    (`total` or a project key) going over its limit; it ends only after the scope has been within
    the limit CONTINUOUSLY for LIMIT_CLEAR_S (10 min), so a lane that flaps over and under tells
    once. The state per scope (`since`: when it was last seen within the limit, or null while over)
    is kept in `meta`; a read that changes nothing writes nothing."""
    moment = to_iso(now or utcnow())
    over = capacity.exceeded(db)
    state = _told(db.query_one("SELECT value FROM meta WHERE key = ?", (LIMIT_META,)))
    if _advance(state, over, moment)[0] == state:
        return
    with write_tx(db) as tx:
        state = _told(tx.query_one("SELECT value FROM meta WHERE key = ?", (LIMIT_META,)))
        over = capacity.exceeded(tx)
        updated, new = _advance(state, over, moment)
        for scope in new:
            running, limit = over[scope]
            notify_coordinator(
                tx,
                code=LIMIT_EXCEEDED,
                dedupe_key=f"al:{scope}:{secrets.token_hex(6)}",  # `meta` guards the episode
                subject=f"{scope}:{running}/{limit}",
            )
        tx.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (LIMIT_META, json.dumps(updated, sort_keys=True), moment),
        )


def _advance(
    state: dict[str, str | None], over: dict[str, tuple[int, int]], moment: str
) -> tuple[dict[str, str | None], list[str]]:
    """The episodes after one look: `scope -> None` while over, `scope -> since` while within the
    limit but not yet for LIMIT_CLEAR_S. The second item is the scopes that start an episode now."""
    out: dict[str, str | None] = {}
    for scope, since in state.items():
        if scope in over:
            out[scope] = None  # over again: the same episode, nothing new to say
        elif since is None:
            out[scope] = moment  # just came back within the limit
        elif parse_iso(moment) - parse_iso(since) < timedelta(seconds=LIMIT_CLEAR_S):
            out[scope] = since
        # else: within the limit for long enough, the episode is over
    new = sorted(scope for scope in over if scope not in state)
    for scope in new:
        out[scope] = None
    return out, new


def _told(row: sqlite3.Row | None) -> dict[str, str | None]:
    try:
        value = json.loads(str(row["value"])) if row is not None else {}
    except ValueError:
        return {}
    if isinstance(value, list):  # the first shape: the scopes over their limit
        return {v: None for v in value if isinstance(v, str)}
    if not isinstance(value, dict):
        return {}
    return {
        k: v for k, v in value.items() if isinstance(k, str) and (v is None or isinstance(v, str))
    }


def check(db: Database, now: datetime, *, owner_user_id: str) -> None:
    """The notifier: one notice per outage, one on recovery, per watcher host. A plain read decides
    whether anything is to be done; only then a write transaction opens (the health route runs this
    on every call, and a read never waits for a writer)."""
    try:
        limit_advisory(db)  # CL-88: a failure here never fails the health read
    except Exception:  # noqa: BLE001
        log.warning("agent limit advisory failed", exc_info=True)
    if features.global_feature_mode(db, features.LANE_WAKES, owner_user_id=owner_user_id) == "off":
        return
    stale_before = to_iso(now - timedelta(seconds=STALE_S))
    if not any(
        (str(r["received_at"]) < stale_before) == (r["notified_at"] is None)
        for r in db.query("SELECT received_at, notified_at FROM lane_watch_health")
    ):
        return
    with write_tx(db) as tx:
        for row in tx.query("SELECT host, received_at, notified_at FROM lane_watch_health"):
            host, received = str(row["host"]), str(row["received_at"])
            if not HOST_RE.fullmatch(host):
                continue
            if received < stale_before:  # silent for more than 60 s
                won = tx.execute(
                    "UPDATE lane_watch_health SET notified_at = ? WHERE host = ?"
                    " AND notified_at IS NULL AND received_at < ?",
                    (to_iso(now), host, stale_before),
                )
                if won.rowcount == 1 and not _notice(tx, SILENT, host, received):
                    # no notice could be written (the coordinator is no principal): the outage stays
                    # open
                    tx.execute(
                        "UPDATE lane_watch_health SET notified_at = NULL WHERE host = ?", (host,)
                    )
            elif row["notified_at"] is not None:  # heard from again after a notice
                won = tx.execute(
                    "UPDATE lane_watch_health SET notified_at = NULL WHERE host = ?"
                    " AND notified_at IS NOT NULL AND received_at >= ?",
                    (host, stale_before),
                )
                if won.rowcount == 1 and not _notice(tx, BACK, host, received):
                    tx.execute(
                        "UPDATE lane_watch_health SET notified_at = ? WHERE host = ?",
                        (to_iso(now), host),
                    )


def _notice(tx: Any, code: str, host: str, received: str) -> bool:
    kind = "silent" if code == SILENT else "back"
    return (
        notify_coordinator(
            tx,
            code=code,
            dedupe_key=f"lw:{kind}:{host}:{received}",
            subject=host,
        )
        is not None
    )
