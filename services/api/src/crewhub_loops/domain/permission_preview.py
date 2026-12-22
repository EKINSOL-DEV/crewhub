"""Page the owner's comparison without persisting reports or returning raw standings."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.permission_preview import (
    PermissionChange,
    PermissionPreviewItem,
    PermissionPreviewRequest,
    PermissionPreviewResponse,
)
from crewhub_loops.domain import project_access_standing as standing

if TYPE_CHECKING:
    from crewhub_loops.api.state import AppState
    from crewhub_loops.auth.deps import Principal
    from crewhub_loops.domain.project_access_preview import PrincipalPreview


def comparison_version(
    ordinary: standing.Report, retained: standing.Report | None, *, owner_id: str
) -> str:
    """Bind the pages and seed confirmation to one owner's exact comparison and role mapping.
    A disabled principal can change roles while every action stays denied.
    Each immutable decision tuple can be shared by thousands of principals. Compute its
    content digest once per call. Object identities never contribute to the version."""
    digest = hashlib.sha256()
    groups: dict[int, str] = {}

    def add(fields: tuple[object, ...]) -> None:
        digest.update(json.dumps(fields, separators=(",", ":")).encode())

    add((owner_id, retained is not None))
    for report in (ordinary, retained):
        if report is None:
            continue
        add(
            (
                report.state,
                report.last_restriction_seq,
                report.boundary_mode,
                report.boundary_revision,
            )
        )
        for project in report.projects:
            view = project.comparison
            add(
                (
                    project.slug,
                    view.project_id,
                    project.revision,
                    view.archived,
                    view.basis,
                    project.retired_lead_id,
                )
            )
            for person in view.principals:
                add(
                    (
                        person.principal_id,
                        person.kinds,
                        person.enabled,
                        person.member,
                        person.admin_right,
                        [(g.principal_id, g.role, g.source) for g in person.proposed],
                    )
                )
                for rows in (person.actions, person.transitions):
                    key = id(rows)
                    if key not in groups:
                        items = [(r.id, r.planned, r.current, r.proposed) for r in rows]
                        groups[key] = hashlib.sha256(json.dumps(items).encode()).hexdigest()
                    add((groups[key],))
    return digest.hexdigest()


def _item(
    project: standing.ProjectReport, index: int, alternate: standing.ProjectReport | None
) -> PermissionPreviewItem:
    people = project.comparison.principals
    person = people[index] if people else None
    item = PermissionPreviewItem(
        project=project.slug,
        archived=project.comparison.archived,
        principal_id=person.principal_id if person else None,
        enabled=person.enabled if person else None,
        changes=[],
        planned_changes=[],
    )
    if person is None:
        return item
    other: PrincipalPreview | None = alternate.comparison.principals[index] if alternate else None
    for transition in (False, True):
        rows = person.transitions if transition else person.actions
        comparison = other or person
        rest = comparison.transitions if transition else comparison.actions
        for row, after in zip(rows, rest, strict=True):
            if row.delta == after.delta == "same":
                continue
            group = item.planned_changes if row.planned else item.changes
            group.append(
                PermissionChange(
                    kind="transition" if transition else "action",
                    id=row.id,
                    current=row.current,
                    proposed=row.proposed,
                    delta=row.delta,
                    conditional="conditional" in (row.current, row.proposed, after.proposed),
                    retained=after.proposed if other else None,
                    remaining_delta=after.delta if other else None,
                )
            )
    return item


def preview_page(
    app: AppState, caller: Principal, request: PermissionPreviewRequest
) -> PermissionPreviewResponse:
    """The owner check and both alternatives use one coherent snapshot per request."""
    retained = None
    try:
        if request.retain_agent_work:
            pair = standing.compare_stored(app, caller)
            ordinary, retained = pair.ordinary, pair.retained
        else:
            ordinary = standing.preview_stored(app, caller)
    except ValueError:
        raise ApiError("conflict", "This access comparison is unavailable") from None
    return _page(caller.id, request, ordinary, retained)


def initial_work_page(
    app: AppState, caller: Principal, request: PermissionPreviewRequest
) -> PermissionPreviewResponse:
    """Read an offline comparison of first revisions. No HTTP route or seed consumes this."""
    if not request.retain_agent_work:
        raise ValueError("The offline comparison requires retention")
    try:
        pair = standing.compare_initial_work(app, caller)
    except ValueError:
        raise ApiError("conflict", "This access comparison is unavailable") from None
    return _page(caller.id, request, pair.ordinary, pair.retained)


def _page(
    owner_id: str,
    request: PermissionPreviewRequest,
    ordinary: standing.Report,
    retained: standing.Report | None,
) -> PermissionPreviewResponse:
    version = comparison_version(ordinary, retained, owner_id=owner_id)
    if request.version is not None and request.version != version:
        raise ApiError("stale", "Project access changed. Start the preview again.")
    # Keep projects with no changes and reserve a row even for an empty project.
    total = 0
    items = []
    end = request.offset + request.limit
    for i, project in enumerate(ordinary.projects):
        count = max(1, len(project.comparison.principals))
        start = max(0, request.offset - total)
        stop = min(count, end - total)
        for j in range(start, stop):
            items.append(_item(project, j, retained.projects[i] if retained else None))
        total += count
    return PermissionPreviewResponse(
        state=ordinary.state,
        basis="mapping" if ordinary.state == "unseeded" else "stored",
        retain_agent_work=request.retain_agent_work,
        agent_write_boundary=ordinary.boundary_mode,
        agent_write_boundary_revision=ordinary.boundary_revision,
        version=version,
        total=total,
        next_offset=end if end < total else None,
        items=items,
    )
