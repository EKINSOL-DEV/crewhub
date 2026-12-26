"""CL-917: THE one place that says which roles an account may use in a project, now.

A stored role alone allows nothing. The account must still be active, and its standing must still
carry the role. So when access was taken away but the role rows could not be ended (that fault
never stops the taking away), the leftover rows give nothing. A role with source:

* `standard` or `legacy` (the ordinary mapping): only while the mapping gives it today;
* `admin` (given by hand) to an agent: while it is a member or the lead of this project, or an
  operator or a router, whose work is not bound to one project;
* `admin` or `conversion` to a person: while the account is active;
* `auto` (lead triage): only the lead of this project.

A role given by hand must also stand in `BY_HAND` for that kind of account: a person never holds
one of the two roles for agents. A restricted person can only hold Intake. What a role contains is
the project's own (`role_contents`). Doubt or a read error means no roles. Whether the new rules
are on, and whether the project is archived, stays with the caller. `scripts/check_role_readers.py`
refuses every other place that reads the roles.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from crewhub_loops.auth import caller
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.permission_check import caller_kinds
from crewhub_loops.auth.permission_roles import INTAKE, LEAD_TRIAGE, ROLES, Role
from crewhub_loops.db.connection import Database
from crewhub_loops.db.reading import ReadTx
from crewhub_loops.domain import project_access, role_contents
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.project_access_preview import Standing, mapped_grants
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import to_iso, utcnow

log = logging.getLogger(__name__)

# Which roles count when they were given by hand or at a conversion, written out per kind of
# account: a new role counts for nobody until it stands here. `held_roles` narrows this further.
BY_HAND: dict[str, frozenset[str]] = {
    "user": frozenset(
        {
            "viewer",
            "contributor",
            "planner",
            "reviewer",
            "project_admin",
            "intake",
            "triager",
            "sensitive_reviewer",
        }
    ),
    "agent": frozenset(
        {
            "viewer",
            "contributor",
            "planner",
            "reviewer",
            "project_admin",
            "intake",
            "triager",
            "sensitive_reviewer",
            "lead_triage",
            "lead_agent",
            "kept_agent_work",
        }
    ),
}


@dataclass(frozen=True)
class Here:
    """What an account is in one project. `carried`: per source, the roles that count for it now."""

    enabled: bool
    source: str  # of the roles that the mapping gives this account
    mapped: frozenset[str]
    carried: dict[str, frozenset[str]]
    restricted: bool


def _standing(reader: Reader, principal_id: str, project_id: str) -> tuple[Standing, bool] | None:
    """The account's standing here and whether it leads the project; None for an account without
    exactly the record of its own kind."""
    row = reader.query_one(
        "SELECT p.kind, u.role AS person_role, u.disabled AS person_disabled,"
        " a.role AS agent_role, a.disabled AS agent_disabled, a.successor_id, a.is_operator,"
        " a.is_builder_reader, a.reader, a.viewer, a.external, a.is_crewhub_lead,"
        " (SELECT lead_id FROM projects WHERE id = ?) AS lead_id"
        " FROM principals p LEFT JOIN users u ON u.principal_id = p.id"
        " LEFT JOIN agents a ON a.principal_id = p.id WHERE p.id = ?",
        (project_id, principal_id),
    )
    if row is None or row["lead_id"] is None:
        return None
    person, agent = row["person_role"] is not None, row["agent_role"] is not None
    if person == agent or row["kind"] != ("user" if person else "agent"):
        return None  # no record, both, or the record of the other kind
    if person:
        who = Principal(
            principal_id,
            "user",
            "",
            "session",
            role=row["person_role"],
            restricted=project_access.is_restricted(reader, principal_id),
        )
        return Standing(who, row["person_disabled"] == 0, False, False), False
    # only for an agent: a fault in these two keeps no person from working
    more = reader.query(
        "SELECT EXISTS (SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?)"
        " AS member,"
        " EXISTS (SELECT 1 FROM agent_rights WHERE agent_id = ? AND \"right\" = 'project_admin'"
        " AND revoked_at IS NULL AND (project_id = ? OR project_id IS NULL)) AS admin_right",
        (principal_id, project_id, principal_id, project_id),
    )[0]
    who = Principal(
        principal_id,
        "agent",
        "",
        "key",
        agent_role=row["agent_role"],
        operator=bool(row["is_operator"]),
        builder_reader=bool(row["is_builder_reader"]),
        reader=bool(row["reader"]),
        viewer=bool(row["viewer"]),
    )
    standing = Standing(
        who,
        row["agent_disabled"] == 0 and row["successor_id"] is None,
        bool(more["member"]),
        bool(more["admin_right"]),
        external=bool(row["external"]),
        installation_lead=bool(row["is_crewhub_lead"]),
    )
    return standing, row["lead_id"] == principal_id


def here(reader: Reader, principal_id: str, project_id: str) -> Here | None:
    """The one calculation for the roles that count and for the roles that are written at a change
    of standing (`restriction.roles_given`), so the two never differ. A disabled account keeps its
    mapping; it only may not use it."""
    found = _standing(reader, principal_id, project_id)
    if found is None:
        return None
    standing, leads = found
    kinds = caller_kinds(standing.principal, designated_lead=leads)
    mapped = frozenset(grant.role for grant in mapped_grants(standing, kinds))
    by_hand, none = BY_HAND[standing.principal.kind], frozenset[str]()
    person = standing.principal.kind == "user"
    works_here = (
        person or standing.member or not {"designated_lead", "operator", "router"}.isdisjoint(kinds)
    )
    carried = {
        "standard": mapped,
        "legacy": mapped,
        "admin": by_hand if works_here else none,
        "conversion": by_hand if person else none,
        "auto": frozenset({LEAD_TRIAGE.id}) if "designated_lead" in kinds else none,
    }
    return Here(
        standing.enabled,
        "standard" if person else "legacy",
        mapped,
        carried,
        standing.principal.restricted,
    )


def _held(reader: Reader, principal_id: str, project_id: str) -> tuple[Role, ...]:
    now = here(reader, principal_id, project_id)
    if now is None or not now.enabled:
        return ()
    held = {
        row.role
        for row in project_access.live_roles_of(reader, principal_id, project_id)
        if row.role in now.carried[row.source]
    }
    if LEAD_TRIAGE.id not in now.carried["auto"]:  # given by hand too: only for the lead here
        held.discard(LEAD_TRIAGE.id)
    if now.restricted:
        held &= {INTAKE.id}
    if held.isdisjoint(role_contents.EDITABLE):  # what these contain is the same everywhere
        return tuple(role for role in ROLES if role.id in held)
    return tuple(r for r in role_contents.in_project(reader, project_id).values() if r.id in held)


def kinds(tx: Tx | ReadTx, principal_id: str, project_id: str) -> tuple[str, ...]:
    """What the account is in this project. Nothing at all for an account that is none, or that is
    off: an admin needs no role, so no roles alone would not stop one. An agent that came in with
    its admin key is that key."""
    try:
        return _kinds(tx, principal_id, project_id)
    except Exception:
        _note(principal_id, project_id)
        raise


def _kinds(reader: Reader, principal_id: str, project_id: str) -> tuple[str, ...]:
    found = _standing(reader, principal_id, project_id)
    if found is None or not found[0].enabled:
        return ()
    if caller.by_admin_key(principal_id):
        return ("admin_key",)
    return caller_kinds(found[0].principal, designated_lead=found[1])


def roles_or_fault(tx: Tx | ReadTx, principal_id: str, project_id: str) -> tuple[Role, ...]:
    """`held_roles`, for whoever may not take roles that cannot be read for a no: the fault is
    raised. Ask it only when the answer needs a role."""
    try:
        return _held(tx, principal_id, project_id)
    except Exception:
        _note(principal_id, project_id)
        raise


def kinds_and_roles(
    tx: Tx, principal_id: str, project_id: str
) -> tuple[tuple[str, ...], tuple[Role, ...]]:
    """What the account is here and the roles it may use, from the same transaction, for a check
    that is about agents too: is it the lead HERE? A key holds no role."""
    what = kinds(tx, principal_id, project_id)
    if what in ((), ("admin_key",)):
        return what, ()
    return what, held_roles(tx, principal_id, project_id)


def _ended(tx: Tx) -> bool:
    return not tx.conn.in_transaction


def held_roles(reader: Tx | ReadTx, principal_id: str, project_id: str) -> tuple[Role, ...]:
    """The roles this account may use in this project now; none at any doubt. The caller passes
    the transaction (or the one read window) in which it also acts on the answer. A fault in the
    reading changes nothing in that transaction. Only when SQLite ended it is the fault raised: a
    caller that went on would write outside it."""
    if not isinstance(reader, Tx | ReadTx):  # the database itself: every read its own moment
        raise TypeError("held_roles needs a transaction or one read window")
    try:
        return _held(reader, principal_id, project_id)
    except Exception:
        if isinstance(reader, Tx) and _ended(reader):
            raise
        _note(principal_id, project_id)
        log.exception("The roles of %s in project %s could not be read", principal_id, project_id)
        return ()


def all_readable(reader: Tx | ReadTx) -> bool:
    """Can the roles be read in every project, for its lead and for a person? For whoever puts them
    in force. Archived projects count too: their roles are asked as well."""
    try:
        people = reader.query("SELECT principal_id FROM users WHERE disabled = 0 LIMIT 1")
        for project in reader.query("SELECT id, lead_id FROM projects"):
            for who in {str(project["lead_id"]), *(str(r["principal_id"]) for r in people)}:
                _kinds(reader, who, str(project["id"]))
                _held(reader, who, str(project["id"]))
            role_contents.in_project(reader, str(project["id"]))
    except Exception as exc:  # noqa: BLE001 - whatever it is, the roles cannot be read
        log.warning("The project roles cannot be read (%s)", type(exc).__name__)
        return False
    return True


# -- does the reading work at all (what an admin is told) ------------------------------------------

TRY_S = 60.0
# (account, project) whose roles could not be read when somebody needed them, and since when. The
# server tries exactly these again, so one odd row is not forgotten because the others are fine.
_failed: dict[tuple[str, str], datetime] = {}


def _note(principal_id: str, project_id: str) -> None:
    if len(_failed) < 100:
        _failed.setdefault((principal_id, project_id), utcnow())


class RoleWatch:
    """The server reads the roles itself, once a minute, so a fault is known also when nobody
    writes, and is over by itself when the reading works again. It allows and refuses nothing."""

    def __init__(self, db: Database, *, running: Callable[[], float] = time.monotonic) -> None:
        self._db, self._running = db, running
        self._next = running()
        self._since: datetime | None = None
        self._blind: datetime | None = None  # since when the switch itself cannot be read

    def tick(self) -> None:
        if self._running() >= self._next:
            self._next = self._running() + TRY_S
            self.look()

    def look(self) -> None:
        failed = dict(_failed)
        try:
            places = self._places()
        except project_access.SwitchUnreadableError as exc:
            self._lost(exc)
            return
        except Exception as exc:  # noqa: BLE001 - says nothing about the roles: what was known stays
            log.warning("the reading of the roles could not be tried (%s)", type(exc).__name__)
            return
        if self._blind is not None:
            log.error("It can be read again whether the project roles are on")
        self._blind = None
        works = self._all_read(places)
        still = {} if not places else {p: at for p, at in failed.items() if not self._reads(*p)}
        for pair in failed.keys() - still.keys():
            _failed.pop(pair, None)
        if works and not still:
            self._since = None
        elif self._since is None:
            self._since = min(still.values(), default=utcnow())

    def _lost(self, exc: project_access.SwitchUnreadableError) -> datetime:
        if self._blind is None:  # said once, not every minute
            self._blind = utcnow()
            why = "an unknown value" if exc.__cause__ is None else type(exc.__cause__).__name__
            log.error("It cannot be read whether the project roles are on (%s)", why)
        return self._blind

    def _places(self) -> list[tuple[str, set[str]]]:
        """Every project with whom to try it for; nothing while the roles are off."""
        with self._db.reading() as window:
            if project_access.position(window) == "off":
                return []
            # any person that is active: the rows of the project are read before its own are
            person = window.query("SELECT principal_id FROM users WHERE disabled = 0 LIMIT 1")
            projects = window.query("SELECT id, lead_id FROM projects WHERE archived_at IS NULL")
        people = {str(r["principal_id"]) for r in person}
        return [(str(p["id"]), {str(p["lead_id"])} | people) for p in projects]

    def _all_read(self, places: list[tuple[str, set[str]]]) -> bool:
        try:
            for project_id, people in places:
                with self._db.reading() as window:  # one each: nobody waits for all of them
                    for principal_id in people:
                        _held(window, principal_id, project_id)
                    role_contents.in_project(window, project_id)
        except Exception as exc:  # noqa: BLE001 - whatever it is, the roles cannot be read
            if self._since is None:
                log.exception("The project roles cannot be read (%s)", type(exc).__name__)
            return False
        return True

    def _reads(self, principal_id: str, project_id: str) -> bool:
        try:
            with self._db.reading() as window:
                _kinds(window, principal_id, project_id)
                _held(window, principal_id, project_id)
        except Exception:  # noqa: BLE001 - it was logged when it was needed
            return False
        return True

    def unreadable(self) -> dict[str, str] | None:
        """For an admin: since when, and what that does where the switch stands now."""
        try:
            with self._db.reading() as window:
                position = project_access.position(window)
        except project_access.SwitchUnreadableError as exc:
            return {"since": to_iso(self._lost(exc)), "position": "unreadable"}
        if self._since is None or position == "off":
            return None
        return {"since": to_iso(self._since), "position": position}
