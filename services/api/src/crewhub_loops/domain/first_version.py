"""CL-853: the owner gives one project the first version of its roles.

A program of before the project roles makes a project without any role row. Nothing adds them later,
so with the roles in force nobody but an admin can work in it. This step repairs that, one project
at a time: a preview, a reason, and a confirmation bound to what was shown. Nothing starts it by
itself.

* It is the first filling, for one project: the same comparison, the same refusal when anybody
  would lose something (`project_access_seed.require_lossless`) and the same rows.
* Only for a project that has nothing at all (`project_access.without_history`). A history that is
  half or wrong is refused.
* What a person decided is not undone here. Somebody who was ever restricted gets nothing, and a
  role that was taken away by hand in any project is not given. The preview names them, with what
  they cannot do and how an admin gives it back. That is only ever a role an admin CAN give by
  hand. What an agent holds because of what it is follows from what it is now.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.cli_logins import session_alive
from crewhub_loops.auth.permission_roles import ORDINARY_ROLES
from crewhub_loops.domain import (
    audit,
    lead_triage,
    project_access,
    project_access_seed,
    project_access_standing,
    role_changes,
)
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.permission_preview import comparison_version
from crewhub_loops.domain.project_access_preview import Grant, PrincipalPreview, Project
from crewhub_loops.domain.projects import get_project
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.ids import new_id
from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:
    from crewhub_loops.api.state import AppState
    from crewhub_loops.auth.deps import Principal

AUDIT = "project-access.first-version"
_ORDINARY = frozenset(role.id for role in ORDINARY_ROLES)
_FROM_AN_OLDER_VERSION = (
    "An older version of this program made this project after the roles were filled in. So the"
    " installation was put back to that version for a while. Whoever deploys must know that."
)


@dataclass(frozen=True)
class Shown:
    body: dict[str, Any]
    grants: tuple[Grant, ...]


def _taken_by_hand(reader: Reader) -> dict[str, set[str]]:
    """Per account the ordinary roles that a person took away in some project and that it did not
    get back there. An ending that followed from the account itself (another lead, an ended
    membership) is no such decision."""
    taken: dict[str, set[str]] = {}
    for row in reader.query(
        "SELECT DISTINCT r.principal_id, r.role FROM project_roles r"
        " JOIN project_access_revisions v ON v.project_id = r.project_id AND v.revision = r.to_rev"
        " WHERE v.plan_kind NOT IN ('compat', 'lead_triage') AND NOT EXISTS ("
        "SELECT 1 FROM project_roles now WHERE now.project_id = r.project_id"
        " AND now.principal_id = r.principal_id AND now.role = r.role AND now.to_rev IS NULL)"
    ):
        if row["role"] in _ORDINARY:
            taken.setdefault(str(row["principal_id"]), set()).add(str(row["role"]))
    return taken


def _left_out(
    person: PrincipalPreview, project: Project, restricted: set[str], taken: dict[str, set[str]]
) -> tuple[str, set[str]] | None:
    """Why this account does not get all that it would get by what it is, and which roles."""
    mapped = {grant.role for grant in person.proposed}
    who = person.principal_id
    if mapped and who in restricted:
        return "was_restricted", mapped
    lost = taken.get(who, set())
    if not lost & mapped:
        return None
    # A person gets nothing here then. An agent keeps what follows from what it is: nobody could
    # give it that back by hand.
    return "role_taken", mapped if person.kinds == ("member",) else lost & mapped


def _cannot(
    project: Project, person: PrincipalPreview, kept: tuple[Grant, ...]
) -> list[dict[str, Any]]:
    (standing,) = (s for s in project.standings if s.principal.id == person.principal_id)
    # no status rules of its own: they are a later version of the roles, and this project has none
    compared, _ = role_changes._compare(
        standing,
        person.principal_id == project.lead_id,
        person.owner,
        project.project_id,
        person.proposed,
        kept,
        project.contents,
    )
    rank = role_changes._RANK
    return [
        {key: action[key] for key in ("id", "name", "summary", "more", "after")}
        for action in compared
        if rank[action["after"]] < rank[action["now"]]
    ]


def _say_who_stops_it(
    reader: Reader,
    project: sqlite3.Row,
    people: tuple[PrincipalPreview, ...],
    names: dict[str, str],
) -> None:
    """Somebody's rights would change, so nothing is given. The owner reads who it is. An agent that
    is no member would lose what it could write here: that is no fault, and a membership solves it.
    Switching the agent off does not: the step counts what an account can do when it is back."""
    changed: dict[str, bool] = {}  # who, and whether every change is a loss
    for p in people:
        rows = [
            row
            for row in (*p.actions, *p.transitions)
            if not (row.planned or row.new or row.delta == "same")
        ]
        if rows:
            changed[p.principal_id] = all(row.delta == "loss" for row in rows)
    if not changed:
        return
    inside = {
        str(r["agent_id"])
        for r in reader.query(
            "SELECT agent_id FROM agent_projects WHERE project_id = ?", (project["id"],)
        )
    } | {str(project["lead_id"])}
    agents = {str(r["principal_id"]) for r in reader.query("SELECT principal_id FROM agents")}
    outside = {who for who, loses in changed.items() if loses and who in agents - inside}
    others = sorted(names[p] for p in changed.keys() - outside)
    one, text = len(outside) == 1, ""
    if outside:
        text = (
            f"{', '.join(sorted(names[p] for p in outside))} {'is' if one else 'are'} not a member"
            f" of {project['name']} but could write there, and would lose that with the roles. "
        )
    if others:
        text += (
            f"{', '.join(others)} would {'also ' if outside else ''}get other rights in"
            f" {project['name']} than before, and a membership does not solve that. "
        )
    text += "So nothing is given yet."
    if outside:
        text += (
            f" Make {'this agent a member' if one else 'these agents members'} of the project first"
            + (" (restore the project before that)." if project["archived_at"] else ".")
        )
    raise ApiError(
        "conflict", text, {"reason": "rights_would_change" if others else "agent_not_member"}
    )


def _give_back(*, disabled: bool, archived: bool) -> str:
    first = (["restore the project"] if archived else []) + (
        ["switch the account on"] if disabled else []
    )
    return (
        "After this step an admin can give these roles by hand, in the settings of the project"
        " under Roles" + (f" (first {' and '.join(first)})." if first else ".")
    )


def preview(reader: Reader, slug: str, *, caller: Principal, owner_user_id: str) -> Shown:
    """Who gets which role, who is left out and why, and the hash. Nothing is written."""
    try:
        snapshot = project_access_standing.owner_snapshot(reader, caller, owner_user_id)
    except ValueError:
        raise ApiError(
            "conflict",
            "The stored roles of a project do not fit together, so nothing is given here",
            {"reason": "unavailable"},
        ) from None
    row = get_project(reader, slug)
    project_id = str(row["id"])
    if snapshot.state == "unseeded":
        raise ApiError(
            "conflict",
            "The roles of this installation are not filled in yet",
            {"reason": "unseeded"},
        )
    project = next((p for p in snapshot.missing if p.project_id == project_id), None)
    if project is None:
        raise ApiError(
            "conflict",
            f"The project {row['slug']} has a first version of its roles already",
            {"reason": "has_first_version"},
        )
    # Compared as the first filling does: what everybody may do by the rules of before the roles.
    alone = replace(snapshot, state="unseeded", projects=(project,), missing=())
    try:
        report = alone.report(retain_agent_work=False)
    except ValueError:
        raise ApiError(
            "conflict", "This access comparison is unavailable", {"reason": "unavailable"}
        ) from None
    names = {
        str(p["id"]): str(p["display_name"])
        for p in reader.query("SELECT id, display_name FROM principals")
    }
    _say_who_stops_it(reader, row, report.projects[0].comparison.principals, names)
    project_access_seed.require_lossless(report)

    restricted = {
        str(p["principal_id"])
        for p in reader.query(
            "SELECT DISTINCT principal_id FROM restriction_events WHERE event = 'set'"
        )
    }
    now_restricted = set(project_access.restricted_ids(reader))
    taken = _taken_by_hand(reader)
    grants: list[Grant] = []
    getting, left_out, nothing = [], [], []
    for person in report.projects[0].comparison.principals:
        who = person.principal_id
        line = {"id": who, "displayName": names[who], "disabled": not person.enabled}
        if who in now_restricted:
            nothing.append(line)
        out = _left_out(person, project, restricted, taken)
        kept = tuple(g for g in person.proposed if out is None or g.role not in out[1])
        grants += kept
        if kept:
            getting.append(
                {**line, "kinds": list(person.kinds), "roles": sorted({g.role for g in kept})}
            )
        if out is not None:
            reason, roles = out
            left_out.append(
                {
                    **line,
                    "reason": reason,
                    "roles": sorted(roles),
                    "cannot": _cannot(project, person, kept),
                    "giveBack": _give_back(disabled=not person.enabled, archived=project.archived),
                }
            )
    body: dict[str, Any] = {
        "projectId": project_id,
        "slug": str(row["slug"]),
        "name": str(row["name"]),
        "archived": project.archived,
        "createdAt": str(row["created_at"]),
        "olderVersion": _FROM_AN_OLDER_VERSION,
        "state": snapshot.state,
        "inForce": project_access.in_force(reader),
        "accounts": getting,
        "leftOut": left_out,
        "restricted": nothing,
    }
    version = comparison_version(report, None, owner_id=caller.id)
    hashed = json.dumps({**body, "version": version}, sort_keys=True, separators=(",", ":"))
    return Shown({**body, "hash": hashlib.sha256(hashed.encode()).hexdigest()}, tuple(grants))


def apply(
    app: AppState, slug: str, *, caller: Principal, session: str, reason: str, expected_hash: str
) -> dict[str, Any]:
    """The first version, in one transaction, when the preview is still what it was. `session` is
    the stored hash of the owner's browser session: it must be alive in the transaction too."""
    committed = False

    def acknowledge() -> None:
        nonlocal committed
        committed = True

    operation = new_id("op_")
    with write_tx(app.db, app.bus, after_commit=acknowledge) as tx:
        tx.assert_not_frozen(caller.id)
        if session_alive(tx.conn, session, caller.id) is None:
            raise ApiError(
                "unauthenticated", "Your session has ended: sign in again", {"reason": "session"}
            )
        shown = preview(tx, slug, caller=caller, owner_user_id=app.settings.owner_user_id)
        body = shown.body
        if body["hash"] != expected_hash:
            raise ApiError(
                "stale",
                "Something changed since the preview: look at it again",
                {"reason": "stale"},
            )
        # The kind of a new project: the database keeps `seed` for the first filling itself.
        granted = project_access_seed._first_revision(
            tx,
            body["projectId"],
            operation=operation,
            kind="new_project",
            actor_id=caller.id,
            saved=now_iso(),
            grants=shown.grants,
            note=f"First version, given by the owner: {reason}",
            action=project_access_seed.FIRST_ROLES,
        )
        lead_triage.follow(
            tx,
            body["projectId"],
            actor_id=caller.id,
            trigger="first_version",
            action=project_access_seed.FIRST_ROLES,
        )
        audit.record(
            tx,
            actor_id=caller.id,
            action=AUDIT,
            target_id=operation,
            outcome="given",
            evidence={
                "projectSlug": body["slug"],
                "granted": granted,
                "leftOut": len(body["leftOut"]),
                "state": body["state"],
            },
        )
    # A commit guard may drop the entire transaction without raising to this caller.
    if not committed:
        raise ApiError("conflict", "The first version of the roles was not committed")
    return {
        "projectId": body["projectId"],
        "slug": body["slug"],
        "operationId": operation,
        "revision": 1,
        "granted": granted,
        "leftOut": [person["id"] for person in body["leftOut"]],
        "inForce": body["inForce"],
    }
