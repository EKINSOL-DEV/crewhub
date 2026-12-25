"""CL-853: what stands in the way of the first filling of the project roles.

One answer for two askers: the owner's comparison names all of it, and the filling itself refuses on
the same list. Nothing here writes. A fact that cannot be read is an obstacle of its own
(`unreadable`), never "nothing in the way", and it does not hide the other ones.

Not here: a comparison that cannot be made at all. Both askers refuse then and say so.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.permission_roles import ORDINARY_ROLES
from crewhub_loops.contracts.permission_preview import ObstacleKind
from crewhub_loops.domain import filling_open, project_access
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import not_frozen

if TYPE_CHECKING:
    from crewhub_loops.domain.project_access_standing import Report

log = logging.getLogger(__name__)
_ORDINARY = frozenset(r.id for r in ORDINARY_ROLES)
# What only the filling itself needs: it writes its lines there, looks at the session, or a trigger
# of a line reads it. The comparison would not miss them.
_RECORD = (
    "sessions",
    "events",
    "audit_entries",
    "tickets",
    "delegations",
    "agent_actions",
    "project_own_role_actions",
    "external_agent_limits",
)


@dataclass(frozen=True)
class Obstacle:
    kind: ObstacleKind
    unreadable: bool = False
    projects: tuple[str, ...] = ()  # the slugs, in order
    # `rights`: accounts per project whose rights would change. Of those, the ones that are not at
    # work now: they would miss it on the day the account or the project comes back.
    changed: int = 0
    disabled: int = 0
    archived: int = 0
    sentences: tuple[str, ...] = ()  # `not_ready`: what people still have to do


def of_installation(reader: Reader, caller_id: str) -> tuple[Obstacle, ...]:
    """The facts beside the comparison. Read them in the same transaction as its snapshot."""
    found = [_frozen(reader, caller_id)]
    if project_access.is_seeded(reader):
        found.append(Obstacle("filled"))  # done: where Intake and the switch stand is no matter now
    else:
        found += [_not_ready(), _switch(reader), *_intake(reader), _record(reader)]
    return tuple(o for o in found if o is not None)


def _not_ready() -> Obstacle | None:
    left = tuple(line.sentence for line in filling_open.OPEN)
    return Obstacle("not_ready", sentences=left) if left else None


def _frozen(reader: Reader, caller_id: str) -> Obstacle | None:
    try:
        not_frozen(reader, caller_id)
    except ApiError:
        return Obstacle("frozen")
    except (sqlite3.Error, ValueError, AttributeError, TypeError):
        log.exception("Whether an identity is being migrated could not be read")
        return Obstacle("frozen", unreadable=True)
    return None


def _switch(reader: Reader) -> Obstacle | None:
    """Before the filling only no row and `false` are off, whatever else is stored."""
    try:
        row = reader.query_one(
            "SELECT value FROM global_features WHERE key = ?", (project_access.ENFORCED_KEY,)
        )
        value = False if row is None else json.loads(str(row["value"]))
    except (sqlite3.Error, ValueError):
        log.exception("Whether the project roles are on could not be read")
        return Obstacle("switch", unreadable=True)
    if value is False:
        return None
    return Obstacle("switch", unreadable=value is not True and value != "log")


def _intake(reader: Reader) -> list[Obstacle]:
    """The lead's triage role follows Intake from the first version on. A project with Intake on
    would start without it, so Intake goes off first. An archived project gets the role when it is
    restored."""
    from crewhub_loops.domain import lead_triage  # noqa: PLC0415 - it leads back to the filling

    on, unread = [], []
    for project in reader.query(
        "SELECT id, slug FROM projects WHERE archived_at IS NULL ORDER BY slug"
    ):
        try:
            if lead_triage.intake_is_on(reader, str(project["id"])):
                on.append(str(project["slug"]))
        except Exception:
            log.exception("Whether Intake is on in project %s could not be read", project["id"])
            unread.append(str(project["slug"]))
    return ([Obstacle("intake", projects=tuple(on))] if on else []) + (
        [Obstacle("intake", unreadable=True, projects=tuple(unread))] if unread else []
    )


def _record(reader: Reader) -> Obstacle | None:
    try:
        for table in _RECORD:
            reader.query_one(f"SELECT * FROM {table} LIMIT 1")  # noqa: S608 - names of our own
    except sqlite3.Error:
        log.exception("What the first filling has to write down in could not be read")
        return Obstacle("record", unreadable=True)
    return None


def of_report(report: Report) -> tuple[Obstacle, ...]:
    """Nobody loses anything and nobody gets an unexpected role, or nothing is written."""
    same: dict[int, bool] = {}
    changed = disabled = archived = 0
    projects, unexpected = [], []
    for project in report.projects:
        before = changed
        odd = False
        for person in project.comparison.principals:
            # Include conditional and author-only losses. Planned actions have no
            # route. A new one has no old rule: the comparison names those apart (`newActions`).
            # The comparison shares immutable tuples for identical standings.
            both = (person.actions, person.transitions)
            for rows in both:
                if id(rows) not in same:
                    same[id(rows)] = all(
                        row.planned or row.new or row.delta == "same" for row in rows
                    )
            if not all(same[id(rows)] for rows in both):
                changed += 1
                disabled += not person.enabled
                archived += project.comparison.archived
            source = "standard" if person.kinds == ("member",) else "legacy"
            odd = odd or any(
                grant.principal_id != person.principal_id
                or grant.role not in _ORDINARY
                or grant.source != source
                for grant in person.proposed
            )
        if changed > before:
            projects.append(project.slug)
        if odd:
            unexpected.append(project.slug)
    found = []
    if unexpected:
        found.append(Obstacle("mapping", projects=tuple(unexpected)))
    if changed:
        found.append(Obstacle("rights", False, tuple(projects), changed, disabled, archived))
    return tuple(found)


def refuse(found: tuple[Obstacle, ...]) -> None:
    """The filling stops at the first of them."""
    if found:
        raise _refusal(found[0])


def _refusal(first: Obstacle) -> ApiError:
    names = ", ".join(first.projects)
    if first.kind == "frozen":
        if first.unreadable:
            return ApiError("conflict", "It cannot be read whether this identity is being migrated")
        return ApiError("identity_frozen", "This identity is being migrated", status=409)
    if first.kind == "filled":
        return ApiError("conflict", "Project access is already initialized")
    if first.kind == "not_ready":
        return ApiError(
            "conflict",
            " ".join(("The project roles cannot be filled in yet.", *first.sentences)),
            {"reason": "filling_not_ready", "missing": list(first.sentences)},
        )
    if first.kind == "switch":
        if first.unreadable:
            return ApiError("conflict", "It cannot be read whether role enforcement is off")
        return ApiError("conflict", "Role enforcement must be off before initialization")
    if first.kind == "intake":
        if first.unreadable:
            return ApiError(
                "conflict",
                f"It cannot be read whether Intake is on in: {names}",
                {"reason": "intake_unreadable", "projects": list(first.projects)},
            )
        return ApiError(
            "conflict",
            f"Switch Intake off first in: {names}",
            {"reason": "intake_on", "projects": list(first.projects)},
        )
    if first.kind == "record":
        return ApiError("conflict", "The lists in which this is written down cannot be read")
    if first.kind == "mapping":
        return ApiError("conflict", "Unexpected role in the standard mapping")
    return ApiError(
        "conflict",
        "The mapping would change existing project access",
        {
            "changed": first.changed,
            "disabled": first.disabled,
            "archivedProject": first.archived,
        },
    )
