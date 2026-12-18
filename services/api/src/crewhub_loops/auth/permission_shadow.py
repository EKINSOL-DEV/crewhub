"""CL-847: the proposed permission decisions, run next to today's checks in LOGGING MODE ONLY.

For every write that reaches a route of the catalogue (`permission_catalogue.py`), one
observation is made AFTER the response is finished: who (a caller kind), where (a project), what
road, what the proposed standard roles (`permission_roles.py`) would have said, and what today's
checks did (the outcome of the response). Nothing here decides, refuses, delays or changes anything:

* the middleware only READS the finished request (its route, its cached principal, its status) and
  hands one small object to the existing record worker with `put_nowait`; every exception is
  swallowed; it never touches a response and never raises;
* the worker (the write boundary's, `write_boundary_record.py`: ONE thread, started and stopped by
  the lifespan) resolves the project and the standing, takes the proposed decision and counts it in
  the table `permission_shadow` of the SAME small file (`write-boundary.db`, never the main
  database, no migration, safe to delete, rows older than 30 days are removed). The rows are
  counters per day, actor, caller kind, project, road, decision and outcome, so their number is
  bounded by the distinct keys, never by the traffic; a hard cap on the rows counts what it drops.

A decision of `partial` means the road can do several actions and the request body (which the
middleware does not read) decides which: it is reported as undetermined, never guessed.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.permission_catalogue import WRITE_METHODS, actions_for
from crewhub_loops.auth.permission_roles import propose, roles_for

log = logging.getLogger(__name__)

SERVICE_KEY = "write_boundary_recorder"  # the existing recorder: one worker, one file
MAX_ROWS = 20_000  # the table never grows past this; a new key beyond it is counted in `capped`


@dataclass(frozen=True)
class Observation:
    actor: str
    caller: str  # member | admin | agent | builder | reader | admin_key | service
    operator: bool
    method: str
    template: str
    params: tuple[tuple[str, str], ...]
    status: int


def caller_of(principal: Principal) -> str:
    """The caller kind of a principal (the columns of the catalogue's ceilings)."""
    if principal.kind == "user":
        return "admin" if principal.role == "admin" else "member"
    if principal.kind != "agent":
        return "service"
    if principal.builder_reader:
        return "builder"
    if principal.reader or principal.viewer:
        return "reader"
    if principal.key_scope == "admin":
        return "admin_key"
    if principal.agent_role in ("router", "probe"):
        return "service"
    return "agent"


def outcome_of(status: int) -> str:
    """What today's checks did, from the status alone: `ok`, `refused` (401, 403, 404: a check said
    no), `invalid` (another 4xx: the request was wrong or the state did not fit), `error` (5xx)."""
    if status < 400:
        return "ok"
    if status in (401, 403, 404):
        return "refused"
    return "invalid" if status < 500 else "error"


class PermissionShadow:
    """A pure ASGI middleware that observes finished writes. It never changes what is sent."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in WRITE_METHODS:
            await self.app(scope, receive, send)
            return
        status = 0

        async def watch(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, watch)
        finally:
            if status:
                _observe(scope, status)


def _observe(scope: Scope, status: int) -> None:
    try:
        template = getattr(scope.get("route"), "path", None)
        state = scope.get("state")
        principal = state.get("principal") if isinstance(state, dict) else None
        if not isinstance(template, str) or not isinstance(principal, Principal):
            return
        method = str(scope["method"])
        if not actions_for(method, template):
            return  # out of scope (or none): nothing to propose
        app = scope.get("app")
        chl = getattr(getattr(app, "state", None), "chl", None)
        recorder = None if chl is None else chl.services.get(SERVICE_KEY)
        if recorder is None:
            return
        params = tuple(
            sorted((str(k), str(v)) for k, v in (scope.get("path_params") or {}).items())
        )
        recorder.submit(
            Observation(
                principal.id,
                caller_of(principal),
                principal.operator,
                method,
                template,
                params,
                status,
            )
        )
    except Exception:  # noqa: BLE001 - a diagnostic never breaks a request
        return


# -- the worker side ------------------------------------------------------------------------------
def _how(template: str) -> str | None:
    if template.startswith("/api/tickets/{ref}"):
        return "ticket"
    if template.startswith("/api/comments/"):
        return "comment"
    if template.startswith("/api/milestones/"):
        return "milestone"
    if template.startswith("/api/releases/"):
        return "release"
    if "{slug}" in template:
        return "project_slug"
    return None


def _standing(reader: Any, obs: Observation) -> tuple[str, bool, bool]:
    """(project slug or `-`, the agent is a member, the agent leads that project). Reads only; a
    lookup that fails is `-`: the observation is still counted."""
    if reader is None or obs.caller not in ("agent", "member", "admin"):
        return "-", False, False
    how = _how(obs.template)
    if how is None:
        return "-", False, False
    try:
        from crewhub_loops.auth.write_boundary import _target

        found = _target(SimpleNamespace(path_params=dict(obs.params)), reader, how)  # type: ignore[arg-type]
        if found is None:
            return "-", False, False
        project_id, slug, _ticket = found
        if obs.caller != "agent":
            return slug, True, False
        member = (
            reader.query_one(
                "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?",
                (obs.actor, project_id),
            )
            is not None
        )
        row = reader.query_one("SELECT lead_id FROM projects WHERE id = ?", (project_id,))
        return slug, member, row is not None and str(row["lead_id"]) == obs.actor
    except Exception:  # noqa: BLE001
        return "-", False, False


def apply(recorder: Any, obs: Observation) -> None:
    """Called by the recorder's worker for an Observation. Counts, never raises."""
    from crewhub_loops.timeutil import now_iso

    counts = recorder.shadow_counts
    conn: sqlite3.Connection | None = recorder._conn  # noqa: SLF001 - the worker's own connection
    actions = actions_for(obs.method, obs.template)
    if conn is None or not actions:
        counts["failed"] += 1
        return
    slug, member, leads = _standing(recorder.reader, obs)
    kind = "lead" if obs.caller == "agent" and (leads or obs.operator) else obs.caller
    decision = propose(kind, actions, roles_for(kind, member=member))
    ts = now_iso()
    key = (
        ts[:10],
        obs.actor,
        kind,
        slug,
        obs.method,
        obs.template,
        decision,
        outcome_of(obs.status),
    )
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            done = conn.execute(
                "UPDATE permission_shadow SET count = count + 1, last = ? WHERE day = ? AND"
                " actor = ? AND caller = ? AND project = ? AND method = ? AND road = ? AND"
                " decision = ? AND outcome = ?",
                (ts, *key),
            ).rowcount
            if not done:
                rows = conn.execute("SELECT count(*) FROM permission_shadow").fetchone()[0]
                if rows >= MAX_ROWS:
                    counts["capped"] += 1
                else:
                    conn.execute(
                        "INSERT INTO permission_shadow VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                        (*key, ts, ts),
                    )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        counts["written"] += 1
    except Exception:  # noqa: BLE001 - dropped and counted, never retried
        counts["failed"] += 1


def read_shadow(path: Path, since_day: str) -> dict[str, Any]:
    """The counters since a day (`YYYY-MM-DD`), through a READ-ONLY connection of the file."""
    empty: dict[str, Any] = {"rows": []}
    if not path.is_file():
        return empty
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT actor, caller, project, method, road, decision, outcome,"
            " sum(count) AS count, min(first) AS first, max(last) AS last FROM permission_shadow"
            " WHERE day >= ? GROUP BY 1, 2, 3, 4, 5, 6, 7 ORDER BY count DESC, 1, 3",
            (since_day,),
        ).fetchall()
    except sqlite3.Error:
        return {**empty, "readFailed": True}
    finally:
        conn.close()
    return {"rows": [dict(r) for r in rows]}


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """What the owner reads first: the writes where the proposal and today's checks DISAGREE."""
    would_lose = [r for r in rows if r["decision"] == "deny" and r["outcome"] == "ok"]
    would_gain = [r for r in rows if r["decision"] == "allow" and r["outcome"] == "refused"]
    undetermined = sum(r["count"] for r in rows if r["decision"] == "partial")
    return {
        "observed": sum(r["count"] for r in rows),
        "agree": sum(
            r["count"]
            for r in rows
            if (r["decision"] == "allow" and r["outcome"] == "ok")
            or (r["decision"] == "deny" and r["outcome"] == "refused")
        ),
        "wouldLose": sum(r["count"] for r in would_lose),
        "wouldGain": sum(r["count"] for r in would_gain),
        "undetermined": undetermined,
        "ceilingKept": sum(r["count"] for r in rows if r["decision"] == "ceiling"),
    }
