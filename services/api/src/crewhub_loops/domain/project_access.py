"""CL-853 S2: the stored project access and its three states, READ ONLY at this slice.

The installation is in one of three states (§2.9), derived from the stored rows, never cached:

* `unseeded`: no access revision exists anywhere. NOBODY writes a revision or a role row; the
  boundary and today's guards alone decide. This is the state of every installation at S2.
* `seeded`: the seed (S4) wrote revision 1 everywhere; revisions are written, enforcement is off.
* `active`: seeded, and the `roles_enforced` installation switch (S6's migration) is on.

Nothing in this module writes. `require_seeded` is the one check a later writer of revisions or
role rows calls first, so a write in the UNSEEDED state fails closed. The tables are those of
migrations 115 and 116; their triggers keep them append-only by every key.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.common import Reader

State = Literal["unseeded", "seeded", "active"]
STATES: tuple[State, ...] = ("unseeded", "seeded", "active")
ENFORCED_KEY = "roles_enforced"  # the installation switch S6 adds (a `global_features` row)


@dataclass(frozen=True)
class Revision:
    revision: int
    operation_id: str
    plan_kind: str
    saved_by: str
    saved_at: str
    note: str


@dataclass(frozen=True)
class RoleRow:
    principal_id: str
    role: str
    source: str
    from_rev: int


def access_state(reader: Reader) -> State:
    """The installation's state. No revision anywhere is `unseeded`, whatever the switch says
    (enforcement without rows would refuse everything: S6's press refuses that itself). A switch
    value that is not exactly JSON `true` is off."""
    if reader.query_one("SELECT 1 FROM project_access_revisions LIMIT 1") is None:
        return "unseeded"
    row = reader.query_one("SELECT value FROM global_features WHERE key = ?", (ENFORCED_KEY,))
    try:
        on = row is not None and json.loads(str(row["value"])) is True
    except ValueError:
        on = False
    return "active" if on else "seeded"


def require_seeded(reader: Reader) -> State:
    """The first check of every writer of revisions or role rows (none before S4): refused while
    the installation is unseeded."""
    state = access_state(reader)
    if state == "unseeded":
        raise ApiError(
            "conflict", "Project access is not seeded yet: nothing is written", {"state": state}
        )
    return state


def revisions(reader: Reader, project_id: str) -> list[Revision]:
    """The project's access revisions, oldest first (none while unseeded)."""
    return [
        Revision(
            int(r["revision"]),
            str(r["operation_id"]),
            str(r["plan_kind"]),
            str(r["saved_by"]),
            str(r["saved_at"]),
            str(r["note"]),
        )
        for r in reader.query(
            "SELECT revision, operation_id, plan_kind, saved_by, saved_at, note"
            " FROM project_access_revisions WHERE project_id = ? ORDER BY revision",
            (project_id,),
        )
    ]


def live_roles(reader: Reader, project_id: str) -> list[RoleRow]:
    """The project's live role rows (the effective set is their union over the sources)."""
    return [
        RoleRow(str(r["principal_id"]), str(r["role"]), str(r["source"]), int(r["from_rev"]))
        for r in reader.query(
            "SELECT principal_id, role, source, from_rev FROM project_roles"
            " WHERE project_id = ? AND to_rev IS NULL ORDER BY principal_id, role, source",
            (project_id,),
        )
    ]


def restricted_ids(reader: Reader) -> list[str]:
    """The principals whose newest restriction event is `set` (none before S3 writes one)."""
    return [
        str(r["principal_id"])
        for r in reader.query(
            "SELECT e.principal_id FROM restriction_events e"
            " WHERE e.event = 'set' AND e.seq = (SELECT max(seq) FROM restriction_events"
            " WHERE principal_id = e.principal_id) ORDER BY e.principal_id"
        )
    ]


def last_restriction_seq(reader: Reader) -> int:
    """The newest restriction event's `seq`, 0 for none (the report's snapshot input)."""
    row = reader.query_one("SELECT coalesce(max(seq), 0) AS s FROM restriction_events")
    return int(row["s"]) if row is not None else 0
