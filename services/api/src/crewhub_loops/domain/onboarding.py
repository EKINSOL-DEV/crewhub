"""The onboarding state (CL-43 O5a, PLAN-onboarding §2.2): six steps, each `pending`, `done` or
`skipped`.

A step is `done` only while the facts say so: every step has one pure reader (`FACTS`) that
answers with the CODES of what is
missing, or nothing. A reader reads, never writes, and never returns host data (no path, no
version, no name): only fixed codes.
A step whose fact source does not exist yet answers `not_available` (fail closed), so `done` is
refused and `skipped` stays
possible; the ticket that builds the source swaps its reader in. `done` is checked inside the
write transaction, against the
rows that transaction sees.

The API writes `updated_by` with the admin, one event per request (`onboarding.updated`, hidden
from the activity feed, for human admins only: no operator, no
agent), and `meta.onboarding_completed_at` when a write leaves no step pending. `restart`
and `dismiss` touch only
`onboarding_steps` and the two meta keys.
"""

import json
import re
import sqlite3
from collections.abc import Callable
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, tutorial
from crewhub_loops.domain.agent_access import is_owner
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.features import require_owner_ready
from crewhub_loops.domain.tx import DISPATCH_KEY, Tx, write_tx
from crewhub_loops.timeutil import now_iso, parse_iso, utcnow

STEPS = ("tools", "lead", "tailscale", "project", "tutorial", "inbox")
COMPLETED = "onboarding_completed_at"
DISMISSED = "onboarding_dismissed_at"
NOT_AVAILABLE = ["not_available"]
DATA_MAX = 2048
_DATA_KEY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_DATA_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")  # an id, never text


# -- the facts: pure reads, codes only
# -------------------------------------------------------------------------------------------


def _tools(reader: Reader) -> list[str]:
    """herdr installed on a host AND, on that same host, a tool with credentials present
    (`configured`), by the host's latest report."""
    reports = reader.query(  # CL-768: THIS install's computer only
        "SELECT r.host_id, r.herdr_installed FROM host_reports r"
        " JOIN hosts h ON h.id = r.host_id WHERE h.disabled = 0 AND h.is_local = 1"
    )
    if not reports:
        return ["no_report"]
    with_herdr = [str(r["host_id"]) for r in reports if r["herdr_installed"] == 1]
    if not with_herdr:
        return ["herdr_missing"]
    for host_id in with_herdr:
        configured = reader.query_one(
            "SELECT 1 FROM host_tools WHERE host_id = ? AND installed = 1 AND auth = 'configured'"
            " LIMIT 1",
            (host_id,),
        )
        if configured:
            return []
    return ["no_configured_tool"]


UNITS_CONFIRMED = (
    "lead_units_confirmed"  # the owner said the two units run by hand (a user manager was missing)
)
SNAPSHOT_FRESH_S = 180


def _lead_started(reader: Reader, agent_id: str) -> str | None:
    """None when the agent's own `crewhub me` has reached the API with its AGENT-scope key (the
    server sets the key's last use): that is the one proof of a start (CL-233). The lead's admin key
    (the owner's own CLI calls) never counts (CL-263). Else why not."""
    if reader.query_one(
        "SELECT 1 FROM agent_keys WHERE agent_id = ? AND scope = 'agent' AND revoked_at IS NULL"
        " AND last_used_at IS NOT NULL LIMIT 1",
        (agent_id,),
    ):
        return None
    return "lead_not_started"


def _in_fresh_snapshot(reader: Reader, agent_id: str) -> bool:
    """The team probe reported the lane (by the agent's name) within the last three minutes."""
    row = reader.query_one("SELECT received_at, payload FROM team_snapshot WHERE id = 1")
    if row is None or row["received_at"] is None:
        return False
    if (utcnow() - parse_iso(str(row["received_at"]))).total_seconds() > SNAPSHOT_FRESH_S:
        return False
    try:
        sessions = json.loads(str(row["payload"])).get("sessions", [])
    except ValueError:
        return False
    return any(a.get("name") == agent_id for s in sessions for a in s.get("agents", []))


