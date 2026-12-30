"""Page the owner's comparison without persisting reports or returning raw standings."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue
from crewhub_loops.contracts.auth import PermissionAction
from crewhub_loops.contracts.permission_preview import (
    FillingObstacle,
    PermissionChange,
    PermissionPreviewItem,
    PermissionPreviewRequest,
    PermissionPreviewResponse,
)
from crewhub_loops.domain import filling_obstacles
from crewhub_loops.domain import project_access_standing as standing
from crewhub_loops.domain.filling_obstacles import Obstacle

if TYPE_CHECKING:
    from crewhub_loops.api.state import AppState
    from crewhub_loops.auth.deps import Principal
    from crewhub_loops.domain.project_access_preview import PrincipalPreview


log = logging.getLogger(__name__)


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
                report.missing,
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
                        items = [(r.id, r.planned, r.new, r.current, r.proposed) for r in rows]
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
        roles=sorted({grant.role for grant in person.proposed}) if person else [],
        changes=[],
        planned_changes=[],
        new_changes=[],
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
            group = item.changes
            if row.planned:
                group = item.planned_changes
            elif row.new:
                group = item.new_changes
            right = permission_catalogue.action(row.actions[0])
            group.append(
                PermissionChange(
                    kind="transition" if transition else "action",
                    id=row.id,
                    name=right.name,
                    summary=right.summary,
                    more=right.more,
                    rule=row.rule_key,
                    current=row.current,
                    proposed=row.proposed,
                    delta=row.delta,
                    conditional="conditional" in (row.current, row.proposed, after.proposed),
                    retained=after.proposed if other else None,
                    remaining_delta=after.delta if other else None,
                )
            )
    return item


@dataclass(frozen=True)
class _Compared:
    """One finished comparison and the facts it was made from."""

    snapshot: standing.Snapshot
    ordinary: standing.Report
    retained: standing.Report | None
    version: str
    in_the_way: tuple[Obstacle, ...]  # of the first filling, by this comparison


_LAST = "permission_preview"  # in `AppState.services`: the newest comparison, per alternative


def preview_page(
    app: AppState, caller: Principal, request: PermissionPreviewRequest
) -> PermissionPreviewResponse:
    """The owner check and both alternatives use one coherent snapshot per request. Every page
    reads the facts again. Only when all of them are the same as on the page before is that page's
    comparison used again, until the last page has been read."""
    kept: dict[bool, _Compared] = app.services.setdefault(_LAST, {})
    retain = request.retain_agent_work
    try:
        with app.db.reading() as reader:
            snapshot = standing.owner_snapshot(reader, caller, app.settings.owner_user_id)
            facts = filling_obstacles.of_installation(reader, caller.id)
        found = kept.get(retain)
        if found is None or found.snapshot != snapshot:
            pair = snapshot.compare() if retain else None
            ordinary = pair.ordinary if pair else snapshot.report(retain_agent_work=False)
            retained = pair.retained if pair else None
            version = comparison_version(ordinary, retained, owner_id=caller.id)
            # once the roles are filled in, a change of rights stands in the way of nothing
            lost = filling_obstacles.of_report(ordinary) if snapshot.state == "unseeded" else ()
            found = _Compared(snapshot, ordinary, retained, version, lost)
    except standing.LeadIsNoAgentError as led:
        raise led.refusal() from None
    except (ValueError, sqlite3.Error):
        log.exception("The comparison of the project roles could not be made")
        raise ApiError("conflict", "This access comparison is unavailable") from None
    in_the_way = (*facts, *found.in_the_way)
    page = _page(request, found.ordinary, found.retained, found.version, in_the_way)
    if page.next_offset is None:
        kept.pop(retain, None)
    else:
        kept[retain] = found
    return page


def initial_work_page(
    app: AppState, caller: Principal, request: PermissionPreviewRequest
) -> PermissionPreviewResponse:
    """Read an offline comparison of first revisions. No HTTP route or seed consumes this."""
    if not request.retain_agent_work:
        raise ValueError("The offline comparison requires retention")
    try:
        pair = standing.compare_initial_work(app, caller)
    except (ValueError, sqlite3.Error):
        raise ApiError("conflict", "This access comparison is unavailable") from None
    version = comparison_version(pair.ordinary, pair.retained, owner_id=caller.id)
    # only an installation whose roles are filled in gets here
    return _page(request, pair.ordinary, pair.retained, version, (Obstacle("filled"),))


def _page(
    request: PermissionPreviewRequest,
    ordinary: standing.Report,
    retained: standing.Report | None,
    version: str,
    in_the_way: tuple[Obstacle, ...],
) -> PermissionPreviewResponse:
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
        new_actions=[
            PermissionAction(id=a.id, name=a.name, summary=a.summary, more=a.more)
            for a in permission_catalogue.actions(status="by_roles")
        ],
        without_first_version=list(ordinary.missing),
        filling_obstacles=[
            FillingObstacle(
                **{**asdict(o), "projects": list(o.projects), "sentences": list(o.sentences)}
            )
            for o in in_the_way
        ],
    )
