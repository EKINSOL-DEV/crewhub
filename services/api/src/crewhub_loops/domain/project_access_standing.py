"""Owner-only preview of stored user and agent standings in one read window.

The caller comes from session authentication. Each subject in the report is inert input to
the role comparison. No credential lookup, authorization attempt or impersonation is needed.
An agent's ordinary standing says nothing about separately delegated credentials.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, cast, get_args

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.permission_preview import BoundaryMode
from crewhub_loops.domain import agent_access, features
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain import project_access_preview as model
from crewhub_loops.domain.common import Reader

if TYPE_CHECKING:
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


@dataclass(frozen=True)
class ComparisonReports:
    ordinary: Report
    retained: Report


@dataclass(frozen=True)
class _Snapshot:
    state: access.State
    last_restriction_seq: int
    boundary_mode: BoundaryMode
    boundary_revision: int
    owner: str
    projects: tuple[model.Project, ...]
    details: dict[str, tuple[str, int | None, str | None]]

    def report(self, *, retain_agent_work: bool) -> Report:
        comparisons = model.preview(
            self.state, self.projects, owner_id=self.owner, retain_agent_work=retain_agent_work
        )
        return Report(
            self.state,
            self.last_restriction_seq,
            self.boundary_mode,
            self.boundary_revision,
            tuple(ProjectReport(*self.details[p.project_id], p) for p in comparisons),
        )


def _subjects(reader: Reader, historical: set[str]) -> tuple[model.Standing, ...]:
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
        if row["kind"] == "user":
            if row["person_role"] is None or row["agent_role"] is not None:
                raise ValueError("Missing or inconsistent user record")
            person = Principal(
                name, "user", "", "session", role=row["person_role"], restricted=name in restricted
            )
            result.append(
                model.Standing(person, not row["person_disabled"], member=False, admin_right=False)
            )
        elif row["person_role"] is not None:
            raise ValueError("Conflicting principal records")
        elif row["agent_role"] is None:
            # Agent removal keeps the principal when only archived projects point to it.
            if name not in historical:
                raise ValueError("Missing agent record")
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


def _projects(
    reader: Reader, state: access.State
) -> tuple[tuple[model.Project, ...], dict[str, tuple[str, int | None, str | None]]]:
    projects = reader.query(
        "SELECT p.id, p.slug, p.lead_id, p.archived_at IS NOT NULL AS archived,"
        " EXISTS (SELECT 1 FROM principals WHERE id = p.lead_id AND kind = 'agent') AS agent,"
        " max(CASE WHEN r.revision = 1 THEN r.plan_kind END) AS initial_kind,"
        " max(r.revision) AS latest, count(r.revision) AS revisions"
        " FROM projects p LEFT JOIN project_access_revisions r ON r.project_id = p.id"
        " GROUP BY p.id ORDER BY p.id"
    )
    historical = {p["lead_id"] for p in projects if p["archived"]} - {
        p["lead_id"] for p in projects if not p["archived"]
    }
    subjects = _subjects(reader, historical)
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
    # Same visibility and per-project order as project_access.live_roles, in one read.
    live: dict[str, list[access.RoleRow]] = {}
    for row in reader.query(
        "SELECT project_id, principal_id, role, source, from_rev FROM project_roles"
        " WHERE to_rev IS NULL ORDER BY project_id, principal_id, role, source"
    ):
        live.setdefault(str(row["project_id"]), []).append(
            access.RoleRow(
                str(row["principal_id"]), str(row["role"]), str(row["source"]), int(row["from_rev"])
            )
        )

    inputs = []
    details = {}
    for project in projects:
        pid = str(project["id"])
        revision = project["latest"]
        # As in a conversion preview, only the seed or project creation can initialize access.
        if (
            (revision is None) != (state == "unseeded")
            or (revision or 0) != project["revisions"]
            or (revision is not None and project["initial_kind"] not in ("seed", "new_project"))
        ):
            raise ValueError("Missing or inconsistent project access revisions")
        if not project["agent"]:
            raise ValueError("Missing or inconsistent project lead")
        lead = project["lead_id"]
        retired = lead if lead in historical and lead not in present else None
        details[pid] = (str(project["slug"]), revision, retired)
        standings = tuple(
            replace(
                actor,
                member=(pid, actor.principal.id) in members,
                admin_right=(pid, actor.principal.id) in rights
                or (None, actor.principal.id) in rights,
            )
            for actor in subjects
        )
        inputs.append(
            model.Project(
                pid,
                bool(project["archived"]),
                None if retired else lead,
                standings,
                tuple(live.pop(pid, [])),
            )
        )
    if live:
        raise ValueError("Missing project for live role")
    return tuple(inputs), details


def owner_snapshot(reader: Reader, caller: Principal, owner: str) -> _Snapshot:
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
    state = access.access_state(reader)
    seq = access.last_restriction_seq(reader)
    # Use the same effective setting as the write boundary. A change back to the
    # original mode still advances the revision and invalidates earlier pages.
    key = features.AGENT_WRITE_BOUNDARY
    mode = features.global_feature_mode(reader, key, owner_user_id=owner)
    revision = features.get_global_feature(reader, key).revision
    if mode not in get_args(BoundaryMode) or revision < 0:
        raise ValueError("Invalid agent write boundary setting")
    projects, details = _projects(reader, state)
    return _Snapshot(state, seq, cast(BoundaryMode, mode), revision, owner, projects, details)


def _snapshot(app: AppState, caller: Principal) -> _Snapshot:
    with app.db.reading() as reader:
        return owner_snapshot(reader, caller, app.settings.owner_user_id)


def preview_stored(app: AppState, caller: Principal, *, retain_agent_work: bool = False) -> Report:
    """Compare the snapshot after releasing the read lock."""
    return _snapshot(app, caller).report(retain_agent_work=retain_agent_work)


def compare_stored(app: AppState, caller: Principal) -> ComparisonReports:
    """Compare ordinary and retained agent work on exactly the same project facts."""
    snapshot = _snapshot(app, caller)
    # The model rejects seeded or custom policies before either full report is built.
    retained = snapshot.report(retain_agent_work=True)
    return ComparisonReports(snapshot.report(retain_agent_work=False), retained)