def _probe_ever_reported(reader: Reader) -> bool:
    """The team probe has reported at least once (CL-263). A machine that never ran one (a Mac
    install has none) cannot be asked for its snapshot."""
    row = reader.query_one("SELECT received_at FROM team_snapshot WHERE id = 1")
    return row is not None and row["received_at"] is not None


def lead_missing(reader: Reader, *, units_confirmed: bool | None = None) -> list[str]:
    """The lead step's facts: the Inbox's lead is an enabled agent with a live key that its own
    `crewhub me` has used, the lane in a FRESH team snapshot (unless the owner confirmed
    that the two units run by hand, or no team probe has ever reported: CL-263), and dispatch open.
    Codes only. (O6c replaced O5a's reader.)"""
    missing: list[str] = []
    inbox = reader.query_one(
        "SELECT lead_id FROM projects WHERE slug = 'inbox' AND archived_at IS NULL"
    )
    if inbox is None:
        missing.append("no_inbox_lead")
    else:
        lead = str(inbox["lead_id"])
        if not reader.query_one(
            "SELECT 1 FROM agent_keys k JOIN agents a ON a.principal_id = k.agent_id"
            " WHERE k.agent_id = ? AND k.scope = 'agent' AND k.revoked_at IS NULL"
            " AND a.disabled = 0 LIMIT 1",
            (lead,),
        ):
            missing.append("no_lead_key")
        problem = _lead_started(reader, lead)
        if problem is not None:
            missing.append(problem)
        elif units_confirmed is None:
            units_confirmed = _meta(reader, UNITS_CONFIRMED) == "1"
        if (
            problem is None
            and not units_confirmed
            and _probe_ever_reported(reader)
            and not _in_fresh_snapshot(reader, lead)
        ):
            missing.append("no_snapshot")
    flag = reader.query_one("SELECT value FROM meta WHERE key = ?", (DISPATCH_KEY,))
    if flag is not None and str(flag["value"]) == "0":
        missing.append("dispatch_gated")
    return missing


def _lead(reader: Reader) -> list[str]:
    return lead_missing(reader)


def _tailscale(reader: Reader) -> list[str]:
    """Read: a host's latest report carries the Tailscale facts (installed or not; a failed lookup
    is not a reading)."""
    row = reader.query_one(
        "SELECT 1 FROM host_reports r JOIN hosts h ON h.id = r.host_id"
        " WHERE h.disabled = 0 AND h.is_local = 1 AND r.tailscale_installed IS NOT NULL LIMIT 1"
    )
    return [] if row else ["not_read"]


def _project(reader: Reader) -> list[str]:
    """An active project that is not the Inbox."""
    row = reader.query_one(
        "SELECT 1 FROM projects WHERE slug <> 'inbox' AND archived_at IS NULL"
        " AND tutorial_run_id IS NULL LIMIT 1"
    )
    return [] if row else ["no_project"]


def _tutorial(reader: Reader) -> list[str]:
    """A tutorial run was finished (O8a); a removed run still counts."""
    return tutorial.fact(reader)


def _inbox(_reader: Reader) -> list[str]:
    return []  # "Finish" is the act: there is no fact to contradict


FACTS: dict[str, Callable[[Reader], list[str]]] = {
    "tools": _tools,
    "lead": _lead,
    "tailscale": _tailscale,
    "project": _project,
    "tutorial": _tutorial,
    "inbox": _inbox,
}


# -- the state -----------------------------------------------------------------------------------
# ----------------------------------


def _meta(reader: Reader, key: str) -> str | None:
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (key,))
    return None if row is None else str(row["value"])


def _data(row: sqlite3.Row) -> dict[str, str]:
    """The ids a step refers to (`set_step_data`); damaged data reads as nothing."""
    try:
        found = json.loads(row["data"]) if row["data"] else {}
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _step_out(reader: Reader, row: sqlite3.Row) -> dict[str, Any]:
    missing = FACTS[str(row["step"])](reader)
    return {
        "data": _data(row),
        "step": row["step"],
        "state": row["state"],
        "facts": {"ready": not missing, "missing": missing},
        "updated_at": row["updated_at"],
        "updated_by": row["updated_by"],
    }


