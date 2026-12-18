"""CL-847: the permission action catalogue, the logging-mode evaluation and the roles preview.

Three reads for an operator (a human admin or an agent with the operator flag), nothing writes and
nothing here decides anything: today's checks alone decide (see `auth/permission_catalogue.py`).
The standard roles are PROPOSED (`auth/permission_roles.py`)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth import permission_catalogue, permission_roles
from crewhub_loops.auth.deps import Principal, require_operator
from crewhub_loops.auth.permission_preview import build_preview
from crewhub_loops.auth.permission_shadow import SERVICE_KEY, read_shadow, summarise
from crewhub_loops.auth.write_boundary_record import FILE_NAME
from crewhub_loops.timeutil import iso_after

MOUNT_ORDER = 615  # CL-592.1: where create_app mounts this router
router = APIRouter(prefix="/api")

_Operator = Annotated[Principal, Depends(require_operator)]


@router.get("/permissions/catalogue")
def permissions_catalogue(_: _Operator) -> dict[str, object]:
    """Every write action with each caller kind's ceiling, which route performs it, and the
    PROPOSED standard roles."""
    return {**permission_catalogue.as_json(), "standardRoles": permission_roles.as_json()}


def _since(days: int) -> str:
    return iso_after(-days * 86400)[:10]


@router.get("/permissions/shadow")
def permissions_shadow(
    _: _Operator,
    state: StateDep,
    days: Annotated[int, Query(ge=1, le=30)] = 7,
) -> dict[str, object]:
    """What the proposed roles would have said next to what today's checks did, per actor, project
    and road. Logging mode only: nothing is enforced."""
    data = read_shadow(state.settings.state_dir / FILE_NAME, _since(days))
    recorder = state.services.get(SERVICE_KEY)
    return {
        "mode": "logging only",
        "proposed": True,
        "sinceDay": _since(days),
        "summary": summarise(data["rows"]),
        "recorder": recorder.shadow_health() if recorder is not None else None,
        "readFailed": bool(data.get("readFailed")),
        "rows": data["rows"],
    }


@router.get("/permissions/preview")
def permissions_preview(
    _: _Operator,
    state: StateDep,
    days: Annotated[int, Query(ge=1, le=30)] = 30,
) -> dict[str, object]:
    """What each person and agent would gain or lose in each project under the PROPOSED standard
    roles, per project, per person and per agent."""
    rows = read_shadow(state.settings.state_dir / FILE_NAME, _since(days))["rows"]
    observed: dict[tuple[str, str], int] = {}
    for row in rows:
        if row["project"] != "-":
            key = (str(row["actor"]), str(row["project"]))
            observed[key] = observed.get(key, 0) + int(row["count"])
    return build_preview(state.db, observed)
