"""The coordinator: the agent the system alerts and whose Inbox the quick-ask lands in (CL-43 O6a).

It is a role on an agent row (`agents.is_coordinator`, at most one), never a name in the code.
With no flagged agent it falls back to the crewhub lead; no agent is picked by its name (CL-104).
"""

from crewhub_loops.domain.common import Reader

_FLAGGED = (
    "SELECT principal_id FROM agents WHERE is_coordinator = 1 AND disabled = 0"
    " AND successor_id IS NULL"
)
_CREWHUB_LEAD = (
    "SELECT principal_id FROM agents WHERE is_crewhub_lead = 1 AND disabled = 0"
    " AND successor_id IS NULL"
)


def coordinator_id(reader: Reader) -> str | None:
    """The flagged enabled agent, else the crewhub lead, else None (a caller that alerts the
    coordinator then skips the alert)."""
    for sql, params in (
        (_FLAGGED, ()),
        (_CREWHUB_LEAD, ()),
    ):
        row = reader.query_one(sql, params)
        if row is not None:
            return str(row["principal_id"])
    return None
