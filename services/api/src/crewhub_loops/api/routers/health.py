"""`GET /api/health` (public): db, uploads, socket and tcp probes.

`ok` is the database check (the app answers); `checks` reports every probe and the container
check (`healthcheck.py`) requires all of them. The caller is only named when a valid principal
came with the request (the AuthGuard resolved it); an anonymous caller gets no principal info.
"""

import os
import socket
import stat
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from crewhub_loops import __version__
from crewhub_loops.api.state import AppState, get_state
from crewhub_loops.contracts.auth import (
    DatabaseFileLost,
    DiskLow,
    HealthChecks,
    HealthResponse,
    LaneWakesHealth,
    LaneWatchHealth,
    NamedProject,
    NoFirstVersion,
    RolesUnreadable,
    WatchdogHealth,
    WriteJournalDays,
    WriteJournalHealth,
)
from crewhub_loops.contracts.common import PrincipalRef
from crewhub_loops.domain import (
    features,
    journal_days,
    lane_health,
    project_access,
    write_journal,
)
from crewhub_loops.domain.agent_access import is_owner
from crewhub_loops.domain.deliveries import LEAD_AGENT_SQL
from crewhub_loops.domain.held_roles import RoleWatch
from crewhub_loops.domain.lanes import nudge_lanes, nudge_leads
from crewhub_loops.domain.watchdog import WatchdogConfig
from crewhub_loops.domain.watchdog import health as watchdog_health
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import utcnow

MOUNT_ORDER = 620  # CL-592.1: where create_app mounts this router (today's order)
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "public": [
        ("GET", "/api/health"),
    ],
    # CL-853 S3: the web reads the signed-in state here; a restricted person gets the cut body
    "restricted": [
        ("GET", "/api/health"),
    ],
}
router = APIRouter(prefix="/api")


def _connects(family: int, address: str | tuple[str, int]) -> bool:
    """A listener is up when the kernel accepts a connect (the backlog completes it)."""
    try:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.settimeout(1.0)
            probe.connect(address)
    except OSError:
        return False
    return True


def _socket_ok(path: Path) -> bool:
    try:
        is_socket = stat.S_ISSOCK(os.lstat(path).st_mode)
    except OSError:
        return False
    return is_socket and _connects(socket.AF_UNIX, str(path))


def _db_ok(state: AppState) -> bool:
    try:
        state.db.query_one("SELECT 1")
    except Exception:
        return False
    return True


def _watchdog_health(state: AppState) -> WatchdogHealth | None:
    """Informational and never fatal: whatever goes wrong here must not fail the healthcheck."""
    runner = state.services.get("watchdog")
    try:
        cfg = WatchdogConfig.from_settings(state.settings)
        return WatchdogHealth.model_validate(
            watchdog_health(
                state.db,
                mode=cfg.mode,
                cfg=cfg,
                now=utcnow(),
                started_at=getattr(runner, "started_at", utcnow()),
            )
        )
    except Exception:
        return None


def _lane_watch(state: AppState) -> LaneWatchHealth | None:
    """The watcher's state, and the notifier (one coordinator notice per outage). Informational:
    whatever goes wrong here must not fail the healthcheck."""
    try:
        owner = state.settings.owner_user_id
        now = utcnow()
        lane_health.check(state.db, now, owner_user_id=owner)
        mode = features.global_feature_mode(state.db, features.LANE_WAKES, owner_user_id=owner)
        return LaneWatchHealth.model_validate(lane_health.snapshot(state.db, now, mode=mode))
    except Exception:
        return None


def _lane_wakes(state: AppState, principal: object) -> LaneWakesHealth | None:
    """The allowlist the lane wakes are judged by, for the OWNER only: a human principal for whom
    `is_owner` is true (its one consumer is the owner-only dialog in Settings → Features).
    Operators, agents and other admins get nothing. Informational: never fails the healthcheck."""
    try:
        if principal is None or getattr(principal, "kind", None) != "user":
            return None
        if not is_owner(state.db, str(principal.id), state.settings.owner_user_id):  # type: ignore[attr-defined]
            return None
        has_leads = state.db.query_one("SELECT 1 FROM (" + LEAD_AGENT_SQL + ") LIMIT 1") is not None  # noqa: S608
        return LaneWakesHealth(
            lanes=sorted(nudge_lanes()), leads=sorted(nudge_leads()), has_leads=has_leads
        )
    except Exception:
        return None


def _roles_unreadable(state: AppState) -> RolesUnreadable | None:
    """Informational: whatever goes wrong here must not fail the healthcheck."""
    watch: RoleWatch | None = state.services.get("role_watch")
    try:
        found = None if watch is None else watch.unreadable()
        return None if found is None else RolesUnreadable.model_validate(found)
    except Exception:
        return None


def _journal_days(state: AppState) -> WriteJournalDays | None:
    """They are there for the switch of the roles, so not once it is on. Informational: whatever
    goes wrong here must not fail the healthcheck."""
    try:
        if project_access.surely_on(state.db):
            return None
        return WriteJournalDays.model_validate(asdict(journal_days.judged(state.db)))
    except Exception:
        return None


