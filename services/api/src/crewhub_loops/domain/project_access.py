"""CL-853 S2: the stored project access and its three states, READ ONLY at this slice.

The installation is in one of three states (§2.9), derived from a stored FACT, never cached:

* `unseeded`: the seed's row (`project_access_seed`) does not exist. NOBODY writes a revision or a
  role row (the database refuses every revision); the boundary and today's guards alone decide.
  This is the state of every installation at S2.
* `seeded`: the seed (S5) wrote its row, and revision 1 of every project that existed then (none
  on an empty installation); revisions are written, enforcement is off.
* `active`: seeded, and the `roles_enforced` installation switch (S6's migration) is on.

Nothing in this module writes. A later writer asks ONE of two questions first, so the choice is
made here and not by each writer:
* `require_seeded`: a writer that must REFUSE while unseeded (an admin save, a restore);
* `writes_access_rows`: a writer that SILENTLY WRITES NOTHING while unseeded (a membership change,
  a conversion, a new project or person, a demotion: §2.4, §2.9).
`is_restricted` is THE one place for "the person's newest restriction event is `set`". The tables
are those of migrations 115 and 116; their triggers keep them append-only by every key.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.common import Reader

State = Literal["unseeded", "seeded", "active"]
STATES: tuple[State, ...] = ("unseeded", "seeded", "active")
Position = Literal["off", "log", "on"]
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
    """The installation's state. Without the seed's row it is `unseeded`, whatever the switch says
    (enforcement without rows would refuse everything: S6's press refuses that itself). A switch
    value that is not exactly JSON `true` is off."""
    if reader.query_one("SELECT 1 FROM project_access_seed") is None:
        return "unseeded"
    row = reader.query_one("SELECT value FROM global_features WHERE key = ?", (ENFORCED_KEY,))
    try:
        on = row is not None and json.loads(str(row["value"])) is True
    except ValueError:
        on = False
    return "active" if on else "seeded"


def position(reader: Reader) -> Position:
    """Where the switch of the roles stands. `log` judges and refuses nothing: for `access_state`,
    and for an older version, it is the same as off. So is every value that is not known here."""
    row = reader.query_one(
        "SELECT value FROM global_features WHERE key = ?"
        " AND EXISTS (SELECT 1 FROM project_access_seed)",
        (ENFORCED_KEY,),
    )
    try:
        value = None if row is None else json.loads(str(row["value"]))
    except ValueError:
        value = None
    return "on" if value is True else "log" if value == "log" else "off"


def no_first_version(slug: str) -> ApiError:
    """The one refusal of a role in a project that nobody gave a first version of its roles."""
    return ApiError(
        "conflict",
        f"The project {slug} has no first version of its roles yet, so no role can be given in it",
        {"reason": "no_first_version", "project": slug},
    )


def without_history(reader: Reader) -> frozenset[str]:
    """THE one answer to "which projects have nothing at all": no revision and no role row, an
    ended one included. Once seeded only a program of before the project roles makes one. A history
    that is half or wrong is not in it: every reader refuses that."""
    return frozenset(
        str(row["id"])
        for row in reader.query(
            "SELECT id FROM projects p WHERE NOT EXISTS"
            " (SELECT 1 FROM project_access_revisions WHERE project_id = p.id)"
            " AND NOT EXISTS (SELECT 1 FROM project_roles WHERE project_id = p.id)"
        )
    )


def require_first_versions(reader: Reader) -> None:
    """For whoever puts the roles in force: not while a project has no first version of its roles,
    because then nobody but an admin could work in it."""
    missing = without_history(reader)
    if missing:
        slugs = [
            str(row["slug"])
            for row in reader.query("SELECT id, slug FROM projects ORDER BY slug")
            if row["id"] in missing
        ]
        raise ApiError(
            "conflict",
            f"These projects have no first version of their roles yet: {', '.join(slugs)}",
            {"reason": "no_first_version", "projects": slugs},
        )


def require_seeded(reader: Reader) -> State:
    """The first check of a writer that must REFUSE while unseeded (an admin save, a restore; none
    before S5): refused while the installation is unseeded."""
    state = access_state(reader)
    if state == "unseeded":
        raise ApiError(
            "conflict", "Project access is not seeded yet: nothing is written", {"state": state}
        )
    return state


def writes_access_rows(reader: Reader) -> bool:
    """The first check of a writer that SILENTLY WRITES NOTHING while unseeded (a membership
    change, a conversion, a new project or person, a demotion): False while unseeded, and the
    writer then writes no revision and no role row (the database would refuse them anyway)."""
    return access_state(reader) != "unseeded"


def is_restricted(reader: Reader, principal_id: str) -> bool:
    """THE one place for "restricted": the person's newest restriction event is `set`. One seek on
    `idx_restriction_events_principal`, uncached (S3 reads it on every request). With no event the
    person is not restricted."""
    row = reader.query_one(
        "SELECT event FROM restriction_events WHERE principal_id = ? ORDER BY seq DESC LIMIT 1",
        (principal_id,),
    )
    return row is not None and row["event"] == "set"


def restriction_seq(reader: Reader, principal_id: str) -> int:
    """The seq of the person's newest restriction event (0 with none): a preview's hash carries it,
    so a confirmation made before a whole restrict/convert cycle never applies after it."""
    row = reader.query_one(
        "SELECT seq FROM restriction_events WHERE principal_id = ? ORDER BY seq DESC LIMIT 1",
        (principal_id,),
    )
    return 0 if row is None else int(row["seq"])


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
