"""CL-853 S2: the stored project access and its three states, READ ONLY at this slice.

The installation is in one of three states (§2.9), derived from a stored FACT, never cached:

* `unseeded`: the seed's row (`project_access_seed`) does not exist. NOBODY writes a revision or a
  role row (the database refuses every revision); the boundary and today's guards alone decide.
  This is the state of every installation at S2.
* `seeded`: the seed (S5) wrote its row, and revision 1 of every project that existed then (none
  on an empty installation); revisions are written, enforcement is off.
* `active`: seeded, and the `roles_enforced` installation switch (S6's migration) is on.

The switch can also be UNREADABLE (`SwitchUnreadableError`), which is never off. A write that asks
the roles is then refused, except for an admin in their own web session; Intake is closed; taking
access away goes on.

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
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import caller, role_counts
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx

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


class SwitchUnreadableError(ApiError):
    """Whether the roles are on cannot be read, and that is never "off"."""

    def __init__(self) -> None:
        super().__init__(
            "roles_switch_unreadable",
            "crewhub cannot read whether the project roles are on, so nothing was saved."
            " Tell an admin of crewhub.",
        )


def _switch(reader: Reader) -> tuple[bool | None, Position]:
    """THE one reading of the switch: are the roles filled in, and where does it stand. No row, or
    exactly `false`, is off. Any other value than `true` and `"log"` is unreadable, and so are
    those two without the filled-in roles. A stored `false` is off also when nobody can read
    whether the roles were filled in: that answer is then None, and never no."""
    try:
        return _read_switch(reader)
    except SwitchUnreadableError:
        role_counts.gap("switch")  # whoever asks now is not asked about the roles
        raise


def _read_switch(reader: Reader) -> tuple[bool | None, Position]:
    try:
        row = reader.query_one(
            "SELECT (SELECT 1 FROM project_access_seed) AS filled,"
            " (SELECT value FROM global_features WHERE key = ?) AS value",
            (ENFORCED_KEY,),
        )
        assert row is not None
        filled = row["filled"] is not None
        value = False if row["value"] is None else json.loads(str(row["value"]))
    except sqlite3.Error as exc:
        if _says_off(reader):
            return None, "off"
        raise SwitchUnreadableError from exc
    except ValueError as exc:
        raise SwitchUnreadableError from exc
    if value is False:
        return filled, "off"
    if filled and value is True:
        return filled, "on"
    if filled and value == "log":
        return filled, "log"
    raise SwitchUnreadableError


def ended(tx: Tx) -> bool:
    """SQLite itself ended the transaction: nothing of it is saved, and nothing can go on in it."""
    return not tx.conn.in_transaction


def _says_off(reader: Reader) -> bool:
    """Is `false` really stored? No row is not enough here. A transaction that SQLite ended is no
    place to go on in, so the answer there is no."""
    if isinstance(reader, Tx) and ended(reader):
        return False
    try:
        row = reader.query_one("SELECT value FROM global_features WHERE key = ?", (ENFORCED_KEY,))
    except sqlite3.Error:
        return False
    return row is not None and row["value"] == "false"


def access_state(reader: Reader) -> State:
    """The installation's state. `log` is `seeded`: it judges and refuses nothing. Raises
    `SwitchUnreadableError`, also when only the filling cannot be read."""
    filled, position = _switch(reader)
    if filled is None:
        raise SwitchUnreadableError
    return "unseeded" if not filled else "active" if position == "on" else "seeded"


def position(reader: Reader) -> Position:
    """Where the switch of the roles stands. Raises `SwitchUnreadableError`."""
    return _switch(reader)[1]


def readable(reader: Reader) -> bool:
    """Can the switch be read? For who only asks: nothing is noted in the counts."""
    try:
        _read_switch(reader)
    except SwitchUnreadableError:
        return False
    return True


def position_or_none(reader: Reader) -> Position | None:
    """`position` for a page and for a record of what stood there: None when it cannot be read."""
    try:
        return position(reader)
    except SwitchUnreadableError:
        return None


def position_for(tx: Tx, actor_id: str) -> Position:
    """`position` for a write that asks the roles. Unreadable refuses it, except for an admin in
    their own web session: today's checks alone decide then, so that they can put it right."""
    try:
        return position(tx)
    except SwitchUnreadableError:
        # a transaction that SQLite ended is no place to go on in
        if tx.conn.in_transaction and _admin_in_session(tx, actor_id):
            return "off"
        raise


def _admin_in_session(tx: Tx, actor_id: str) -> bool:
    from crewhub_loops.domain import agent_access  # noqa: PLC0415 - import cycle

    who = caller.current.get()
    return (
        who is not None
        and who.id == actor_id
        and who.kind == "user"
        and who.via == "session"
        and who.bound_user is None
        and agent_access.is_human_admin(tx, actor_id)
    )


def surely_on(reader: Reader) -> bool:
    """For what is closed unless the roles are on (Intake): unreadable is closed."""
    try:
        return position(reader) == "on"
    except SwitchUnreadableError:
        return False


def is_seeded(reader: Reader) -> bool:
    """Were the roles filled in? That is not the switch: taking access away asks only this, so it
    works also while the switch cannot be read."""
    return reader.query_one("SELECT 1 FROM project_access_seed") is not None


def in_force(reader: Reader) -> bool | None:
    """For a page of an admin: are the roles on? None: that cannot be read, and the page says so."""
    try:
        return position(reader) == "on"
    except SwitchUnreadableError:
        return None


def stored_state(reader: Reader) -> State:
    """`access_state` for a page of an admin, and for what works out the rows: it decides about no
    write, so an unreadable switch leaves what is stored. The Dashboard tells the admin."""
    try:
        return access_state(reader)
    except SwitchUnreadableError:
        return "seeded" if is_seeded(reader) else "unseeded"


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
    if not is_seeded(reader):
        raise ApiError(
            "conflict",
            "Project access is not seeded yet: nothing is written",
            {"state": "unseeded"},
        )
    return stored_state(reader)


def writes_access_rows(reader: Reader) -> bool:
    """The first check of a writer that SILENTLY WRITES NOTHING while unseeded (a membership
    change, a conversion, a new project or person, a demotion): False while unseeded, and the
    writer then writes no revision and no role row (the database would refuse them anyway)."""
    return is_seeded(reader)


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


def _role_rows(found: Iterable[sqlite3.Row]) -> list[RoleRow]:
    return [
        RoleRow(str(r["principal_id"]), str(r["role"]), str(r["source"]), int(r["from_rev"]))
        for r in found
    ]


def live_roles(reader: Reader, project_id: str) -> list[RoleRow]:
    """The project's live role rows (the effective set is their union over the sources)."""
    return _role_rows(
        reader.query(
            "SELECT principal_id, role, source, from_rev FROM project_roles"
            " WHERE project_id = ? AND to_rev IS NULL ORDER BY principal_id, role, source",
            (project_id,),
        )
    )


def live_roles_of(reader: Reader, principal_id: str, project_id: str) -> list[RoleRow]:
    """Those of one account: there can be thousands of others. A function of its own, so a name
    that was forgotten never gives everybody's: without one, or with an empty one, it is none."""
    return _role_rows(
        reader.query(
            "SELECT principal_id, role, source, from_rev FROM project_roles"
            " WHERE project_id = ? AND principal_id = ? AND to_rev IS NULL ORDER BY role, source",
            (project_id, principal_id),
        )
    )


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