NAMED = 5


def _no_first_version(state: AppState) -> NoFirstVersion | None:
    """Informational: whatever goes wrong here must not fail the healthcheck."""
    try:
        with state.db.reading() as reader:
            if not project_access.surely_on(reader):
                return None
            missing = project_access.without_history(reader)
            found = [
                NamedProject(slug=str(row["slug"]), name=str(row["name"]))
                for row in reader.query(
                    "SELECT id, slug, name FROM projects WHERE archived_at IS NULL"
                    " ORDER BY name COLLATE NOCASE, slug"
                )
                if row["id"] in missing
            ]
        if not found:
            return None
        return NoFirstVersion(projects=found[:NAMED], more=len(found[NAMED:]))
    except Exception:
        return None


def identity_body(settings: Settings) -> dict[str, str]:
    """The two keys the service's host side reads (`health_view` in clients/service_cmd.py): which
    release and which install answer. Empty on the container road. One function, so that a test can
    feed this very output to the host's parser."""
    out: dict[str, str] = {}
    if settings.release_id:
        out["releaseId"] = settings.release_id
    if settings.install_id:
        out["installId"] = settings.install_id
    return out


@router.get("/health")
def health(request: Request, state: Annotated[AppState, Depends(get_state)]) -> dict[str, object]:
    settings = state.settings
    checks = HealthChecks(
        db=_db_ok(state),
        uploads=settings.uploads_dir.is_dir() and os.access(settings.uploads_dir, os.W_OK),
        socket=_socket_ok(settings.socket_path),
        tcp=_connects(socket.AF_INET, ("127.0.0.1", settings.port)),
        lane_watch=_lane_watch(state),
    )
    principal = getattr(request.state, "principal", None)
    if principal is not None and principal.restricted:
        # CL-853 S3 (§2.5): a restricted person reads the signed-in state here and nothing more:
        # `ok`, `version`, `checks` and their own ref; no watchdog, no lane wakes, no brakes and
        # no release or install identity
        return {
            "ok": checks.db,
            "version": __version__,
            "checks": checks.dump(),
            "principal": PrincipalRef(
                id=principal.id, kind=principal.kind, display_name=principal.display_name
            ).dump(),
        }
    wakes = _lane_wakes(state, principal)
    body = HealthResponse(
        watchdog=None if principal is None else _watchdog_health(state),
        lane_wakes=wakes,
        lane_wakes_forced_off=features.lane_wakes_forced_off(),
        scheduled_tasks_forced_off=features.scheduled_tasks_forced_off(),
        ok=checks.db,
        version=__version__,
        checks=checks,
        principal=(
            None
            if principal is None
            else PrincipalRef(
                id=principal.id, kind=principal.kind, display_name=principal.display_name
            )
        ),
    ).dump()
    if principal is not None and principal.is_human and principal.is_admin:
        journal = WriteJournalHealth.model_validate(
            {
                **write_journal.status(),
                "unwatched": write_journal.unwatched(),
                "unknown": write_journal.unknown_words(),
            }
        )
        journal.days = _journal_days(state)
        body["writeJournal"] = journal.dump()
        lost = getattr(state.services.get("database_file"), "lost", None)
        low = getattr(state.services.get("disk_room"), "low", None)
        roles = _roles_unreadable(state)
        unversioned = _no_first_version(state) if principal.via == "session" else None
    else:
        body.pop("writeJournal", None)
        roles = unversioned = lost = low = None
    body.pop("databaseFile", None)
    if lost is not None:
        body["databaseFile"] = DatabaseFileLost.model_validate(asdict(lost)).dump()
    body.pop("diskLow", None)
    if low is not None:
        body["diskLow"] = DiskLow.model_validate(asdict(low)).dump()
    body.pop("rolesUnreadable", None)
    body.pop("noFirstVersion", None)
    if unversioned is not None:
        body["noFirstVersion"] = unversioned.dump()
    if roles is not None:
        body["rolesUnreadable"] = roles.dump()
    if wakes is None:  # not given: the key is left out, so everybody else's body is unchanged
        body.pop("laneWakes", None)
    # CL-536 slice 1: which release and install answer. ADDED only when the service profile sets
    # them; every field above is unchanged and the container road's body gets no new key.
    body.update(identity_body(settings))
    # CL-859 R1a: the state of the bundled built-ins (ok, removed with who and when, unavailable
    # with the loader's reason word). Additive, for a signed-in caller only, and only when the
    # program carries or an admin removed one: the body of every other start has no new key.
    builtins = getattr(state.services.get("plugins"), "builtins", None)
    if principal is not None and builtins:
        body["builtins"] = [b.as_body() for b in builtins]
    # CL-915: the installed plugins this server started without. The same rule: a signed-in caller,
    # and no key when there is none. A release check reads it (or counts the log lines).
    left_out = getattr(state.services.get("plugins"), "left_out", None)
    if principal is not None and left_out:
        body["leftOut"] = [{"id": p.id, "reason": p.reason} for p in left_out]
    return body
