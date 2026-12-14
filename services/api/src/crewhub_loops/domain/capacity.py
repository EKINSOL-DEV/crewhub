"""How many agents may be live at once (CL-88; design: tasks/CL-88-design.md).

The limit is a gate on the starts crewhub makes (an action that puts a process on a lane) and an
advisory on the count it observes; it never stops a running agent. Two limits: the whole
installation (`global_features.agent_limit_total`) and one per project (`project_features.
agent_limit`); `null` or no row = no limit, the behaviour from before this module.

What counts as live, per lane (`lifecycle = 'fixed'`):

* the lane watcher's newest observation of it is anything but `gone`;
* or it has NO observation at all: the watcher sees only the sessions it was installed for, and an
  unseen lane may well be running, so it counts as live (fail closed). A `gone` observation frees
  the slot whatever its age; a start after it either goes through this gate or is a start outside
  crewhub, which no server can refuse.

Since CL-233 nothing starts a lane through an agent action: a start step on record or an open
action no longer holds a slot (the frozen `agent_actions` and `agent_action_steps` rows are not
read here).

A lane belongs to the projects its agent leads or is a member of (archived ones left out) and
always to the total; a lane without an agent belongs to the total only. `check_start` runs inside
the write transaction that inserts or advances the action, so the count and the reservation are one
atomic step (SQLite has one writer): two requests for the last slot cannot both pass.
"""

import functools
import logging
import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import audit, features
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.planned import PLANNED, is_planned
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import to_iso, utcnow

log = logging.getLogger(__name__)

# The action kinds that put a process on a lane (`rename`, `close` do not) and the states in which
# such an action holds its slot. The same words are spelled out in `_LANES` below.
STARTING = ("start", "restart", "switch", "cross_kind")
RESERVING_STATES = ("requested", "lane_restarting", "ambiguous")

SUGGEST_THREADS_PER_AGENT = 4
# A restart of a lane is net zero only while its observation (one host, a running status) is this
# fresh (the watcher's own staleness, lane_health.STALE_S; a test pins them equal).
FRESH_S = 60

_LANES = (
    "SELECT l.id, l.agent_id, l.name,"
    " (l.lifecycle = 'fixed' AND NOT EXISTS (SELECT 1 FROM lane_observations o"
    "  WHERE o.session = l.session AND o.name = l.name)) AS unobserved,"
    " (l.lifecycle = 'fixed' AND EXISTS (SELECT 1 FROM lane_observations o"
    "  WHERE o.session = l.session AND o.name = l.name AND o.status != 'gone')) AS running,"
    " 0 AS reserved"
    " FROM agent_lanes l WHERE (l.lifecycle = 'fixed' OR (l.lifecycle = 'closed'"
    "  AND l.closed_note IS :planned AND l.pane IS NULL))"
    " ORDER BY l.sort, l.session, l.name"
)


@dataclass(frozen=True)
class Load:
    """One live lane, with the reason it counts and the projects it counts in."""

    lane_id: str
    name: str
    observed_running: bool
    fresh_running: bool
    unobserved: bool
    reserved: bool
    project_ids: frozenset[str]
    agent_id: str | None = None

    @property
    def settled(self) -> bool:
        """Live without any pending action: a fresh `working` observation, or no observation at
        all (it may be running). A stale one is no proof: such a lane counts as a new start."""
        return self.fresh_running or self.unobserved


def _memberships(reader: Reader) -> dict[str, frozenset[str]]:
    rows = reader.query(
        "SELECT p.lead_id AS agent_id, p.id AS project_id FROM projects p"
        " WHERE p.archived_at IS NULL"
        " UNION SELECT ap.agent_id, ap.project_id FROM agent_projects ap"
        " JOIN projects p ON p.id = ap.project_id WHERE p.archived_at IS NULL"
    )
    out: dict[str, set[str]] = {}
    for r in rows:
        out.setdefault(str(r["agent_id"]), set()).add(str(r["project_id"]))
    return {k: frozenset(v) for k, v in out.items()}


RUNNING = frozenset(
    {"working", "idle", "done", "blocked"}
)  # a process is there; not unknown, not gone


def _fresh(reader: Reader, now: datetime) -> set[str]:
    """The lanes with exactly ONE reporting host (the lane's host; several are ambiguous) whose
    observation says a process runs (`RUNNING`), made and received within FRESH_S."""
    cut = to_iso(now - timedelta(seconds=FRESH_S))
    rows: dict[str, list[sqlite3.Row]] = {}
    for r in reader.query(
        "SELECT l.id AS lane_id, o.status, o.observed_at, o.received_at FROM lane_observations o"
        " JOIN agent_lanes l ON l.session = o.session AND l.name = o.name"
        " WHERE l.lifecycle = 'fixed'"  # a planned lane never takes over an observation
    ):
        rows.setdefault(str(r["lane_id"]), []).append(r)
    return {
        lane_id
        for lane_id, found in rows.items()
        if len(found) == 1
        and found[0]["status"] in RUNNING
        and str(found[0]["observed_at"]) >= cut
        and str(found[0]["received_at"]) >= cut
    }


