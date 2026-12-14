"""CL-532 slice A: who owns an agent's lane.

`agent_lanes.host_id` is written only by the registering host's own key
(`lead_starts._write_pane`); every other write of a lane's session or pane sets it back to NULL.
A later slice's pane read or send calls `require_lane_host` first. A lane without a host, with
another host than the polling one, or whose host is disabled or the folders-only key, is
refused with the same error: a host never learns whether a lane exists elsewhere. CL-768 (one
device): the polling host must also be THIS install's working host (`hosts.working_host`); the
lane's `host_id` stays the vouch that the host's own key registered its pane (CL-532)."""

from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.hosts import FOLDERS_ONLY_LABEL, working_host


def require_lane_host(reader: Reader, agent: str, polling_host: str) -> dict[str, Any]:
    """The agent's lane (session, pane, revision, host_id, kind) when its `host_id` is
    `polling_host`
    and that host is enabled and not the folders-only key, and it is this install's working host.
    Else `ApiError("no_host")`."""
    if polling_host != working_host(reader):
        raise ApiError("no_host", "This computer does not hold that agent's terminal", status=409)
    row = reader.query_one(
        "SELECT l.session, l.pane, l.revision, l.host_id, l.kind FROM agent_lanes l"
        " JOIN hosts h ON h.id = l.host_id"
        " WHERE l.agent_id = ? AND l.lifecycle = 'fixed' AND l.host_id = ?"
        " AND l.pane IS NOT NULL AND h.disabled = 0 AND h.label <> ?",
        (agent, polling_host, FOLDERS_ONLY_LABEL),
    )
    if row is None:
        raise ApiError("no_host", "This computer does not hold that agent's terminal", status=409)
    return dict(row)