def view(reader: Reader) -> dict[str, Any]:
    """`GET /api/onboarding`: the steps in wizard order with their live facts, and the two
    timestamps. Reads only."""
    rows = {str(r["step"]): r for r in reader.query("SELECT * FROM onboarding_steps")}
    return {
        "steps": [_step_out(reader, rows[s]) for s in STEPS if s in rows],
        "completed_at": _meta(reader, COMPLETED),
        "dismissed_at": _meta(reader, DISMISSED),
    }


def _put_meta(tx: Tx, key: str, value: str) -> None:
    """One `meta` row: the value, and WHEN it was written in `updated_at` (CL-648: it used to write
    the value there too, so a value of `"1"` left `updated_at = '1'`)."""
    tx.execute(
        "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, value, now_iso()),
    )


def _settle_completion(tx: Tx, now: str) -> None:
    """Completed when no step is pending; written once, cleared when a step is pending again."""
    pending = tx.query_one("SELECT 1 FROM onboarding_steps WHERE state = 'pending' LIMIT 1")
    if pending is not None:
        tx.execute("DELETE FROM meta WHERE key = ?", (COMPLETED,))
    elif _meta(tx, COMPLETED) is None:
        _put_meta(tx, COMPLETED, now)


def set_step(
    db: Database, bus: Bus | None, step: str, state: str, *, actor_id: str
) -> dict[str, Any]:
    """Move one step. `skipped` and `pending` are always allowed; `done` only while the facts say
    ready, on EVERY request (also for a step that is `done` already): else 409
    `step_not_ready {missing}` and nothing is written. Setting the state a step already has
    changes nothing and emits nothing."""
    if step not in FACTS:
        raise ApiError("not_found", "Unknown onboarding step")
    with write_tx(db, bus) as tx:
        row = tx.query_one("SELECT * FROM onboarding_steps WHERE step = ?", (step,))
        if row is None:
            raise ApiError("not_found", "Unknown onboarding step")
        if state == "done":  # every `done` request is judged against the live facts, a repeat too
            missing = FACTS[step](tx)
            if missing:
                raise ApiError("step_not_ready", "This step is not ready", {"missing": missing})
        if row["state"] != state:
            now = now_iso()
            tx.execute(
                "UPDATE onboarding_steps SET state = ?, updated_at = ?, updated_by = ?"
                " WHERE step = ?",
                (state, now, actor_id, step),
            )
            _settle_completion(tx, now)
            tx.emit("onboarding.updated", actor_id=actor_id, payload={"step": step, "state": state})
        return _step_out(tx, tx.query_one("SELECT * FROM onboarding_steps WHERE step = ?", (step,)))  # type: ignore[arg-type]


def dismiss(db: Database, bus: Bus | None, *, actor_id: str) -> dict[str, Any]:
    """The wizard is put away (the user closed it): the timestamp only; the steps are untouched."""
    with write_tx(db, bus) as tx:
        if _meta(tx, DISMISSED) is None:
            _put_meta(tx, DISMISSED, now_iso())
            tx.emit("onboarding.updated", actor_id=actor_id, payload={"action": "dismiss"})
        return view(tx)


def restart(db: Database, bus: Bus | None, *, actor_id: str) -> dict[str, Any]:
    """Every step pending again and both timestamps cleared. Changes nothing outside
    `onboarding_steps` and the two meta keys:
    no project, agent, host, key or flag (the data of a step is kept: it is ids of things that
    still exist)."""
    with write_tx(db, bus) as tx:
        now = now_iso()
        tx.execute(
            "UPDATE onboarding_steps SET state = 'pending', updated_at = ?, updated_by = ?",
            (now, actor_id),
        )
        tx.execute("DELETE FROM meta WHERE key IN (?, ?)", (COMPLETED, DISMISSED))
        tx.emit("onboarding.updated", actor_id=actor_id, payload={"action": "restart"})
        return view(tx)


