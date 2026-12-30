"""Read user and agent standings for the owner preview and a project's first mapping.

The caller comes from session authentication. Each subject in the report is inert input to
the role comparison. No credential lookup, authorization attempt or impersonation is needed.
An agent's ordinary standing says nothing about separately delegated credentials.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, cast, get_args

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.permission_check import caller_kinds
from crewhub_loops.contracts.permission_preview import BoundaryMode
from crewhub_loops.domain import agent_access, features, role_contents
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain import project_access_preview as model
from crewhub_loops.domain.common import Reader

if TYPE_CHECKING:
    import sqlite3

    from crewhub_loops.api.state import AppState


@dataclass(frozen=True)
class ProjectReport:
    slug: str
    revision: int | None
    retired_lead_id: str | None
    comparison: model.ProjectPreview


@dataclass(frozen=True)
class Report:
    state: access.State
    last_restriction_seq: int
    boundary_mode: BoundaryMode
    boundary_revision: int
    projects: tuple[ProjectReport, ...]
    # the slugs of the projects without a first version of their roles: not compared, never in order
    missing: tuple[str, ...]


@dataclass(frozen=True)
class ComparisonReports:
    ordinary: Report
    retained: Report


@dataclass(frozen=True)
class Snapshot:
    state: access.State
    last_restriction_seq: int
    boundary_mode: BoundaryMode
    boundary_revision: int
    owner: str
    projects: tuple[model.Project, ...]
    details: dict[str, tuple[str, int | None, str | None]]
    # Projects that have nothing at all although the installation is seeded (`without_history`).
    # They stand apart, so that the rest stays readable.
    missing: tuple[model.Project, ...] = ()

    def report(self, *, retain_agent_work: bool) -> Report:
        comparisons = model.preview(
            self.state,
            self.projects,
            owner_id=self.owner,
            retain_agent_work=retain_agent_work,
            boundary_on=self.boundary_mode == "on",
        )
        return self.describe(comparisons)

    def compare(self) -> ComparisonReports:
        """Compare ordinary and retained agent work on exactly the same project facts."""
        # The model rejects seeded or custom policies before either full report is built.
        retained = self.report(retain_agent_work=True)
        return ComparisonReports(self.report(retain_agent_work=False), retained)

    def describe(self, comparisons: tuple[model.ProjectPreview, ...]) -> Report:
        return Report(
            self.state,
            self.last_restriction_seq,
            self.boundary_mode,
            self.boundary_revision,
            tuple(ProjectReport(*self.details[p.project_id], p) for p in comparisons),
            tuple(sorted(self.details[p.project_id][0] for p in self.missing)),
        )


def _subjects(reader: Reader, *, strict: bool) -> tuple[model.Standing, ...]:
    """A principal without a user and an agent record cannot act: it is left out, so it never
    blocks the others. A session looks only for a user record and a key only for an agent record,
    never at the kind. So one with both records, or with the record of the other kind, can act and
    the owner's comparison refuses it (`strict`). A new project only gives it no role."""
    restricted = set(access.restricted_ids(reader))
    result = []
    for row in reader.query(
        "SELECT p.id, p.kind, u.role AS person_role, u.disabled AS person_disabled,"
        " a.role AS agent_role, a.disabled AS agent_disabled, a.is_operator,"
        " a.is_builder_reader, a.reader, a.viewer, a.external, a.is_crewhub_lead"
        " FROM principals p LEFT JOIN users u ON u.principal_id = p.id"
        " LEFT JOIN agents a ON a.principal_id = p.id"
        " WHERE p.kind IN ('user', 'agent') ORDER BY p.id"
    ):
        name = str(row["id"])
        person_record, agent_record = row["person_role"] is not None, row["agent_role"] is not None
        if not person_record and not agent_record:
            continue
        if person_record == agent_record or person_record != (row["kind"] == "user"):
            if strict:
                raise ValueError("Conflicting principal records")
        elif person_record:
            person = Principal(
                name, "user", "", "session", role=row["person_role"], restricted=name in restricted
            )
            result.append(
                model.Standing(person, not row["person_disabled"], member=False, admin_right=False)
            )
        else:
            agent = Principal(
                name,
                "agent",
                "",
                "key",
                agent_role=row["agent_role"],
                operator=bool(row["is_operator"]),
                builder_reader=bool(row["is_builder_reader"]),
                reader=bool(row["reader"]),
                viewer=bool(row["viewer"]),
            )
            result.append(
                model.Standing(
                    agent,
                    not row["agent_disabled"],
                    member=False,
                    admin_right=False,
                    external=bool(row["external"]),
                    installation_lead=bool(row["is_crewhub_lead"]),
                )
            )
    return tuple(result)


