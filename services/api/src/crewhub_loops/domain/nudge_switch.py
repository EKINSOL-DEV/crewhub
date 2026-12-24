"""The ONE reading of the `watchdog_nudge` switch (CL-859 W2).

Whether the watchdog may tell a lead anything about a project's tickets is decided here and nowhere
else: the tick (a snapshot of every project, once per tick), the send-time check of a queued nudge
and the Planned notices all ask this module. Only the literal JSON `true` is on; no row, `false`,
`null` and any other stored value are off (fail closed: the API writes only booleans for this
switch, so only a hand-edited row can hold anything else). A later slice moves the reading to the
feature-state table in THIS file, nowhere else."""

import json

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.features import WATCHDOG_NUDGE

# CL-859: an admin removed the plugin for the whole installation (`builtin_plugins.set_removed`): no
# project is nudged from that moment, whatever its switch says; the switch itself is kept
NOT_REMOVED = (
    "NOT EXISTS (SELECT 1 FROM bundled_removals"
    " WHERE plugin_id = 'watchdog-nudge' AND restored_at IS NULL)"
)


def _switched_on(value: object) -> bool:
    return json.loads(str(value)) is True


def on_sql(column: str) -> str:
    """The same rule as `_switched_on`, as a SQL condition on a column that holds the stored JSON:
    on only for the literal `true` (`json_type` is `'true'`). The one definition for a query that
    must read the switch in the SAME statement as what it selects (the Planned members), so a
    switch-off and a move in between cannot give a set no single moment ever held."""
    return f"(json_type({column}) = 'true' AND {NOT_REMOVED})"


def intervenes(reader: Reader, project_id: str) -> bool:
    """The project switched `watchdog_nudge` on (default off: no row = off)."""
    row = reader.query_one(
        "SELECT value FROM project_features WHERE key = ? AND project_id = ?"  # noqa: S608 - a constant
        " AND " + NOT_REMOVED,
        (WATCHDOG_NUDGE, project_id),
    )
    return row is not None and _switched_on(row["value"])


def intervening_projects(reader: Reader) -> set[str]:
    """`intervenes` for every project at once: one tick's snapshot (one query, same reading)."""
    return {
        str(r["project_id"])
        for r in reader.query(
            "SELECT project_id, value FROM project_features WHERE key = ?"  # noqa: S608
            " AND " + NOT_REMOVED,
            (WATCHDOG_NUDGE,),
        )
        if _switched_on(r["value"])
    }