def settle_after_seed(db: Database) -> bool:
    """Run by the start-up hook after the seed: an install that setup closed by `system` (the seed
    or a CLI made its people, as on every existing install) has nothing to onboard, whatever the
    migration saw. Marks the untouched `pending` steps `skipped` and stamps completion; a step an
    admin already moved is never touched. True when it changed anything."""
    with db.write() as conn:
        by = conn.execute("SELECT value FROM meta WHERE key = 'setup_completed_by'").fetchone()
        if by is None or str(by["value"]) != "system":
            return False
        cur = conn.execute(
            "UPDATE onboarding_steps SET state = 'skipped'"
            " WHERE state = 'pending' AND updated_by = 'system'"
            " AND NOT EXISTS (SELECT 1 FROM onboarding_steps WHERE updated_by <> 'system')"
        )
        if cur.rowcount == 0:
            return False
        now = now_iso()
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) SELECT ?, ?, ?"
            " WHERE NOT EXISTS (SELECT 1 FROM onboarding_steps WHERE state = 'pending')"
            " ON CONFLICT(key) DO NOTHING",
            (COMPLETED, now, now),
        )
        return True


def set_step_data(tx: Tx, step: str, ids: dict[str, str]) -> None:
    """For the code that builds a step (the lead action, the first project, the tutorial): the ids
    that step refers to. Keys are
    short words, values are ids, the JSON at most 2 KiB. Never called from a request body. A value
    that names an agent is NOT rewritten by an agent rename (`identity_migration` knows only
    `updated_by`): store the id of the action or the project, which survive a rename."""
    if step not in FACTS:
        raise ValueError(f"unknown step {step!r}")
    if not all(_DATA_KEY.match(k) and _DATA_VALUE.match(v) for k, v in ids.items()):
        raise ValueError("onboarding data is ids only")
    text = json.dumps(ids, separators=(",", ":"), sort_keys=True)
    if len(text) > DATA_MAX:
        raise ValueError("onboarding data too large")
    tx.execute("UPDATE onboarding_steps SET data = ? WHERE step = ?", (text, step))


# -- the lead step's act (O6c) ------------------------------------------------------------------


def open_dispatch(
    db: Database,
    bus: Bus | None,
    principal: Principal,
    owner_user_id: str,
    *,
    units_confirmed: bool,
) -> dict[str, Any]:
    """The owner opens dispatch (`meta.dispatch_enabled = 1`) once the lead is really up: a key that
    its own `crewhub me` has used, and the lane in a fresh team snapshot. When the machine has no
    user manager the two units run by hand: `units_confirmed` is the owner's explicit word for that
    (audited, kept, never automatic) and stands in for the snapshot. Anything else missing is 409
    `step_not_ready {missing}`; nothing is written."""
    with write_tx(db, bus) as tx:
        if not principal.is_human or not is_owner(tx, principal.id, owner_user_id):
            raise ApiError("owner_only", "Only the owner opens dispatch", status=403)
        require_owner_ready(tx, owner_user_id)
        # a repeat respects the owner's stored word: GET says ready, so the PUT must not say 409
        stored = _meta(tx, UNITS_CONFIRMED) == "1"
        missing = [
            m
            for m in lead_missing(tx, units_confirmed=units_confirmed or stored)
            if m != "dispatch_gated"
        ]
        if missing:
            raise ApiError("step_not_ready", "The lead is not ready", {"missing": missing})
        was_open = tx.dispatch_open()
        if units_confirmed and _meta(tx, UNITS_CONFIRMED) != "1":
            _put_meta(tx, UNITS_CONFIRMED, "1")
            audit.record(
                tx,
                actor_id=principal.id,
                action="onboarding.units_confirmed",
                target_id="lead",
                outcome="confirmed",
            )
        if not was_open:
            _put_meta(tx, DISPATCH_KEY, "1")
            audit.record(
                tx,
                actor_id=principal.id,
                action="onboarding.dispatch_open",
                target_id="lead",
                outcome="opened",
                evidence={"changed": {"unitsConfirmed": units_confirmed}},
            )
            tx.emit("onboarding.updated", actor_id=principal.id, payload={"action": "dispatch"})
        return _step_out(tx, tx.query_one("SELECT * FROM onboarding_steps WHERE step = 'lead'"))  # type: ignore[arg-type]