@dataclass(frozen=True)
class _Roster:
    subjects: tuple[model.Standing, ...]
    retired: set[str]
    members: set[tuple[str, str]]
    rights: set[tuple[str | None, str]]
    owners: set[tuple[str, str]]  # of a milestone, whatever its state

    def standings(self, pid: str) -> tuple[model.Standing, ...]:
        """Most people have neither a membership nor a right here: `subjects` says so already."""
        rights = {who for project, who in self.rights if project in (None, pid)}
        ours = {who for project, who in self.members if project == pid} | rights
        owners = {who for project, who in self.owners if project == pid}
        ours |= owners
        return tuple(
            replace(
                actor,
                member=(pid, actor.principal.id) in self.members,
                admin_right=actor.principal.id in rights,
                owns_milestone=actor.principal.id in owners,
            )
            if actor.principal.id in ours
            else actor
            for actor in self.subjects
        )


def _roster(reader: Reader, projects: list[sqlite3.Row], *, strict: bool = True) -> _Roster:
    subjects = _subjects(reader, strict=strict)
    present = {actor.principal.id for actor in subjects}
    members = {
        (r["project_id"], r["agent_id"])
        for r in reader.query("SELECT project_id, agent_id FROM agent_projects")
    }
    rights = {
        (r["project_id"], r["agent_id"])
        for r in reader.query(
            "SELECT project_id, agent_id FROM agent_rights WHERE \"right\" = 'project_admin'"
            " AND revoked_at IS NULL"
        )
    }
    owners = {
        (r["project_id"], r["owner_id"])
        for r in reader.query(
            "SELECT DISTINCT project_id, owner_id FROM milestones WHERE owner_id IS NOT NULL"
        )
    }
    # Agent removal keeps the principal of an archived project's lead, also after a restore.
    retired = {p["lead_id"] for p in projects} - present
    return _Roster(subjects, retired, members, rights, owners)


class LeadIsNoAgentError(ValueError):
    """The roles of a project follow its lead, and only an agent can hold the role of the lead."""

    def __init__(self, slugs: tuple[str, ...]) -> None:
        self.slugs = slugs
        super().__init__("No agent leads " + ", ".join(slugs))

    def refusal(self) -> ApiError:
        return ApiError(
            "conflict",
            "The project roles cannot be compared, because no agent leads: "
            + ", ".join(self.slugs)
            + ". Choose an agent as the lead in the settings of the project, and compare again."
            " An archived project has to be restored for that first.",
            {"reason": "lead_is_no_agent", "projects": list(self.slugs)},
        )


def new_project_grants(reader: Reader, project_id: str) -> tuple[model.Grant, ...]:
    """Map only the new project, using the same current facts as the full preview."""
    projects = reader.query("SELECT id, lead_id, archived_at IS NOT NULL AS archived FROM projects")
    lead = next(
        (p["lead_id"] for p in projects if p["id"] == project_id and not p["archived"]), None
    )
    people = _roster(reader, projects, strict=False).standings(project_id)
    if not any(a.principal.id == lead and a.principal.kind == "agent" for a in people):
        raise ValueError("Missing or inconsistent new project lead")
    return tuple(
        grant
        for actor in people
        for grant in model.mapped_grants(
            actor, caller_kinds(actor.principal, designated_lead=actor.principal.id == lead)
        )
    )


def one_project(reader: Reader, project_id: str) -> model.Project:
    """The same facts for one project, so another one that is broken does not count here."""
    projects, _, missing = _projects(reader, access.stored_state(reader), only=project_id)
    if missing:  # nothing to compare with: said like any other history that is not in order
        raise ValueError("The project has no first version of its roles")
    return projects[0]