def live_lanes(reader: Reader) -> list[Load]:
    """Every lane that counts toward a limit right now."""
    member = _memberships(reader)
    fresh = _fresh(reader, utcnow())
    out: list[Load] = []
    for r in reader.query(_LANES, {"planned": PLANNED}):
        if not (r["unobserved"] or r["running"]):
            continue
        out.append(
            Load(
                lane_id=str(r["id"]),
                name=str(r["name"]),
                observed_running=bool(r["running"]),
                fresh_running=str(r["id"]) in fresh,
                unobserved=bool(r["unobserved"]),
                reserved=False,
                project_ids=member.get(str(r["agent_id"]), frozenset())
                if r["agent_id"] is not None
                else frozenset(),
                agent_id=None if r["agent_id"] is None else str(r["agent_id"]),
            )
        )
    return out


def total_limit(reader: Reader) -> int | None:
    value = features.get_global_feature(reader, features.AGENT_LIMIT_TOTAL).value
    return value if type(value) is int else None


def builders_limit(reader: Reader) -> int | None:
    """CL-118: how many builders one lead may run at once (`null` = no limit). Read by the leads
    before they start one: the server cannot refuse a start made through herdr."""
    value = features.get_global_feature(reader, features.AGENT_LIMIT_BUILDERS).value
    return value if type(value) is int else None


def builders_of(reader: Reader, live: list[Load], lead_id: str) -> int | None:
    """The live lanes crewhub knows for one lead: those of the agents that are members of a project
    the lead leads, not the lead's own. Lanes started through herdr without a crewhub link are not
    here (a follow-up counts them through the probe). `None` when the principal leads no active
    project."""
    projects = {
        str(r["id"])
        for r in reader.query(
            "SELECT id FROM projects WHERE archived_at IS NULL AND lead_id = ?", (lead_id,)
        )
    }
    if not projects:
        return None
    builders = {
        str(r["agent_id"])
        for r in reader.query("SELECT agent_id, project_id FROM agent_projects")
        if str(r["project_id"]) in projects
    } - {lead_id}
    return sum(1 for load in live if load.agent_id in builders)


def limits(reader: Reader, principal_id: str) -> dict[str, Any]:
    """`GET /api/limits`, for any signed-in principal: the numbers a lead checks before it starts a
    builder. Nothing about other projects or the machine."""
    live = live_lanes(reader)
    return {
        "builders_per_lead": builders_limit(reader),
        "you_run": builders_of(reader, live, principal_id),
        "simultaneous_agents": {"limit": total_limit(reader), "live": len(live)},
    }


def project_limit(reader: Reader, project_id: str) -> int | None:
    for state in features.list_features(reader, project_id):
        if state.feature.key == features.AGENT_LIMIT:
            return state.value if type(state.value) is int else None
    return None


def _refuse(
    scope: str,
    live: list[Load],
    limit: int,
    ctx: dict[str, Any],
    *,
    project: sqlite3.Row | None = None,
) -> ApiError:
    unobserved = sum(1 for load in live if load.unobserved and not load.observed_running)
    where = "the installation" if project is None else f"project {project['key']}"
    note = (
        f" ({unobserved} lane{'s' if unobserved != 1 else ''} without an observation count as live)"
        if unobserved
        else ""
    )
    detail: dict[str, Any] = {
        "scope": scope,
        "limit": limit,
        "live": len(live),
        "unobserved": unobserved,
        **ctx,
    }
    if project is not None:
        detail["projectSlug"] = project["slug"]
    return ApiError(
        "agent_limit",
        f"The limit of {limit} simultaneous agents for {where} is reached: {len(live)} live{note}",
        detail,
        status=409,
    )


def check_start(
    tx: Reader,
    lane: sqlite3.Row,
    *,
    kind: str | None = None,
    action_id: str | None = None,
    exited: bool = False,
) -> None:
    """Refuse (409 `agent_limit`) a start that would put the lane over a limit.

    A lane whose process exists, or may exist (see the module doc), adds nothing: restarting it
    is net zero. A lane that only holds a reservation (its own open action) is counted once, as
    itself, never twice. `exited`: the old process has exited and the start is still to come (a
    continuation after the exit), so no observation of it proves anything: no exemption.
    Call it in the transaction that inserts or advances the action."""
    creating = is_planned(lane)  # a lane that is not on the host yet: a planned one (CL-79b)
    if lane["lifecycle"] != "fixed" and not creating:
        # a closed lane is not counted, so it may not be started
        raise ApiError("policy_violation", "The lane is closed", status=409)
    ctx: dict[str, Any] = {"laneId": lane["id"], "kind": kind, "actionId": action_id}
    live = live_lanes(tx)
    me = next((load for load in live if load.lane_id == lane["id"]), None)
    if me is not None and me.settled and not exited and not creating:
        return
    others = [load for load in live if load.lane_id != lane["id"]]
    limit = total_limit(tx)
    if limit is not None and len(others) + 1 > limit:
        raise _refuse("total", others, limit, ctx)
    own = (
        _memberships(tx).get(str(lane["agent_id"]), frozenset())
        if lane["agent_id"] is not None
        else frozenset()
    )
    for project_id in sorted(own):
        cap = project_limit(tx, project_id)
        in_project = [load for load in others if project_id in load.project_ids]
        if cap is not None and len(in_project) + 1 > cap:
            project = tx.query_one("SELECT slug, key FROM projects WHERE id = ?", (project_id,))
            raise _refuse("project", in_project, cap, ctx, project=project)


