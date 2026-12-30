"""CL-496 S1: the saved layout of the Automations graph: where each node sits, per project.

The graph itself is derived from the automations (nothing about it is stored); only positions are.
`GET` is any signed-in reader's, `PUT` is an admin's (the owner included) and replaces the whole
object with a compare-and-swap on `version` (0 = never saved), like the automations switch. The
server judges the SHAPE only (caps, id shape, finite whole-number coordinates); it does not check
that a node id is still in use: the client drops unused ids on its next save.
"""

import json
import math
import re
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, role_asks
from crewhub_loops.domain.automations import get_project
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso

LAYOUT_VERSION = 1
MAX_BYTES = 32 * 1024  # of the stored JSON: the same number as the table's CHECK
MAX_NODES = 200
COORD_MAX = 100_000
_NODE_ID = re.compile(r"^[a-z0-9:_-]{1,64}$")
_POINT_KEYS = frozenset({"x", "y"})


def _invalid(path: str, message: str) -> ApiError:
    return ApiError(
        "validation_error",
        f"The layout cannot be saved: {message}",
        {"errors": [{"path": path, "code": "layout_invalid", "message": message}]},
    )


def _coordinate(path: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _invalid(path, "x and y are numbers")
    if isinstance(value, float) and not math.isfinite(value):
        raise _invalid(path, "x and y are finite numbers")
    if abs(value) > COORD_MAX:
        raise _invalid(path, f"x and y are within +/-{COORD_MAX}")
    return round(value)


def check_nodes(nodes: Any) -> dict[str, dict[str, int]]:
    """The positions as stored: ids of 1-64 characters [a-z0-9:_-], at most 200, whole numbers."""
    if not isinstance(nodes, dict):
        raise _invalid("nodes", "nodes is an object of node id to {x, y}")
    if len(nodes) > MAX_NODES:
        raise _invalid("nodes", f"at most {MAX_NODES} nodes")
    out: dict[str, dict[str, int]] = {}
    for node_id, point in nodes.items():
        path = f"nodes.{node_id}"
        if not isinstance(node_id, str) or not _NODE_ID.fullmatch(node_id):
            raise _invalid("nodes", "a node id is 1-64 characters from a-z, 0-9, ':', '_' and '-'")
        if not isinstance(point, dict) or set(point) != _POINT_KEYS:
            raise _invalid(path, "a node is exactly {x, y}")
        out[node_id] = {"x": _coordinate(path, point["x"]), "y": _coordinate(path, point["y"])}
    encoded = _encode(out)
    if len(encoded.encode("utf-8")) > MAX_BYTES:
        raise _invalid("nodes", f"the layout is at most {MAX_BYTES // 1024} KB")
    return out


def _encode(nodes: dict[str, dict[str, int]]) -> str:
    return json.dumps({"v": LAYOUT_VERSION, "nodes": nodes}, separators=(",", ":"), sort_keys=True)


def layout(reader: Reader, project_id: str) -> dict[str, Any]:
    """`{nodes, version, updatedBy, updatedAt}`; no row is no nodes at version 0."""
    row = reader.query_one("SELECT * FROM automation_layouts WHERE project_id = ?", (project_id,))
    if row is None:
        return {"nodes": {}, "version": 0, "updatedBy": None, "updatedAt": None}
    stored = json.loads(row["layout"])
    nodes = stored.get("nodes") if isinstance(stored, dict) else None
    return {
        "nodes": nodes if isinstance(nodes, dict) else {},
        "version": row["revision"],
        "updatedBy": row["updated_by"],
        "updatedAt": row["updated_at"],
    }


def put_layout(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    nodes: Any,
    version: int,
) -> dict[str, Any]:
    """Replace the project's layout: CAS on `version` (0 = no row yet). Writes no automation."""
    if not principal.is_admin:  # the route checked it; the domain checks again
        raise ApiError("forbidden", "Admin only")
    checked = check_nodes(nodes)
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        project_id = str(project["id"])
        require_active_project(tx, project_id)
        current = layout(tx, project_id)
        if current["version"] != version:
            raise ApiError(
                "version_conflict",
                "The layout changed since it was loaded",
                {"currentRevision": current["version"]},
            )
        role_asks.ask(tx, principal.id, "project.automations", project_id)
        now = now_iso()
        if version == 0:
            tx.execute(
                "INSERT INTO automation_layouts (project_id, layout, revision, updated_at,"
                " updated_by) VALUES (?, ?, 1, ?, ?)",
                (project_id, _encode(checked), now, principal.id),
            )
        else:
            tx.execute(
                "UPDATE automation_layouts SET layout = ?, revision = revision + 1,"
                " updated_at = ?, updated_by = ? WHERE project_id = ?",
                (_encode(checked), now, principal.id, project_id),
            )
        after = layout(tx, project_id)
        audit.record(
            tx,
            actor_id=principal.id,
            action="automations.layout",
            target_id=f"automations-{slug}",
            evidence={"nodes": len(checked), "version": after["version"]},  # never the positions
            outcome="saved",
        )
        return after