def _projects(
    reader: Reader, state: access.State, only: str | None = None
) -> tuple[
    tuple[model.Project, ...],
    dict[str, tuple[str, int | None, str | None]],
    tuple[model.Project, ...],
]:
    projects = reader.query(
        "SELECT p.id, p.slug, p.lead_id, p.archived_at IS NOT NULL AS archived,"
        " EXISTS (SELECT 1 FROM principals WHERE id = p.lead_id AND kind = 'agent') AS agent,"
        " max(CASE WHEN r.revision = 1 THEN r.plan_kind END) AS initial_kind,"
        " max(r.revision) AS latest, count(r.revision) AS revisions"
        " FROM projects p LEFT JOIN project_access_revisions r ON r.project_id = p.id"
        " WHERE ? IS NULL OR p.id = ? GROUP BY p.id ORDER BY p.id",
        (only, only),
    )
    if led_by_no_agent := tuple(sorted(str(p["slug"]) for p in projects if not p["agent"])):
        raise LeadIsNoAgentError(led_by_no_agent)
    roster = _roster(reader, projects)
    # Same visibility and per-project order as project_access.live_roles, in one read.
    # Agent removal leaves the live rows of a removed agent: nobody holds them any more.
    present = {actor.principal.id for actor in roster.subjects}
    live: dict[str, list[access.RoleRow]] = {}
    for row in reader.query(
        "SELECT project_id, principal_id, role, source, from_rev FROM project_roles"
        " WHERE to_rev IS NULL AND (? IS NULL OR project_id = ?)"
        " ORDER BY project_id, principal_id, role, source",
        (only, only),
    ):
        rows = live.setdefault(str(row["project_id"]), [])
        if row["principal_id"] in present:
            rows.append(
                access.RoleRow(
                    str(row["principal_id"]),
                    str(row["role"]),
                    str(row["source"]),
                    int(row["from_rev"]),
                )
            )

    inputs: list[model.Project] = []
    missing: list[model.Project] = []
    details = {}
    empty = access.without_history(reader) if state != "unseeded" else frozenset()
    for project in projects:
        pid = str(project["id"])
        revision = project["latest"]
        # As in a conversion preview, only the seed or project creation can initialize access.
        if pid not in empty and (
            (revision is None) != (state == "unseeded")
            or (revision or 0) != project["revisions"]
            or (revision is not None and project["initial_kind"] not in ("seed", "new_project"))
        ):
            raise ValueError("Missing or inconsistent project access revisions")
        lead = project["lead_id"]
        retired = lead if lead in roster.retired else None
        details[pid] = (str(project["slug"]), revision, retired)
        found = model.Project(
            pid,
            bool(project["archived"]),
            None if retired else lead,
            roster.standings(pid),
            None if pid in empty else tuple(live.pop(pid, [])),
            contents=role_contents.read(reader, pid),
        )
        (missing if pid in empty else inputs).append(found)
    if live:
        raise ValueError("Missing project for live role")
    return tuple(inputs), details, tuple(missing)


def owner_snapshot(reader: Reader, caller: Principal, owner: str) -> Snapshot:
    """Verify ownership and collect all inputs on the caller's read or write transaction."""
    if (
        caller.kind != "user"
        or caller.via != "session"
        or caller.role != "admin"
        or caller.restricted
        or caller.bound_user is not None
    ):
        raise ApiError("owner_only", "Only the owner's own session can preview project access")
    agent_access.require_owner(reader, caller.id, owner)
    if access.is_restricted(reader, caller.id):
        raise ApiError("owner_only", "A restricted account cannot preview project access")
    state = access.stored_state(reader)
    seq = access.last_restriction_seq(reader)
    # Use the same effective setting as the write boundary. A change back to the
    # original mode still advances the revision and invalidates earlier pages.
    key = features.AGENT_WRITE_BOUNDARY
    mode = "on"  # while the roles are on, whatever the setting says
    if state != "active":
        mode = features.global_feature_mode(reader, key, owner_user_id=owner)
    revision = features.get_global_feature(reader, key).revision
    if mode not in get_args(BoundaryMode) or revision < 0:
        raise ValueError("Invalid agent write boundary setting")
    projects, details, missing = _projects(reader, state)
    return Snapshot(
        state, seq, cast(BoundaryMode, mode), revision, owner, projects, details, missing
    )


def stored_snapshot(app: AppState, caller: Principal) -> Snapshot:
    with app.db.reading() as reader:
        return owner_snapshot(reader, caller, app.settings.owner_user_id)


def preview_stored(app: AppState, caller: Principal, *, retain_agent_work: bool = False) -> Report:
    """Compare the snapshot after releasing the read lock."""
    return stored_snapshot(app, caller).report(retain_agent_work=retain_agent_work)


def compare_stored(app: AppState, caller: Principal) -> ComparisonReports:
    return stored_snapshot(app, caller).compare()


def compare_initial_work(app: AppState, caller: Principal) -> ComparisonReports:
    """Offline owner report. Recheck all first revisions before comparing any of them."""
    with app.db.reading() as reader:
        snapshot = owner_snapshot(reader, caller, app.settings.owner_user_id)
        switch = reader.query_one(
            "SELECT value FROM global_features WHERE key = ?", (access.ENFORCED_KEY,)
        )
        if switch is not None and json.loads(str(switch["value"])) is not False:
            raise ValueError("Role enforcement must be off")
    if snapshot.missing:
        raise ValueError("A project has no first version of its roles")
    retained = model.initial_work_preview(
        snapshot.state,
        snapshot.projects,
        owner_id=snapshot.owner,
        revisions={pid: details[1] for pid, details in snapshot.details.items()},
        boundary_on=snapshot.boundary_mode == "on",
    )
    return ComparisonReports(snapshot.report(retain_agent_work=False), snapshot.describe(retained))