def record_refusal(db: Any, bus: Any, actor_id: str, exc: ApiError) -> None:
    """The audit row of a refused start (`action.refused`, with the numbers). It is written in a
    transaction of its own: the refusing one rolls back with its error. A failing audit write never
    hides the refusal."""
    detail = exc.detail if isinstance(exc.detail, dict) else {}
    lane_id = detail.get("laneId")
    if not isinstance(lane_id, str):
        return
    evidence = {
        k: detail[k]
        for k in ("scope", "limit", "live", "unobserved", "kind", "projectSlug")
        if detail.get(k) is not None
    }
    action_id = detail.get("actionId") if isinstance(detail.get("actionId"), str) else None
    try:
        with write_tx(db, bus) as tx:
            audit.record(
                tx,
                actor_id=actor_id,
                action="action.refused",
                target_id=lane_id,
                evidence=evidence,
                outcome="refused",
                action_id=action_id,
            )
    except Exception:  # noqa: BLE001 - the refusal itself must reach the caller
        log.warning("agent_limit refusal could not be audited", exc_info=True)


def refusal_audited[F: Callable[..., Any]](fn: F) -> F:
    """Decorator for an entrance `fn(db, bus, ..., principal, ...)`: a 409 `agent_limit` raised in
    it leaves an `action.refused` audit row behind (`record_refusal`)."""

    @functools.wraps(fn)
    def wrapper(db: Any, bus: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(db, bus, *args, **kwargs)
        except ApiError as exc:
            if exc.code == "agent_limit":
                actor = next(
                    (a for a in (*args, *kwargs.values()) if isinstance(a, Principal)), None
                )
                if actor is not None:
                    record_refusal(db, bus, actor.id, exc)
            raise

    return wrapper  # type: ignore[return-value]


def exceeded(reader: Reader) -> dict[str, tuple[int, int]]:
    """The scopes whose OBSERVED running lanes are over their limit, as `scope -> (running, limit)`;
    `total` or a project key. Reservations and unobserved lanes do not count here: this says what
    the watcher saw (starts made outside crewhub), so it never cries wolf for a lane nobody saw."""
    running = [load for load in live_lanes(reader) if load.observed_running]
    out: dict[str, tuple[int, int]] = {}
    limit = total_limit(reader)
    if limit is not None and len(running) > limit:
        out["total"] = (len(running), limit)
    for p in reader.query("SELECT id, key FROM projects WHERE archived_at IS NULL"):
        cap = project_limit(reader, str(p["id"]))
        n = sum(1 for load in running if str(p["id"]) in load.project_ids)
        if cap is not None and n > cap:
            out[str(p["key"])] = (n, cap)
    return out


# -- what the server tells the settings screen --------------------------------------------------


def host_threads() -> int:
    """The CPU threads this process may use (its affinity mask, so a cpuset-limited container
    reports its share). Measured by the server: where the server runs elsewhere than the agents,
    this is the server's number."""
    if hasattr(os, "sched_getaffinity"):  # Linux; macOS has none
        try:
            return max(1, len(os.sched_getaffinity(0)))
        except OSError:
            pass
    return max(1, os.cpu_count() or 1)


def suggest(threads: int) -> dict[str, int]:
    """A starting point, never applied by itself: one agent per four threads for the whole
    installation, and half of that (at least one) for a single project so one project cannot
    take the lot."""
    total = max(1, threads // SUGGEST_THREADS_PER_AGENT)
    return {"total": total, "project": max(1, min(total, total // 2))}


def overview(reader: Reader, *, threads: int | None = None) -> dict[str, Any]:
    """The numbers of `GET /api/capacity`: the machine, the suggestion, the limits and the load."""
    measured = host_threads() if threads is None else threads
    live = live_lanes(reader)
    projects = []
    for p in reader.query(
        "SELECT id, slug, key, name FROM projects WHERE archived_at IS NULL ORDER BY sort, key"
    ):
        pid = str(p["id"])
        projects.append(
            {
                "slug": p["slug"],
                "key": p["key"],
                "name": p["name"],
                "limit": project_limit(reader, pid),
                "live": sum(1 for load in live if pid in load.project_ids),
            }
        )
    return {
        "threads": measured,
        "suggestion": suggest(measured),
        "total": {
            "limit": total_limit(reader),
            "live": len(live),
            "unobserved": sum(1 for load in live if load.unobserved and not load.observed_running),
        },
        "projects": projects,
    }
